"""Authenticated user onboarding profile APIs."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from core.security import get_current_user_id
from db.session import db_session
from schemas import ProjectLimitFeedback, UserOnboardingUpdate
from core.config import now_utc
from services.free_tier import DAILY_ACTION_MODE_TOKEN_LIMIT, action_allowance, get_profile, record_event, upsert_profile

router = APIRouter(prefix="/api/profile", tags=["Profile"])
PROFILE_COLUMNS = ("company_name", "phone_number", "role", "about", "primary_use_case", "company_size", "referral_source", "willing_to_pay", "project_limit_feedback", "completed_at")


def _profile_dict(row) -> dict | None:
    if row is None:
        return None
    return {name: getattr(row, name) for name in PROFILE_COLUMNS}


@router.get("/onboarding")
def onboarding_status(user_id: str = Depends(get_current_user_id)):
    with db_session() as session:
        row = get_profile(session, user_id)
        return {"completed": bool(row and row.completed_at), "profile": _profile_dict(row)}


@router.put("/onboarding")
def save_onboarding(payload: UserOnboardingUpdate, user_id: str = Depends(get_current_user_id)):
    values = payload.model_dump()
    for field in ("company_name", "about"):
        if values[field] is not None:
            values[field] = values[field].strip() or None
    fields = {k: values.get(k) for k in ("company_name", "phone_number", "role", "about", "primary_use_case", "company_size", "referral_source")}
    row = upsert_profile(user_id, completed_at=now_utc(), **fields)
    return {"completed": True, "profile": _profile_dict(row)}


@router.post("/project-limit-feedback")
def save_project_limit_feedback(payload: ProjectLimitFeedback, user_id: str = Depends(get_current_user_id)):
    now = now_utc()
    upsert_profile(
        user_id,
        keep_existing=("willingness_prompted_at",),
        willing_to_pay=payload.willing_to_pay,
        project_limit_feedback=(payload.feedback or "").strip() or None,
        willingness_prompted_at=now,
        willingness_answered_at=now,
    )
    # Count this answer in the admin funnel like the other prompts.
    record_event(user_id, "willingness_prompt_shown", metadata={"funnel": "project_limit"})
    record_event(user_id, "willingness_yes" if payload.willing_to_pay else "willingness_no", metadata={"funnel": "project_limit"})
    return {"saved": True}

@router.get("/action-mode-allowance")
def get_action_mode_allowance(user_id: str = Depends(get_current_user_id)):
    # This endpoint is informational: an exhausted allowance must be returned
    # to the client so it can decide whether the one-time conversion modal is
    # appropriate, rather than becoming a generic HTTP error.
    return action_allowance(user_id, enforce=False)

@router.post("/willingness-response")
def save_willingness_response(willing_to_pay: bool, funnel: str = "action_limit", user_id: str = Depends(get_current_user_id)):
    upsert_profile(user_id, willing_to_pay=willing_to_pay, willingness_answered_at=now_utc())
    record_event(user_id, "willingness_yes" if willing_to_pay else "willingness_no", metadata={"funnel": funnel[:40]})
    return {"saved": True}


@router.post("/willingness-prompt-shown")
def willingness_prompt_shown(funnel: str = "action_limit", user_id: str = Depends(get_current_user_id)):
    upsert_profile(user_id, keep_existing=("willingness_prompted_at",), willingness_prompted_at=now_utc())
    record_event(user_id, "willingness_prompt_shown", metadata={"funnel": funnel[:40]})
    return {"saved": True}
