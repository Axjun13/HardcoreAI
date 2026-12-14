"""Research/ideation and final README endpoints."""

from __future__ import annotations

import asyncio
import functools
import json
import re
import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlmodel import select

import llm
from core.config import now_utc
from core.security import get_current_user_id
from db.models import CodeFileRow
from db.session import db_session
from services.catalogue import catalogue_index
from services.component_discovery import (
    enrich_candidates_from_web,
    propose_component_candidates,
    upsert_discovered_components,
)
from services.component_resolution import (
    install_component_libraries,
    materialize_component_libraries,
    resolve_component_context,
    write_component_manifest,
)
from services.projects import get_project_or_404
from services.hardware import workspace_dir
from services.research import (
    condense_research_with_deepseek,
    evaluate_idea_understanding,
    load_research_state,
    new_research_context,
    normalize_research_state,
    recommend_components,
    research_goal_text,
    research_fallback_response,
    render_project_readme,
    render_plan_markdown,
    render_components_markdown,
    render_verification_markdown,
    render_final_markdown,
    save_research_state,
    selected_target_board_id,
    _CONTROLLER_BOARD_IDS,
    selected_component_ids,
    summarize_with_deepseek_or_fallback,
    stream_research_response,
)
from services.integration_verification import (
    build_pin_configuration,
    design_pin_assignments,
    persist_component_verification,
    phase3_todos,
    render_configuration,
    render_connection_diagram,
    render_phase3_verification,
    render_pin_diagram,
    set_todo_status,
    verify_component_online,
)
from services.workbench import read_workbench
from boards.registry import registry
from services.free_tier import (
    FREE_RESEARCH_CHECKPOINT_PERCENT,
    FREE_RESEARCH_PROMPT_ALLOWANCE,
    is_premium,
    record_event,
    upsert_profile,
)

router = APIRouter(prefix="/api/projects/{project_id}/research", tags=["Research"])

# Component discovery improves recommendations, but external LLM/web calls must
# not prevent a user from progressing through Research.
COMPONENT_DISCOVERY_TIMEOUT_SECONDS = 25
_RESEARCH_PROMPT_LOCKS: dict[str, threading.Lock] = {}
_RESEARCH_PROMPT_LOCKS_GUARD = threading.Lock()


def _research_prompt_lock(project_id: str) -> threading.Lock:
    with _RESEARCH_PROMPT_LOCKS_GUARD:
        return _RESEARCH_PROMPT_LOCKS.setdefault(project_id, threading.Lock())


def _clear_checkpoint_for_premium(state: dict[str, Any], user_id: str, project_id: str) -> None:
    """Immediately release a persisted Free checkpoint after an admin unlock."""
    if is_premium(user_id) and state.get("free_research_checkpoint_pending"):
        state["free_research_checkpoint_pending"] = False
        save_research_state(project_id, state)
        record_event(user_id, "free_research_checkpoint_bypassed_premium", project_id)


