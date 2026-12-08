"""Server-owned Free-tier entitlements, limits, and experiment events."""
from __future__ import annotations

from sqlalchemy import text

from db.session import db_session

FREE_PROJECT_LIMIT = 2
FREE_RESEARCH_CHECKPOINT_PERCENT = 25
# Research did not previously have a server-backed prompt meter.  Eight
# prompts is the defined free Research allowance used solely for the meter and
# the one-time conversion checkpoint; users may continue normally afterwards.
FREE_RESEARCH_PROMPT_ALLOWANCE = 8
DAILY_ACTION_MODE_TOKEN_LIMIT = 500_000


def is_premium(user_id: str) -> bool:
    with db_session() as session:
        return bool(session.execute(text("SELECT COALESCE(premium_unlocked, false) FROM public.user_profiles WHERE user_id=:id"), {"id": user_id}).scalar())


def record_event(user_id: str, event_type: str, project_id: str | None = None, metadata: dict | None = None) -> None:
    """Persist product funnel events without adding personal data."""
    with db_session() as session:
        session.execute(text("""INSERT INTO public.product_events (user_id, project_id, event_type, metadata)
            VALUES (:user_id, CAST(:project_id AS bigint), :event_type, CAST(:metadata AS jsonb))"""), {
            "user_id": user_id, "project_id": project_id if project_id and str(project_id).isdigit() else None,
            "event_type": event_type, "metadata": __import__('json').dumps(metadata or {}),
        })
        session.commit()


def action_allowance(
    user_id: str,
    *,
    project_id: str | None = None,
    requested_tokens: int = 0,
    enforce: bool = True,
) -> dict:
    """Check the UTC daily allowance before each Action/agent model request.

    The provider's maximum completion plus a conservative prompt estimate is
    included in the check, so a request cannot knowingly overrun the limit.
    """
    with db_session() as session:
        profile = session.execute(
            text("""SELECT COALESCE(premium_unlocked, false) AS premium,
                      willingness_answered_at
                   FROM public.user_profiles WHERE user_id=:id"""),
            {"id": user_id},
        ).mappings().first()
        premium = bool(profile and profile["premium"])
        willingness_answered = bool(profile and profile["willingness_answered_at"])
        if premium:
            return {"premium": True, "limit": None, "used": 0, "remaining": None, "willingness_answered": willingness_answered}
        # Keep the whole label in one bound value.  SQLAlchemy parses
        # ``:action`` even when it appears inside a quoted SQL literal, which
        # previously made every Action-mode request fail before the LLM ran.
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": f"{user_id}:action-quota"},
        )
        used = int(session.execute(text("""SELECT COALESCE(sum(total_tokens), 0) FROM public.ai_usage
            WHERE user_id=:id AND request_type='agent'
              AND created_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"""), {"id": user_id}).scalar() or 0)
        remaining = max(0, DAILY_ACTION_MODE_TOKEN_LIMIT - used)
        exhausted = used >= DAILY_ACTION_MODE_TOKEN_LIMIT or requested_tokens > remaining
        if exhausted and enforce:
            record_event(user_id, "free_daily_500k_limit_reached", project_id, {"used_tokens": used})
            raise FreeTierLimitError(used, remaining)
        return {
            "premium": False,
            "limit": DAILY_ACTION_MODE_TOKEN_LIMIT,
            "used": used,
            "remaining": remaining,
            "exhausted": exhausted,
            "willingness_answered": willingness_answered,
        }


class FreeTierLimitError(RuntimeError):
    def __init__(self, used: int, remaining: int):
        super().__init__("Daily Free Action Mode token limit reached.")
        self.used = used
        self.remaining = remaining
