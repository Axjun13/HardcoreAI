"""The "would you pay?" answer is per account and every source is counted."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import profile
from core.security import get_current_user_id


def _client(monkeypatch):
    sql: list[dict] = []  # one entry per profile write: the fields written
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(profile, "upsert_profile", lambda _u, keep_existing=(), **fields: sql.append(fields))
    monkeypatch.setattr(profile, "record_event", lambda _u, kind, *_a, metadata=None, **_k: events.append((kind, metadata or {})))
    app = FastAPI()
    app.include_router(profile.router)
    app.dependency_overrides[get_current_user_id] = lambda: "user-1"
    return TestClient(app), sql, events


def test_project_limit_answer_counts_as_answered(monkeypatch):
    client, sql, events = _client(monkeypatch)
    prefix = next(r.path for r in profile.router.routes if r.path.endswith("/project-limit-feedback"))
    assert client.post(prefix, json={"feedback": "more projects", "willing_to_pay": True}).status_code == 200
    assert "willingness_answered_at" in sql[0]
    assert ("willingness_yes", {"funnel": "project_limit"}) in events


def test_code_generated_answer_is_tagged(monkeypatch):
    client, _sql, events = _client(monkeypatch)
    base = next(r.path for r in profile.router.routes if r.path.endswith("/willingness-response"))
    assert client.post(f"{base}?willing_to_pay=false&funnel=code_generated").status_code == 200
    assert events == [("willingness_no", {"funnel": "code_generated"})]
