"""Authenticated user onboarding profile APIs."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from core.security import get_current_user_id
from db.session import db_session
from schemas import ProjectLimitFeedback, UserOnboardingUpdate
from services.free_tier import DAILY_ACTION_MODE_TOKEN_LIMIT, action_allowance, record_event

router = APIRouter(prefix="/api/profile", tags=["Profile"])
PROFILE_COLUMNS = "company_name, phone_number, role, about, primary_use_case, company_size, referral_source, willing_to_pay, project_limit_feedback, completed_at"


@router.get("/onboarding")
def onboarding_status(user_id: str = Depends(get_current_user_id)):
    with db_session() as session:
        row = session.execute(
            text(f"SELECT {PROFILE_COLUMNS} FROM public.user_profiles WHERE user_id=:user_id"),
            {"user_id": user_id},
        ).mappings().first()
    return {"completed": bool(row and row["completed_at"]), "profile": dict(row) if row else None}


@router.put("/onboarding")
def save_onboarding(payload: UserOnboardingUpdate, user_id: str = Depends(get_current_user_id)):
    values = payload.model_dump()
    for field in ("company_name", "about"):
        if values[field] is not None:
            values[field] = values[field].strip() or None
    with db_session() as session:
        row = session.execute(
            text(f"""INSERT INTO public.user_profiles
                (user_id, company_name, phone_number, role, about, primary_use_case, company_size, referral_source, completed_at, updated_at)
                VALUES (:user_id, :company_name, :phone_number, :role, :about, :primary_use_case, :company_size, :referral_source, now(), now())
                ON CONFLICT (user_id) DO UPDATE SET
                  company_name=EXCLUDED.company_name, phone_number=EXCLUDED.phone_number, role=EXCLUDED.role, about=EXCLUDED.about,
                  primary_use_case=EXCLUDED.primary_use_case, company_size=EXCLUDED.company_size,
                  referral_source=EXCLUDED.referral_source, completed_at=now(), updated_at=now()
                RETURNING {PROFILE_COLUMNS}"""),
            {"user_id": user_id, **values},
        ).mappings().one()
        session.commit()
    return {"completed": True, "profile": dict(row)}


@router.post("/project-limit-feedback")
def save_project_limit_feedback(payload: ProjectLimitFeedback, user_id: str = Depends(get_current_user_id)):
    with db_session() as session:
        session.execute(text("""
            INSERT INTO public.user_profiles (user_id, willing_to_pay, project_limit_feedback,
              willingness_prompted_at, willingness_answered_at, updated_at)
            VALUES (:user_id, :willing_to_pay, :feedback, now(), now(), now())
            ON CONFLICT (user_id) DO UPDATE SET
              willing_to_pay=EXCLUDED.willing_to_pay,
              project_limit_feedback=EXCLUDED.project_limit_feedback,
              willingness_prompted_at=COALESCE(user_profiles.willingness_prompted_at, now()),
              willingness_answered_at=now(),
              updated_at=now()
        """), {"user_id": user_id, "willing_to_pay": payload.willing_to_pay, "feedback": (payload.feedback or "").strip() or None})
        session.commit()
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
    with db_session() as session:
        session.execute(text("""INSERT INTO public.user_profiles (user_id, willing_to_pay, willingness_answered_at, updated_at)
          VALUES (:id, :answer, now(), now())
          ON CONFLICT (user_id) DO UPDATE SET willing_to_pay=EXCLUDED.willing_to_pay, willingness_answered_at=now(), updated_at=now()"""), {"id": user_id, "answer": willing_to_pay})
        session.commit()
    record_event(user_id, "willingness_yes" if willing_to_pay else "willingness_no", metadata={"funnel": funnel[:40]})
    return {"saved": True}

@router.post("/willingness-prompt-shown")
def willingness_prompt_shown(funnel: str = "action_limit", user_id: str = Depends(get_current_user_id)):
    with db_session() as session:
        session.execute(text("""INSERT INTO public.user_profiles (user_id, willingness_prompted_at, updated_at)
          VALUES (:id, now(), now()) ON CONFLICT (user_id) DO UPDATE SET willingness_prompted_at=COALESCE(user_profiles.willingness_prompted_at, now()), updated_at=now()"""), {"id": user_id})
        session.commit()
    record_event(user_id, "willingness_prompt_shown", metadata={"funnel": funnel[:40]})
    return {"saved": True}
