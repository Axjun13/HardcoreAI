"""Regression coverage for the persisted, one-time Free Research gate."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from agent.git_manager import GitManager
from api.routers import research as research_router
from services.research import normalize_research_state


def test_prompt_efficiency_is_derived_from_the_persisted_prompt_count():
    state = normalize_research_state({"research_prompt_count": 2})

    assert state["prompt_efficiency"] == {
        "used_prompts": 2,
        "allowance": 8,
        "percent": 25,
    }


def test_free_checkpoint_pauses_only_subsequent_prompts(monkeypatch):
    saved: list[dict] = []
    events: list[str] = []
    class FakeSession:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, *_args, **_kwargs): return None
        def commit(self): return None
    monkeypatch.setattr(research_router, "is_premium", lambda _user_id: False)
    monkeypatch.setattr(research_router, "load_research_state", lambda _project_id: dict(state))
    monkeypatch.setattr(research_router, "db_session", lambda: FakeSession())
    monkeypatch.setattr(research_router, "save_research_state", lambda _project_id, state: saved.append(dict(state)))
    monkeypatch.setattr(research_router, "record_event", lambda _user_id, kind, *_args, **_kwargs: events.append(kind))

    state = normalize_research_state({})
    assert research_router._begin_research_prompt(state, "free-user", "101") is False
    assert research_router._begin_research_prompt(state, "free-user", "101") is True
    assert state["free_research_checkpoint_pending"] is True
    assert "free_research_checkpoint_reached" in events

    with pytest.raises(HTTPException, match="Research is paused"):
        research_router._begin_research_prompt(state, "free-user", "101")

    # YES and NO both clear the temporary gate; the workflow state itself is
    # untouched and the user can continue with the normal phases.
    state["free_research_checkpoint_pending"] = False
    state["free_research_checkpoint_completed"] = True
    assert research_router._begin_research_prompt(state, "free-user", "101") is False
    assert state["stage"] == "ideation"


def test_premium_never_gets_the_free_checkpoint(monkeypatch):
    monkeypatch.setattr(research_router, "is_premium", lambda _user_id: True)
    monkeypatch.setattr(research_router, "load_research_state", lambda _project_id: dict(state))
    monkeypatch.setattr(research_router, "save_research_state", lambda *_args: None)
    monkeypatch.setattr(research_router, "record_event", lambda *_args, **_kwargs: None)

    state = normalize_research_state({"research_prompt_count": 2})
    assert research_router._begin_research_prompt(state, "premium-user", "101") is False
    assert not state["free_research_checkpoint_pending"]


def test_completed_research_artifacts_are_physically_mirrored(tmp_path, monkeypatch):
    """The DB artifact rows used by Research must become real project files."""
    manager = GitManager("free-artifact-test")
    manager.workspace_dir = tmp_path
    monkeypatch.setattr(manager, "ensure_repo", lambda: None)
    manager.sync_db_to_disk({
        "plan.md": {"language": "markdown", "content": "# Plan\n"},
        "verification.md": {"language": "markdown", "content": "# Verification\n"},
        "pinconnection.md": {"language": "markdown", "content": "# Pin & Connection Map\n"},
    })
    for artifact in ("plan.md", "verification.md", "pinconnection.md"):
        assert (tmp_path / artifact).is_file()
        assert (tmp_path / artifact).read_text(encoding="utf-8").strip()


def test_follow_up_research_messages_are_saved_after_the_prompt_gate(monkeypatch):
    """Regression: the prompt gate reloads state, so the active context must be
    re-resolved or every exchange after the first is silently dropped."""
    import copy

    persisted = normalize_research_state({
        "contexts": [{"id": "ctx1", "messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "What are we building?"},
        ]}],
        "active_context_id": "ctx1",
    })
    monkeypatch.setattr(research_router, "is_premium", lambda _user_id: True)
    monkeypatch.setattr(research_router, "load_research_state", lambda _project_id: copy.deepcopy(persisted))
    monkeypatch.setattr(research_router, "record_event", lambda *_args, **_kwargs: None)

    state = copy.deepcopy(persisted)
    context = research_router._context_or_none(state, "ctx1")
    research_router._begin_research_prompt(state, "premium-user", "101")
    stale = context
    context = research_router._rebind_context(state, context)

    assert context is not stale  # the gate replaced the context objects
    context["messages"] = list(context["messages"]) + [
        {"role": "user", "content": "a gyro game controller"},
        {"role": "assistant", "content": "USB-C or Bluetooth?"},
    ]
    saved = research_router._context_or_none(state, "ctx1")
    assert [m["content"] for m in saved["messages"]][-2:] == ["a gyro game controller", "USB-C or Bluetooth?"]
    assert len(saved["messages"]) == 4