def _rebind_context(state: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Return the copy of ``context`` that actually lives in ``state``.

    ``_begin_research_prompt`` replaces ``state`` with the freshly persisted
    copy, so a context resolved before it is a detached object; writing the
    new messages to it would never be saved (only the first exchange of a
    brand-new context survived).
    """
    bound = _context_or_none(state, context.get("id"))
    if bound is None:
        state.setdefault("contexts", []).append(context)
        return context
    return bound


def _begin_research_prompt(state: dict[str, Any], user_id: str, project_id: str) -> bool:
    """Atomically persist the Free prompt checkpoint before invoking a model.

    The saved pending flag is the backend authority: a refresh, another tab,
    or a hand-crafted request cannot obtain another Research prompt while the
    willingness answer is outstanding.  The prompt that reaches 25% is still
    allowed to finish; only subsequent prompts are paused.
    """
    # State lives in the project workspace, so serialize requests for this
    # process before the read/increment/save sequence. The persisted pending
    # flag then protects reloads and later requests across all clients.
    with _research_prompt_lock(project_id):
        # Reload after acquiring the lock: separately-loaded request state
        # must not overwrite a checkpoint another tab just persisted.
        request_state = dict(state)
        persisted = load_research_state(project_id)
        known_context_ids = {item.get("id") for item in persisted.get("contexts") or []}
        for context in request_state.get("contexts") or []:
            if context.get("id") not in known_context_ids:
                persisted.setdefault("contexts", []).append(context)
        if request_state.get("active_context_id") in {
            item.get("id") for item in persisted.get("contexts") or []
        }:
            persisted["active_context_id"] = request_state["active_context_id"]
        state.clear()
        state.update(persisted)
        _clear_checkpoint_for_premium(state, user_id, project_id)
        # Research is never paused any more: the "would you pay?" question is
        # asked once per account after the agent has generated code (see the
        # profile willingness endpoints). Release projects paused by the old
        # research checkpoint, and keep counting prompts for the meter.
        state["free_research_checkpoint_pending"] = False
        state["research_prompt_count"] = int(state.get("research_prompt_count") or 0) + 1
        save_research_state(project_id, state)
        return False


class IdeateRequest(BaseModel):
    idea: str = ""
    provider: str = "deepseek"
    context_id: str | None = None


class ContextRequest(BaseModel):
    title: str = ""


class SelectRequest(BaseModel):
    selected_component_ids: list[str] = Field(default_factory=list)
    notes: str = ""
    install_libraries: bool = False
    context_id: str | None = None


class AdvanceRequest(BaseModel):
    action: str = "confirm"
    message: str = ""
    selected_component_ids: list[str] = Field(default_factory=list)
    notes: str = ""
    provider: str = "deepseek"
    expected_stage: str | None = None


class WillingnessRequest(BaseModel):
    willing_to_pay: bool


def _user_named_board(state: dict[str, Any]) -> str | None:
    """The board the user named in their own Research messages, if any."""
    decision = state.get("board_selection") or {}
    if decision.get("user_named") in {"board", "mcu"}:
        return decision.get("selected_board_id")
    return None


def _research_board_context(project, state: dict[str, Any] | None = None) -> str:
    """Describe the target board the Research model must design around."""
    named = _user_named_board(state or {})
    device = registry.get(named) if named else None
    if device:
        return f"{device.label} ({device.id}), named by the user"
    device = registry.get(project.board_id) if project.board_id else None
    return f"{device.label} ({device.id}), configured on the project" if device else ""


def _without_other_controllers(recommendations: list[dict[str, Any]], state: dict[str, Any]) -> list[dict[str, Any]]:
    """Drop controller boards the user did not name from the parts list."""
    named = _user_named_board(state)
    if not named:
        return recommendations
    kept = []
    for item in recommendations:
        component_id = str(item.get("id") or "")
        category = str(item.get("category") or "").casefold()
        visual_type = str(item.get("visual_type") or "").casefold()
        is_controller = (
            component_id in _CONTROLLER_BOARD_IDS
            or "microcontroller" in category
            or "development board" in category
            or visual_type == "board"
        )
        if is_controller and _CONTROLLER_BOARD_IDS.get(component_id, component_id) != named:
            continue
        kept.append(item)
    return kept


def _load_state_with_project_board(project_id: str, project) -> dict[str, Any]:
    """Keep a project's configured board available to Research across reloads."""
    state = load_research_state(project_id)
    # Do not auto-populate `target_board_id` here. Research suggestions must
    # be advisory and only applied when the user explicitly accepts them.
    # Preserve existing board_selection metadata for visibility but avoid
    # forcing a suggested target onto the UI by default.
    if not state.get("board_selection"):
        state["board_selection"] = {
            **(state.get("board_selection") or {}),
            "selected_board_id": project.board_id,
            "source": "project_configuration",
        }
        save_research_state(project_id, state)
    elif not (
        state["board_selection"].get("source") in {"explicit", "requirements"}
        and state["board_selection"].get("confidence") in {"medium", "high"}
    ):
        # A greeting or other insufficient brief must not retain a board that
        # was ranked for an earlier message. Board choices are advisory only
        # once concrete requirements make the result meaningful.
        state["target_board_id"] = None
        state["target_board_label"] = None
        save_research_state(project_id, state)
    return state


def _update_advisory_board_decision(state: dict[str, Any], project, plan: str, latest: str = "") -> None:
    """Refresh the visible recommendation without changing project files."""
    from services.board_selection import select_board_for_plan, user_research_text

    decision = select_board_for_plan(
        plan=plan,
        components=state.get("selected_components") or [],
        current_board_id=project.board_id,
        user_text=user_research_text(state, latest),
        requirements_override=state.get("board_requirements"),
    )
    state["board_selection"] = decision
    # A generic capability such as Wi-Fi can match hundreds of boards.  Do
    # not present the alphabetical winner as a real recommendation; wait for
    # an explicit controller or enough requirements to reach medium confidence.
    board_id = (
        decision.get("selected_board_id")
        if decision.get("source") in {"explicit", "requirements"}
        and decision.get("confidence") in {"medium", "high"}
        else None
    )
    board = registry.get(board_id) if board_id else None
    state["target_board_id"] = board.id if board else None
    state["target_board_label"] = board.label if board else None


def _upsert_markdown(session, project, path: str, content: str, language: str = "markdown") -> None:
    row = session.exec(
        select(CodeFileRow).where(CodeFileRow.project_id == project.id, CodeFileRow.path == path)
    ).first()
    if not row:
        row = CodeFileRow(project_id=project.id, path=path, language=language)
    row.content = content
    row.language = language
    row.updated_at = now_utc()
    session.add(row)


def _apply_research_target_board(
    session,
    project,
    selected: list[dict[str, Any]],
    state: dict[str, Any],
):
    """Apply an explicit controller choice, or retain an existing target.

    Ranked recommendations remain advisory; this helper must never turn a
    sensor/component selection into an implicit project-board change.
    """
    from services.board_selection import select_board_for_plan, user_research_text

    decision = select_board_for_plan(
        plan=research_goal_text(state),
        components=selected,
        current_board_id=project.board_id,
        user_text=user_research_text(state),
        requirements_override=state.get("board_requirements"),
    )
    state["board_selection"] = decision
    # A controller part the user selected wins, then a board the user named
    # in their own messages, then the board chosen in the header.  A ranked
    # guess only fills an empty target, and only when well supported.
    board_id = (
        selected_target_board_id(selected)
        or _user_named_board(state)
        or project.board_id
        or (
            decision.get("selected_board_id")
            if decision.get("source") in {"explicit", "requirements"}
            and decision.get("confidence") in {"medium", "high"}
            else None
        )
    )
    device = registry.get(board_id)
    if not device:
        return None

    # Always reconcile the real root file, even when the selected board did
    # not change. This repairs projects created before platformio.ini became a
    # normal DB/disk-mirrored file and prevents a stale STM32 config winning.
    from services.hardware import configure_project_environment

    configured, _content, _path = configure_project_environment(
        str(project.id),
        device.id,
        session=session,
        project=project,
    )
    return configured


async def _incorporate_review_edit(plan: str, revision: str, provider: str) -> str:
    """Rewrite the plan around a review edit, with a deterministic fallback."""
    try:
        result = await llm.complete(provider or "deepseek", [
            {
                "role": "system",
                "content": (
                    "Update the existing embedded-system implementation plan to incorporate the user's review edit. "
                    "Return the complete revised Markdown plan only. Preserve valid requirements, make the requested "
                    "change concrete, and do not claim work has been executed."
                ),
            },
            {"role": "user", "content": f"EXISTING PLAN:\n{plan}\n\nREVIEW EDIT:\n{revision}"},
        ])
        clean = result.strip()
        if clean.startswith("```"):
            clean = clean.removeprefix("```markdown").removeprefix("```").removesuffix("```").strip()
        if clean:
            return clean + "\n"
    except Exception:
        pass
    return plan.rstrip() + f"\n\n## Incorporated Review Edit\n\n- {revision}\n"


def _sync_project_files(project_id: str, user_id: str) -> None:
    try:
        from agent.git_manager import GitManager
        with db_session(user_id) as session:
            rows = session.exec(select(CodeFileRow).where(CodeFileRow.project_id == int(project_id))).all()
            files = {row.path: {"language": row.language, "content": row.content} for row in rows}
        GitManager(project_id).sync_db_to_disk(files)
    except Exception:
        # The DB remains authoritative; a later project load will retry the sync.
        pass


def _context_or_none(state: dict[str, Any], context_id: str | None) -> dict[str, Any] | None:
    if not context_id:
        return None
    return next(
        (item for item in state.get("contexts") or [] if item.get("id") == context_id),
        None,
    )


def _sync_project_decision(state: dict[str, Any], catalogue: dict) -> None:
    ids = selected_component_ids(state)
    state["selected_components"] = [
        catalogue[component_id].model_dump(mode="json")
        for component_id in ids
        if component_id in catalogue
    ]
    notes = [
        context.get("decision_notes", "").strip()
        for context in state.get("contexts") or []
        if context.get("decision_notes", "").strip()
    ]
    if notes:
        state["decision_notes"] = "\n".join(dict.fromkeys(notes))
    elif state.get("contexts") is not None:
        state["decision_notes"] = ""


async def _discover_research_components(
    *, state: dict[str, Any], goal: str, provider: str
) -> list[str]:
    """Discover and persist exact candidate parts without making Research fail.

    Search/provider failures are recorded in state and catalogue ranking still
    falls back to the locally available rows.
    """
    try:
        with db_session() as session:
            existing_names = [item.name for item in catalogue_index(session).values()]
        candidates = await propose_component_candidates(
            goal=goal,
            provider=provider or "deepseek",
            existing_names=existing_names,
        )
        enriched = await asyncio.to_thread(enrich_candidates_from_web, candidates)
        with db_session() as session:
            slugs = upsert_discovered_components(session, enriched)
        state["component_discovery"] = {
            "status": "completed",
            "component_ids": slugs,
            "searched_at": datetime.now(timezone.utc).isoformat(),
        }
        return slugs
    except Exception as exc:
        state["component_discovery"] = {
            "status": "degraded",
            "message": str(exc)[:400],
            "searched_at": datetime.now(timezone.utc).isoformat(),
        }
        return []


@router.get("")
def get_research_state(project_id: str, user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        # Load the on-disk state but avoid returning a suggested `target_board_id`
        # that merely reflects the project's configured board. Suggestions must
        # be advisory and only surfaced when explicitly produced by a research
        # run or when the user has accepted them.
        state = load_research_state(project_id)
        _clear_checkpoint_for_premium(state, user_id, project_id)
        # Ensure callers can still see the project configuration metadata.
        state.setdefault("board_selection", {})

        if not state["board_selection"].get("selected_board_id"):
            state["board_selection"] = {
        **state["board_selection"],
        "selected_board_id": project.board_id,
        "source": "project_configuration",}
        # Hide advisory `target_board_id` when it's only the project default.
        out = normalize_research_state(state)
        if out.get("board_selection", {}).get("source") == "project_configuration":
            out["target_board_id"] = None
    if out.get("ideas"):
        record_event(user_id, "research_started", project_id)
    return out


@router.post("/willingness-response")
def save_research_willingness_response(
    project_id: str,
    payload: WillingnessRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Record the single conversion answer and release this project's prompt gate."""
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    now = now_utc()
    upsert_profile(user_id, keep_existing=("willingness_prompted_at",), willing_to_pay=payload.willing_to_pay,
                   willingness_prompted_at=now, willingness_answered_at=now)
    state = load_research_state(project_id)
    _clear_checkpoint_for_premium(state, user_id, project_id)
    if not is_premium(user_id):
        state["free_research_checkpoint_pending"] = False
        state["free_research_checkpoint_completed"] = True
        state["free_research_willingness"] = {
            "answer": payload.willing_to_pay,
            "answered_at": datetime.now(timezone.utc).isoformat(),
        }
        save_research_state(project_id, state)
    record_event(user_id, "willingness_yes" if payload.willing_to_pay else "willingness_no", project_id,
                 {"funnel": "free_research_checkpoint"})
    return {"saved": True, "state": normalize_research_state(state)}


@router.post("/continue-to-action")
def continue_to_action_mode(project_id: str, user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
    """Explicit handoff retained for compatible clients after final review."""
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    state = load_research_state(project_id)
    if state.get("stage") not in {"final_review", "act"}:
        raise HTTPException(status_code=409, detail="Complete Research before entering Action Mode.")
    state["stage"] = "act"
    state["action_mode_started_at"] = datetime.now(timezone.utc).isoformat()
    save_research_state(project_id, state)
    record_event(user_id, "continue_to_ide_clicked", project_id)
    record_event(user_id, "action_mode_started", project_id)
    return {"state": normalize_research_state(state), "act_mode": True}


@router.post("/contexts")
def create_research_context(
    project_id: str,
    payload: ContextRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    state = load_research_state(project_id)
    context = new_research_context(title=payload.title)
    state.setdefault("contexts", []).append(context)
    state["active_context_id"] = context["id"]
    save_research_state(project_id, state)
    return {"state": normalize_research_state(state), "context": context}


@router.post("/contexts/{context_id}/activate")
def activate_research_context(
    project_id: str,
    context_id: str,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    state = load_research_state(project_id)
    if not _context_or_none(state, context_id):
        raise HTTPException(status_code=404, detail="Research context not found")
    state["active_context_id"] = context_id
    save_research_state(project_id, state)
    return {"state": state}


@router.delete("/contexts/{context_id}")
def delete_research_context(
    project_id: str,
    context_id: str,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Delete one idea/chat and repair the active/project decision state."""
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)
    state = load_research_state(project_id)
    contexts = state.get("contexts") or []
    if not any(context.get("id") == context_id for context in contexts):
        raise HTTPException(status_code=404, detail="Research context not found")
    state["contexts"] = [context for context in contexts if context.get("id") != context_id]
    if state.get("active_context_id") == context_id:
        state["active_context_id"] = state["contexts"][0]["id"] if state["contexts"] else None
    active = _context_or_none(state, state.get("active_context_id"))
    state["summary"] = active.get("summary", "") if active else ""
    state["recommendations"] = active.get("recommendations", []) if active else []
    if not state["contexts"]:
        state["ideas"] = []
    _sync_project_decision(state, catalogue)
    save_research_state(project_id, state)
    return {"state": normalize_research_state(state), "deleted_context_id": context_id}


@router.post("/ideate")
async def ideate(project_id: str, payload: IdeateRequest, user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)

    state = _load_state_with_project_board(project_id, project)
    context = _context_or_none(state, payload.context_id)
    if payload.context_id and context is None:
        raise HTTPException(status_code=404, detail="Research context not found")
    if context is None:
        context = new_research_context(title=payload.idea[:48])
        state.setdefault("contexts", []).append(context)
    state["active_context_id"] = context["id"]
    checkpoint_reached = _begin_research_prompt(state, user_id, project_id)
    context = _rebind_context(state, context)

    prior_messages = list(context.get("messages") or [])
    combined_goal = research_goal_text(state, payload.idea)
    preferred_ids: list[str] = []
    if state.get("stage") == "component_selection":
        preferred_ids = await _discover_research_components(
            state=state,
            goal=combined_goal,
            provider=payload.provider,
        )
        with db_session(user_id) as session:
            catalogue = catalogue_index(session)
    recommendations = recommend_components(
        catalogue=catalogue,
        goal=combined_goal,
        preferred_ids=preferred_ids,
    )
    # Compute an advisory suggestion. Applying it is an explicit UI action.
    try:
        _update_advisory_board_decision(state, project, combined_goal, payload.idea)
    except Exception:
        # Non-fatal: research continues even if board suggestion fails.
        pass
    recommendations = _without_other_controllers(recommendations, state)
    summary = await summarize_with_deepseek_or_fallback(
        idea=payload.idea,
        recommendations=recommendations,
        provider=payload.provider or "deepseek",
        history=prior_messages,
        stage=state.get("stage", "ideation"),
        board_context=_research_board_context(project, state),
    )
    state.setdefault("ideas", []).append(payload.idea)
    state["summary"] = summary
    state["condensed_state"] = ""
    state["recommendations"] = recommendations
    context["messages"] = prior_messages + [
        {"role": "user", "content": payload.idea},
        {"role": "assistant", "content": summary},
    ]
    context["summary"] = summary
    context["recommendations"] = recommendations
    context["updated_at"] = datetime.now(timezone.utc).isoformat()
    _update_advisory_board_decision(state, project, research_goal_text(state))
    path = save_research_state(project_id, state)
    return {
        "state": normalize_research_state(state), "context": context, "path": str(path),
        "free_research_checkpoint": checkpoint_reached,
    }


def _research_sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event)}\n\n"


_DATASHEET_WORDS = re.compile(
    r"\b(pins?|pinout|datasheet|register|remap|alternate function|AF\d+|GPIO|max(imum)? (clock|frequency|current|voltage)|"
    r"flash wait|baud|DMA channel|IRQ|interrupt vector|errata|reference manual)\b", re.I)


async def _cited_datasheet_answer(project, project_id: str, user_id: str, state: dict[str, Any],
                                  payload, history: list[dict]) -> str:
    """The question workflow's cited answer when *payload.idea* is a datasheet
    fact question about the project's board and the project has sources for
    it; '' otherwise (the research conversation answers)."""
    from agent.router import peripherals_in, route_by_rules

    question = (payload.idea or "").strip()
    board = registry.get(project.board_id) if getattr(project, "board_id", None) else None
    if board is None or not question:
        return ""
    route = route_by_rules(question)
    if route is None or route.intent != "question":
        return ""
    if not (peripherals_in(question) or _DATASHEET_WORDS.search(question)):
        return ""  # a design question ("which sensor?"), not a datasheet fact
    try:
        from agent.context import build_engineering_context
        from agent.workflows.question import run_question_workflow

        ctx = build_engineering_context(project_id=project_id, project_name=getattr(project, "name", ""),
                                        device=board, research_state=state, provider=payload.provider or "",
                                        user_id=user_id)
        complete = functools.partial(llm.complete, payload.provider or "deepseek", mode="research",
                                     project_id=project_id)
        trace = await run_question_workflow(problem=question, ctx=ctx, complete_fn=complete,
                                            messages=[m for m in history if m.get("role") in {"user", "assistant"}])
    except Exception:  # noqa: BLE001 — fall back to the research conversation
        return ""
    return (trace.final or "").strip() if trace is not None else ""


@router.post("/ideate/stream")
async def ideate_stream(
    project_id: str,
    payload: IdeateRequest,
    user_id: str = Depends(get_current_user_id),
) -> StreamingResponse:
    """Stream a phase-aware research conversation and persist it when complete."""
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)

    state = _load_state_with_project_board(project_id, project)
    context = _context_or_none(state, payload.context_id)
    if payload.context_id and context is None:
        raise HTTPException(status_code=404, detail="Research context not found")
    if context is None:
        context = new_research_context(title=payload.idea[:48])
        state.setdefault("contexts", []).append(context)
    state["active_context_id"] = context["id"]
    checkpoint_reached = _begin_research_prompt(state, user_id, project_id)
    context = _rebind_context(state, context)

    prior_messages = list(context.get("messages") or [])
    combined_goal = research_goal_text(state, payload.idea)
    recommendations = recommend_components(catalogue=catalogue, goal=combined_goal)
    # Suggest a target board only after concrete requirements are present;
    # never mutate the project from chat.
    try:
        _update_advisory_board_decision(state, project, combined_goal, payload.idea)
    except Exception:
        pass
    recommendations = _without_other_controllers(recommendations, state)
    stage = state.get("stage", "ideation")

    async def events():
        # Publish the server-authoritative count before model work begins.
        # This makes the meter advance as soon as the prompt is accepted,
        # rather than waiting for an arbitrary-length streamed response.
        yield _research_sse({
            "type": "prompt_usage",
            "state": normalize_research_state(state),
            "checkpoint_reached": checkpoint_reached,
        })
        status = (
            "Exploring your idea"
            if stage == "ideation"
            else "Reviewing the final plan"
            if stage == "final_review"
            else "Comparing the component tradeoffs"
        )
        yield _research_sse({"type": "status", "text": status})

        # A datasheet fact question about the project's board is answered from
        # the project's documents with checked [S#] citations, not by the
        # research conversation (which cites nothing).
        cited = await _cited_datasheet_answer(project, project_id, user_id, state, payload, prior_messages)
        if cited:
            yield _research_sse({"type": "delta", "text": cited})
            context["messages"] = prior_messages + [
                {"role": "user", "content": payload.idea},
                {"role": "assistant", "content": cited},
            ]
            context["updated_at"] = datetime.now(timezone.utc).isoformat()
            path = save_research_state(project_id, state)
            yield _research_sse({"type": "done", "state": normalize_research_state(state), "context": context,
                                 "path": str(path), "degraded": False,
                                 "free_research_checkpoint": checkpoint_reached})
            return

        if stage == "ideation":
            evaluation = await evaluate_idea_understanding(
                conversation="\n".join(
                    f"{str(item.get('role', 'user')).upper()}: {str(item.get('content', '')).strip()}"
                    for item in prior_messages + [{"role": "user", "content": payload.idea}]
                    if str(item.get("content", "")).strip()
                ),
                provider=payload.provider,
                clarification_rounds=int(context.get("clarification_rounds") or 0),
            )
            state["idea_understanding"] = evaluation
            context["idea_understanding"] = evaluation
            yield _research_sse({"type": "understanding", "understanding": evaluation})
            if evaluation.get("degraded"):
                reason = evaluation.get("error") or "the model returned an unreadable assessment"
                yield _research_sse({
                    "type": "degraded",
                    "message": f"Couldn't assess your idea with the model ({reason}). The understanding score is an estimate.",
                })
            if evaluation["status"] == "READY":
                summary = (
                    "I think I have enough to understand your idea.\n\n"
                    f"**Here's what I'll research:**\n{evaluation['summary']}\n\n"
                    "Does this accurately reflect what you want?"
                )
                state.setdefault("ideas", []).append(payload.idea)
                state["summary"] = summary
                state["stage"] = "idea_confirmation"
                context["messages"] = prior_messages + [{"role": "user", "content": payload.idea}, {"role": "assistant", "content": summary}]
                context["summary"] = summary
                context["updated_at"] = datetime.now(timezone.utc).isoformat()
                path = save_research_state(project_id, state)
                yield _research_sse({"type": "confirmation", "state": normalize_research_state(state), "context": context, "path": str(path)})
                yield _research_sse({"type": "done", "state": normalize_research_state(state), "context": context, "path": str(path)})
                return
        current_recommendations = recommendations
        if stage == "component_selection":
            preferred_ids = await _discover_research_components(
                state=state,
                goal=combined_goal,
                provider=payload.provider,
            )
            with db_session(user_id) as discovery_session:
                refreshed_catalogue = catalogue_index(discovery_session)
            current_recommendations = _without_other_controllers(recommend_components(
                catalogue=refreshed_catalogue,
                goal=combined_goal,
                preferred_ids=preferred_ids,
            ), state)
        chunks: list[str] = []
        degraded = False
        try:
            async for chunk in stream_research_response(
                idea=payload.idea,
                recommendations=current_recommendations,
                provider=payload.provider or "deepseek",
                history=prior_messages,
                stage=stage,
                review_context=state.get("final_markdown", ""),
                board_context=_research_board_context(project, state),
            ):
                chunks.append(chunk)
                yield _research_sse({"type": "delta", "text": chunk})
        except Exception as exc:
            if chunks:
                yield _research_sse({"type": "error", "message": "The model connection was interrupted mid-response. Please retry."})
                return
            reason = " ".join(str(exc).split())[:300] or type(exc).__name__
            degraded = True
            fallback = research_fallback_response(
                idea=payload.idea,
                recommendations=current_recommendations,
                history=prior_messages,
                stage=stage,
            )
            chunks.append(fallback)
            yield _research_sse({
                "type": "degraded",
                "message": f"The research model is unavailable ({reason}). The reply below is a generic fallback, not a model answer.",
            })
            yield _research_sse({"type": "delta", "text": fallback})

        summary = "".join(chunks).strip()
        if not summary:
            yield _research_sse({"type": "error", "message": "The research agent returned an empty response."})
            return

        if stage in {"ideation", "component_selection"}:
            state.setdefault("ideas", []).append(payload.idea)
            state["summary"] = summary
            state["condensed_state"] = ""
            state["recommendations"] = current_recommendations
            if stage == "ideation":
                context["clarification_rounds"] = int(context.get("clarification_rounds") or 0) + 1
                state["clarification_rounds"] = context["clarification_rounds"]
        context["messages"] = prior_messages + [
            {"role": "user", "content": payload.idea},
            {"role": "assistant", "content": summary},
        ]
        context["summary"] = summary
        context["recommendations"] = current_recommendations
        context["updated_at"] = datetime.now(timezone.utc).isoformat()
        _update_advisory_board_decision(state, project, research_goal_text(state))
        path = save_research_state(project_id, state)
        done_event = {
            "type": "done",
            "state": normalize_research_state(state),
            "context": context,
            "path": str(path),
            "degraded": degraded,
            "free_research_checkpoint": checkpoint_reached,
        }
        yield _research_sse(done_event)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/select")
def select_components(project_id: str, payload: SelectRequest, user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)
        state = load_research_state(project_id)
        selected = [
            catalogue[cid].model_dump(mode="json")
            for cid in payload.selected_component_ids
            if cid in catalogue
        ]
        context = _context_or_none(state, payload.context_id)
        if payload.context_id and context is None:
            raise HTTPException(status_code=404, detail="Research context not found")
        if context is not None:
            context["selected_component_ids"] = [item["id"] for item in selected]
            context["selected_components"] = selected
            context["decision_notes"] = payload.notes
            state["active_context_id"] = context["id"]
        else:
            state["selected_components"] = selected
            state["decision_notes"] = payload.notes
        _sync_project_decision(state, catalogue)
        state["condensed_state"] = ""

        # Keep project.board_id — the single source of truth read by the top
        # nav target selector and the coding agent (get_device_for_project) —
        # in sync the moment the research selection changes a board, instead
        # of waiting until Phase 3 verify/advance. Without this, the top bar
        # and coding chat keep showing the pre-research board for the entire
        # research conversation, which is the "wrong board wins" bug.
        board = _apply_research_target_board(session, project, selected, state)
        decision = state.get("board_selection") or {}
        state["target_board_id"] = board.id if board else (
            decision.get("selected_board_id")
            if decision.get("source") in {"explicit", "requirements"}
            else None
        )
        session.commit()

        component_context = resolve_component_context(
            catalogue=catalogue,
            workbench=read_workbench(session, project).model_dump(),
            selected_component_ids=selected_component_ids(state),
        )

    manifest = write_component_manifest(project_id, component_context)
    install_results = (
        install_component_libraries(project_id, component_context)
        if payload.install_libraries else []
    )
    path = save_research_state(project_id, state)
    return {
        "state": state,
        "research_path": str(path),
        "component_manifest": str(manifest),
        "install_results": install_results,
    }


@router.post("/verify/stream")
async def stream_phase3_verification(
    project_id: str,
    payload: AdvanceRequest,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
) -> StreamingResponse:
    """Verify selected components sequentially and stream the persisted TODO state."""
    state = load_research_state(project_id)
    stage = state.get("stage", "ideation")
    if stage not in {"component_selection", "verification"}:
        raise HTTPException(status_code=409, detail=f"Phase 3 cannot start from {stage}.")
    selected_ids = list(dict.fromkeys(payload.selected_component_ids or selected_component_ids(state)))

    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)
        selected = [catalogue[cid].model_dump(mode="json") for cid in selected_ids if cid in catalogue]
        if not selected:
            raise HTTPException(status_code=422, detail="Select at least one component before starting Phase 3.")
        board = _apply_research_target_board(session, project, selected, state)
        if board is None:
            raise HTTPException(status_code=422, detail="Apply a suggested target board before starting Phase 3.")
        state["target_board_id"] = board.id
        session.commit()
        project_name = project.name
        workbench = read_workbench(session, project).model_dump()

    async def events():
        state["stage"] = "verification"
        state["selected_components"] = selected
        state["decision_notes"] = payload.notes.strip()
        state["component_verifications"] = []
        state["pin_assignments"] = []
        state["todos"] = phase3_todos(selected)
        board_decision = state.get("board_selection") or {}
        selected_decision = board_decision.get("selected") or {}
        selection_reasons = selected_decision.get("reasons") or []
        set_todo_status(
            state,
            "select:board",
            "completed",
            f"Selected {board.label} ({board.id}) from {board_decision.get('registry_size', 1)} registered targets"
            + (f": {selection_reasons[0]}" if selection_reasons else ""),
        )
        active = _context_or_none(state, state.get("active_context_id"))
        if active is not None:
            active["selected_component_ids"] = selected_ids
            active["selected_components"] = selected
            active["decision_notes"] = payload.notes.strip()
        state["components_markdown"] = render_components_markdown(state)
        save_research_state(project_id, state)
        yield _research_sse({"type": "state", "state": normalize_research_state(state)})

        verifications: list[dict[str, Any]] = []
        run_started_at = asyncio.get_running_loop().time()
        for index, component in enumerate(selected):
            todo_id = f"verify:{component['id']}"
            set_todo_status(state, todo_id, "in_progress", "Searching for authoritative datasheet evidence")
            state["verification_activity"] = {
                "status": "running",
                "component": component.get("name"),
                "component_id": component.get("id"),
                "index": index + 1,
                "total": len(selected),
                "phase": "starting",
                "title": f"Starting {component.get('name')} verification",
                "detail": "Preparing the sequential datasheet and catalogue cross-check.",
                "progress_percent": round(index / len(selected) * 78),
            }
            save_research_state(project_id, state)
            yield _research_sse({
                "type": "activity",
                "component": component.get("name"),
                "index": index + 1,
                "total": len(selected),
                "activity": state["verification_activity"],
                "state": normalize_research_state(state),
            })

            activity_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

            async def report_activity(activity: dict[str, Any]) -> None:
                await activity_queue.put(activity)

            verification_task = asyncio.create_task(
                verify_component_online(component, payload.provider, report_activity)
            )
            try:
                while not verification_task.done() or not activity_queue.empty():
                    try:
                        activity = await asyncio.wait_for(activity_queue.get(), timeout=1.25)
                    except asyncio.TimeoutError:
                        elapsed = int(asyncio.get_running_loop().time() - run_started_at)
                        yield _research_sse({
                            "type": "heartbeat",
                            "component": component.get("name"),
                            "index": index + 1,
                            "total": len(selected),
                            "elapsed_seconds": elapsed,
                        })
                        continue
                    step = max(1, min(int(activity.get("step") or 1), 5))
                    elapsed = int(asyncio.get_running_loop().time() - run_started_at)
                    progress_percent = round(((index + step / 6) / len(selected)) * 78)
                    enriched_activity = {
                        **activity,
                        "status": "running",
                        "component": component.get("name"),
                        "component_id": component.get("id"),
                        "index": index + 1,
                        "total": len(selected),
                        "elapsed_seconds": elapsed,
                        "progress_percent": progress_percent,
                    }
                    state["verification_activity"] = enriched_activity
                    set_todo_status(state, todo_id, "in_progress", str(activity.get("detail") or ""))
                    save_research_state(project_id, state)
                    yield _research_sse({
                        "type": "activity",
                        "activity": enriched_activity,
                        "state": normalize_research_state(state),
                    })
                verification = await verification_task
            except Exception as exc:
                fallback_pins = [
                    {
                        "name": str(pin.get("name") or pin.get("label") or ""),
                        "label": str(pin.get("label") or pin.get("name") or ""),
                        "role": str(pin.get("role") or "gpio"),
                        "voltage": pin.get("voltage") if isinstance(pin.get("voltage"), (int, float)) else None,
                        "capabilities": pin.get("capabilities"),
                    }
                    for pin in (component.get("pins") or [])
                    if isinstance(pin, dict) and (pin.get("name") or pin.get("label"))
                ]
                error_message = f"{type(exc).__name__}: {str(exc)[:240]}"
                verification = {
                    "component_id": component.get("id"),
                    "name": component.get("name"),
                    "datasheet_url": component.get("datasheet_url"),
                    "source_urls": component.get("verification_sources") or [],
                    "pins": fallback_pins,
                    "pin_count": len(fallback_pins),
                    "protocols": component.get("protocols") or [],
                    "operating_voltage": "Unresolved",
                    "configuration_notes": [],
                    "warnings": [f"Component verification failed safely and the catalogue record was retained: {error_message}"],
                    "verified": False,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                }
                state["verification_activity"] = {
                    "status": "warning",
                    "component": component.get("name"),
                    "component_id": component.get("id"),
                    "index": index + 1,
                    "total": len(selected),
                    "phase": "component_error",
                    "title": "Component check completed with a warning",
                    "detail": error_message,
                    "progress_percent": round(((index + 1) / len(selected)) * 78),
                }
                save_research_state(project_id, state)
                yield _research_sse({
                    "type": "component_warning",
                    "message": error_message,
                    "activity": state["verification_activity"],
                    "state": normalize_research_state(state),
                })
            finally:
                if not verification_task.done():
                    verification_task.cancel()
            if verification.get("needs_upload"):
                yield _research_sse({
                    "type": "datasheet_missing",
                    "component_id": verification.get("component_id"),
                    "component_name": verification.get("name"),
                    "message": verification.get("upload_prompt"),
                    "upload_endpoint": f"/api/projects/{project_id}/rag/upload",
                })
            try:
                with db_session(user_id) as verification_session:
                    persist_component_verification(verification_session, verification)
            except Exception as exc:
                db_warning = f"Catalogue update could not be saved: {type(exc).__name__}: {str(exc)[:200]}"
                verification.setdefault("warnings", []).append(db_warning)
                state["verification_activity"] = {
                    "status": "warning",
                    "component": component.get("name"),
                    "component_id": component.get("id"),
                    "index": index + 1,
                    "total": len(selected),
                    "phase": "database_warning",
                    "title": "Continuing without a catalogue update",
                    "detail": db_warning,
                    "progress_percent": round(((index + 1) / len(selected)) * 78),
                }
                save_research_state(project_id, state)
                yield _research_sse({
                    "type": "component_warning",
                    "message": db_warning,
                    "activity": state["verification_activity"],
                    "state": normalize_research_state(state),
                })
            verifications.append(verification)
            state["component_verifications"] = verifications
            detail = (
                f"{verification['pin_count']} pins; {', '.join(verification['protocols']) or 'protocol unresolved'}"
            )
            set_todo_status(state, todo_id, "completed" if verification.get("verified") else "warning", detail)
            state["verification_activity"] = {
                "status": "component_done",
                "component": verification.get("name"),
                "component_id": verification.get("component_id"),
                "index": index + 1,
                "total": len(selected),
                "phase": "component_done",
                "title": f"{verification.get('name')} checked",
                "detail": detail,
                "progress_percent": round(((index + 1) / len(selected)) * 78),
            }
            save_research_state(project_id, state)
            yield _research_sse({
                "type": "component_done",
                "verification": verification,
                "state": normalize_research_state(state),
            })

        set_todo_status(state, "design:pin-map", "in_progress")
        state["verification_activity"] = {
            "status": "running",
            "phase": "pin_design",
            "title": "Designing the board pin map",
            "detail": "Matching component signals to board capabilities and checking for conflicts.",
            "progress_percent": 84,
        }
        save_research_state(project_id, state)
        yield _research_sse({"type": "activity", "activity": state["verification_activity"], "state": normalize_research_state(state)})
        assignments = design_pin_assignments(board.model_dump(), verifications)
        state["pin_assignments"] = assignments
        from services.pin_design import check_design

        design_issues = check_design(board.model_dump(), verifications, assignments)
        state["design_issues"] = design_issues
        errors = sum(1 for item in design_issues if item["severity"] == "error")
        warnings = sum(1 for item in design_issues if item["severity"] == "warning")
        unresolved = sum(1 for item in assignments if item.get("status") != "resolved")
        set_todo_status(
            state, "design:pin-map",
            "completed" if unresolved == 0 and errors == 0 else "warning",
            f"{len(assignments)} assignments; {unresolved} not fully verified; {errors} design errors; {warnings} warnings",
        )

        state["verification_activity"] = {
            "status": "running",
            "phase": "diagrams",
            "title": "Generating integration diagrams",
            "detail": "Rendering the pin table and connection graph from the resolved assignments.",
            "progress_percent": 91,
        }
        save_research_state(project_id, state)
        yield _research_sse({"type": "activity", "activity": state["verification_activity"], "state": normalize_research_state(state)})
        state["pin_diagram_markdown"] = render_pin_diagram(board.model_dump(), assignments)
        state["connection_diagram_markdown"] = render_connection_diagram(board.model_dump(), assignments)
        set_todo_status(state, "design:diagrams", "completed")
        state["pin_configuration"] = build_pin_configuration(board.model_dump(), assignments, verifications)
        state["configuration_markdown"] = render_configuration(board.model_dump(), assignments, verifications)
        set_todo_status(state, "configure:pins", "completed")
        state["verification_activity"] = {
            "status": "running",
            "phase": "artifacts",
            "title": "Saving the final integration package",
            "detail": "Writing verification, diagrams, pin configuration, and final-review artifacts.",
            "progress_percent": 97,
        }
        save_research_state(project_id, state)
        yield _research_sse({"type": "activity", "activity": state["verification_activity"], "state": normalize_research_state(state)})
        set_todo_status(state, "review:approval", "in_progress", "Waiting for final review")
        state["verification_markdown"] = render_phase3_verification(project_name, board.model_dump(), verifications, assignments)
        state["final_markdown"] = render_final_markdown(project_name, state)

        with db_session(user_id) as artifact_session:
            artifact_project = get_project_or_404(artifact_session, project_id, user_id)
            refreshed_catalogue = catalogue_index(artifact_session)
            refreshed_selected = [
                refreshed_catalogue[cid].model_dump(mode="json")
                for cid in selected_ids
                if cid in refreshed_catalogue
            ]
            state["selected_components"] = refreshed_selected
            if active is not None:
                active["selected_components"] = refreshed_selected
            state["components_markdown"] = render_components_markdown(state)
            state["final_markdown"] = render_final_markdown(project_name, state)
            component_context = resolve_component_context(
                catalogue=refreshed_catalogue,
                workbench=workbench,
                selected_component_ids=selected_ids,
            )
            for path, content in {
                "components.md": state["components_markdown"],
                "verification.md": state["verification_markdown"],
                "pin-diagram.md": state["pin_diagram_markdown"],
                "connection-diagram.md": state["connection_diagram_markdown"],
                # A concise, stable handoff artifact for tooling that expects
                # one physical pin/connection document rather than two views.
                "pinconnection.md": "# Pin & Connection Map\n\n"
                    + state["pin_diagram_markdown"].strip()
                    + "\n\n"
                    + state["connection_diagram_markdown"].strip()
                    + "\n",
                "configuration.md": state["configuration_markdown"],
                "final-review.md": state["final_markdown"],
            }.items():
                _upsert_markdown(artifact_session, artifact_project, path, content)
            _upsert_markdown(
                artifact_session,
                artifact_project,
                "pin-config.json",
                json.dumps(state["pin_configuration"], indent=2) + "\n",
                language="json",
            )
            artifact_project.updated_at = now_utc()
            artifact_session.add(artifact_project)
            artifact_session.commit()

        write_component_manifest(project_id, {**component_context, "pin_assignments": assignments, "verifications": verifications})
        state["verification_activity"] = {
            "status": "completed",
            "phase": "completed",
            "title": "Phase 3 verification complete",
            "detail": "The final plan, diagrams, and pin configuration are ready for review.",
            "progress_percent": 100,
        }
        state["stage"] = "final_review"
        save_research_state(project_id, state)
        background_tasks.add_task(_sync_project_files, project_id, user_id)
        done_event = {
            "type": "done",
            "state": normalize_research_state(state),
            "artifacts": ["components.md", "verification.md", "pin-diagram.md", "connection-diagram.md", "pinconnection.md", "configuration.md", "pin-config.json", "final-review.md"],
        }
        try:
            done_event["applied_board_id"] = board.id
        except Exception:
            pass
        yield _research_sse(done_event)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/advance")
async def advance_research_workflow(
    project_id: str,
    payload: AdvanceRequest,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Advance the confirmed idea through plan, parts, verification, and Act mode."""
    state = load_research_state(project_id)
    stage = state.get("stage", "ideation")
    action = payload.action.strip().lower()
    expected_stage = (payload.expected_stage or "").strip().lower()
    recovered_stage = False
    if expected_stage and expected_stage != stage:
        # Older builds could delete research_state.json during DB→disk sync.
        # A client visibly sitting in component selection still has the exact
        # selected ids required to recover this one transition. Do not silently
        # replay ideation and generate plan.md a second time.
        if (
            stage == "ideation"
            and expected_stage == "component_selection"
            and payload.selected_component_ids
        ):
            stage = "component_selection"
            state["stage"] = stage
            recovered_stage = True
        else:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Workflow changed from {expected_stage or 'unknown'} to {stage}. "
                    "The latest state has been reloaded; review it and confirm again."
                ),
            )
    if stage == "idea_confirmation":
        if action == "edit":
            state["stage"] = "ideation"
            save_research_state(project_id, state)
            return {"state": normalize_research_state(state), "artifacts": [], "act_mode": False}
        if action != "confirm":
            raise HTTPException(status_code=409, detail="Confirm the idea or choose Edit first.")
        state["stage"] = "ideation"
        stage = "ideation"
    artifacts: list[str] = []
    install_results: list[dict[str, Any]] = []
    discovered_ids: list[str] = []
    manifest_context: dict[str, Any] | None = None
    goal = research_goal_text(state)
    if stage == "ideation" and action == "confirm" and goal.strip():
        # One model call turns the confirmed idea into board requirement
        # fields; rule-based requirements still apply if it fails.
        from services.board_profiles import extract_requirements_with_model
        from services.board_selection import user_research_text

        state["board_requirements"] = await extract_requirements_with_model(
            user_research_text(state), payload.provider,
        )
        try:
            discovered_ids = await asyncio.wait_for(
                _discover_research_components(
                    state=state,
                    goal=goal,
                    provider=payload.provider,
                ),
                timeout=COMPONENT_DISCOVERY_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            # The local catalogue is sufficient for recommend_components().
            state["component_discovery"] = {
                "status": "degraded",
                "message": "Optional component discovery timed out; using the local catalogue.",
                "searched_at": datetime.now(timezone.utc).isoformat(),
            }

    revised_plan: str | None = None
    if action == "revise":
        revision = payload.message.strip()
        if not revision:
            raise HTTPException(status_code=422, detail="Describe the requested edit.")
        if stage != "final_review":
            raise HTTPException(status_code=409, detail="Plan edits are accepted during Final Review.")
        revised_plan = await _incorporate_review_edit(
            state.get("plan_markdown") or "# Implementation Plan\n",
            revision,
            payload.provider,
        )

    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)
        board = registry.get(project.board_id) or registry.default()

        if action == "revise":
            state["plan_markdown"] = revised_plan or state.get("plan_markdown") or render_plan_markdown(project.name, state)
            state["review_revision"] = int(state.get("review_revision") or 0) + 1
            set_todo_status(state, "review:approval", "in_progress", f"Review round {state['review_revision'] + 1} requested")
            state["final_markdown"] = render_final_markdown(project.name, state)
            state["stage"] = "final_review"
            active = _context_or_none(state, state.get("active_context_id"))
            if active is not None:
                active["messages"] = [
                    *(active.get("messages") or []),
                    {"role": "user", "content": revision},
                    {
                        "role": "assistant",
                        "content": (
                            "I incorporated that edit into the implementation plan and regenerated "
                            "the final review. Please check the updated plan before approving it."
                        ),
                    },
                ]
                active["updated_at"] = datetime.now(timezone.utc).isoformat()
            _upsert_markdown(session, project, "plan.md", state["plan_markdown"])
            _upsert_markdown(session, project, "final-review.md", state["final_markdown"])
            artifacts.extend(["plan.md", "final-review.md"])
        elif stage == "ideation":
            # Re-rank the board now that the extracted requirements are known.
            try:
                _update_advisory_board_decision(state, project, goal)
            except Exception:
                pass
            recommendations = _without_other_controllers(recommend_components(
                catalogue=catalogue,
                goal=goal,
                preferred_ids=discovered_ids,
            ), state)
            state["recommendations"] = recommendations
            active = _context_or_none(state, state.get("active_context_id"))
            if active is not None:
                active["recommendations"] = recommendations
            state["plan_markdown"] = render_plan_markdown(project.name, state)
            state["stage"] = "component_selection"
            _upsert_markdown(session, project, "plan.md", state["plan_markdown"])
            artifacts.append("plan.md")
        elif stage == "component_selection":
            if recovered_stage and not state.get("plan_markdown"):
                plan_row = session.exec(
                    select(CodeFileRow).where(
                        CodeFileRow.project_id == project.id,
                        CodeFileRow.path == "plan.md",
                    )
                ).first()
                state["plan_markdown"] = (
                    plan_row.content if plan_row else render_plan_markdown(project.name, state)
                )
            selected = [catalogue[cid].model_dump(mode="json") for cid in payload.selected_component_ids if cid in catalogue]
            if not selected:
                raise HTTPException(status_code=422, detail="Select at least one component before confirming.")
            board = _apply_research_target_board(session, project, selected, state)
            if board is None:
                raise HTTPException(status_code=422, detail="Apply a suggested target board before confirming components.")
            state["target_board_id"] = board.id
            state["selected_components"] = selected
            state["decision_notes"] = payload.notes.strip()
            active = _context_or_none(state, state.get("active_context_id"))
            if active is not None:
                active["selected_component_ids"] = [item["id"] for item in selected]
                active["selected_components"] = selected
                active["decision_notes"] = payload.notes.strip()
            state["components_markdown"] = render_components_markdown(state)
            component_context = resolve_component_context(
                catalogue=catalogue,
                workbench=read_workbench(session, project).model_dump(),
                selected_component_ids=[item["id"] for item in selected],
            )
            state["verification_markdown"] = render_verification_markdown(
                project_name=project.name,
                board=board.model_dump(),
                state=state,
                component_context=component_context,
            )
            state["stage"] = "verification"
            _upsert_markdown(session, project, "components.md", state["components_markdown"])
            _upsert_markdown(session, project, "verification.md", state["verification_markdown"])
            # Writing the manifest resolves the project workspace through its
            # own DB session. Do it only after this transaction closes; nested
            # connections can exhaust the Supabase transaction-pooler slot and
            # leave the confirmation request waiting forever.
            manifest_context = component_context
            artifacts.extend(["components.md", "verification.md"])
        elif stage == "verification":
            state["final_markdown"] = render_final_markdown(project.name, state)
            state["stage"] = "final_review"
            _upsert_markdown(session, project, "final-review.md", state["final_markdown"])
            artifacts.append("final-review.md")
        elif stage == "final_review":
            if not state.get("todos"):
                state["todos"] = phase3_todos(state.get("selected_components") or [])
                for item in state["todos"]:
                    if str(item.get("id", "")).startswith(("select:", "verify:", "design:", "configure:")):
                        item["status"] = "completed"
                set_todo_status(state, "review:approval", "in_progress", "Waiting for final review")
            component_context = resolve_component_context(
                catalogue=catalogue,
                workbench=read_workbench(session, project).model_dump(),
                selected_component_ids=selected_component_ids(state),
            )
            install_results = install_component_libraries(project_id, component_context)
            ini_path = workspace_dir(project_id) / "platformio.ini"
            if ini_path.exists():
                ini_row = session.exec(
                    select(CodeFileRow).where(
                        CodeFileRow.project_id == project.id,
                        CodeFileRow.path == "platformio.ini",
                    )
                ).first()
                if not ini_row:
                    ini_row = CodeFileRow(project_id=project.id, path="platformio.ini", language="ini")
                ini_row.content = ini_path.read_text(encoding="utf-8")
                ini_row.updated_at = now_utc()
                session.add(ini_row)
            state["stage"] = "act"
            set_todo_status(state, "review:approval", "completed", "User approved the final review")
            set_todo_status(state, "act:dependencies", "completed", "Dependencies added to platformio.ini")
            state["final_markdown"] = render_final_markdown(project.name, state)
            _upsert_markdown(session, project, "final-review.md", state["final_markdown"])
            state["condensed_state"] = state["final_markdown"]
        else:
            return {"state": state, "stage": "act", "artifacts": [], "install_results": []}

        project.updated_at = now_utc()
        session.add(project)
        session.commit()

    save_research_state(project_id, state)
    if manifest_context is not None:
        write_component_manifest(project_id, manifest_context)
    # Disk/git materialisation is useful but is not part of the authoritative
    # stage transition. Let the HTTP response reach the UI before walking a
    # potentially large project tree.
    background_tasks.add_task(_sync_project_files, project_id, user_id)
    return {
        "state": normalize_research_state(state),
        "stage": state["stage"],
        "artifacts": artifacts,
        "install_results": install_results,
        "act_mode": state["stage"] == "act",
    }


@router.post("/phase3")
def prepare_phase3(
    project_id: str,
    install_libraries: bool = True,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        state = load_research_state(project_id)
        context = resolve_component_context(
            catalogue=catalogue_index(session),
            workbench=read_workbench(session, project).model_dump(),
            selected_component_ids=selected_component_ids(state),
        )
    manifest = write_component_manifest(project_id, context)
    install_results = install_component_libraries(project_id, context) if install_libraries else []
    download_result = (
        materialize_component_libraries(project_id, context)
        if install_libraries and all(result.get("success") for result in install_results)
        else None
    )
    return {
        "context": context,
        "manifest": str(manifest),
        "install_results": install_results,
        "download_result": download_result,
    }


@router.post("/condense")
async def condense_research(
    project_id: str,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)
    state = load_research_state(project_id)
    _sync_project_decision(state, catalogue)
    condensed, used_deepseek = await condense_research_with_deepseek(state)
    state["condensed_state"] = condensed
    state["condensed_by"] = "deepseek" if used_deepseek else "fallback"
    state["summary"] = condensed
    path = save_research_state(project_id, state)
    return {
        "state": state,
        "condensed_state": condensed,
        "provider_used": state["condensed_by"],
        "path": str(path),
    }


@router.post("/readme")
def generate_readme(project_id: str, user_id: str = Depends(get_current_user_id)) -> dict[str, Any]:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        catalogue = catalogue_index(session)
        component_context = resolve_component_context(
            catalogue=catalogue,
            workbench=read_workbench(session, project).model_dump(),
            selected_component_ids=selected_component_ids(load_research_state(project_id)),
        )
        board = registry.get(project.board_id) or registry.default()
        content = render_project_readme(
            project_name=project.name,
            board=board.model_dump(),
            research_state=load_research_state(project_id),
            component_context=component_context,
        )
        row = session.exec(
            select(CodeFileRow).where(
                CodeFileRow.project_id == project.id,
                CodeFileRow.path == "README.md",
            )
        ).first()
        if not row:
            row = CodeFileRow(project_id=project.id, path="README.md", language="markdown")
        row.content = content
        row.updated_at = now_utc()
        project.updated_at = now_utc()
        session.add(row)
        session.add(project)
        session.commit()

    write_component_manifest(project_id, component_context)
    try:
        from agent.git_manager import GitManager
        with db_session(user_id) as session:
            project = get_project_or_404(session, project_id, user_id)
            rows = session.exec(select(CodeFileRow).where(CodeFileRow.project_id == project.id)).all()
            files_dict = {r.path: {"language": r.language, "content": r.content} for r in rows}
        GitManager(project_id).sync_db_to_disk(files_dict)
    except Exception as exc:
        return {"path": "README.md", "content": content, "sync_warning": str(exc)}
    return {"path": "README.md", "content": content}
