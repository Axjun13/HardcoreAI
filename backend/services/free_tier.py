"""Server-owned Free-tier entitlements, limits, and experiment events."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, text
from sqlmodel import select

from core.config import IS_SQLITE, now_utc
from db.models import AIUsageRow, ProductEventRow, UserProfileRow
from db.session import db_session

FREE_PROJECT_LIMIT = 2
FREE_RESEARCH_CHECKPOINT_PERCENT = 25
# Research did not previously have a server-backed prompt meter.  Eight
# prompts is the defined free Research allowance used solely for the meter and
# the one-time conversion checkpoint; users may continue normally afterwards.
FREE_RESEARCH_PROMPT_ALLOWANCE = 8
DAILY_ACTION_MODE_TOKEN_LIMIT = 500_000


_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()


@contextmanager
def user_lock(session, user_id: str, purpose: str):
    """Serialize a check-then-write per user.

    Postgres: a transaction-scoped advisory lock (several backends may share the
    database). SQLite: a process lock — the desktop backend is the only writer.
    """
    key = f"{user_id}:{purpose}"
    if IS_SQLITE:
        with _LOCAL_LOCKS_GUARD:
            lock = _LOCAL_LOCKS.setdefault(key, threading.Lock())
        with lock:
            yield
        return
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"), {"lock_key": key})
    yield


def get_profile(session, user_id: str) -> UserProfileRow | None:
    try:
        return session.get(UserProfileRow, UUID(str(user_id)))
    except ValueError:
        return None


def upsert_profile(user_id: str, *, keep_existing: tuple[str, ...] = (), **fields) -> UserProfileRow:
    """Insert or update one user's profile row.

    Fields named in ``keep_existing`` are only written when the stored value is
    empty (e.g. the first time a prompt was shown).
    """
    with db_session() as session:
        row = get_profile(session, user_id)
        if row is None:
            row = UserProfileRow(user_id=UUID(str(user_id)))
            session.add(row)
        for name, value in fields.items():
            if name in keep_existing and getattr(row, name) is not None:
                continue
            setattr(row, name, value)
        row.updated_at = now_utc()
        session.commit()
        session.refresh(row)
        return row


def is_premium(user_id: str) -> bool:
    with db_session() as session:
        row = get_profile(session, user_id)
        return bool(row and row.premium_unlocked)


def project_limit_unlocked(session, user_id: str) -> bool:
    row = get_profile(session, user_id)
    return bool(row and (row.project_limit_unlocked or row.premium_unlocked))


def record_event(user_id: str, event_type: str, project_id: str | None = None, metadata: dict | None = None) -> None:
    """Persist product funnel events without adding personal data."""
    try:
        uid = UUID(str(user_id))
    except ValueError:
        return
    with db_session() as session:
        session.add(ProductEventRow(
            user_id=uid,
            project_id=int(project_id) if project_id and str(project_id).isdigit() else None,
            event_type=event_type,
            event_metadata=metadata or {},
        ))
        session.commit()


def _utc_day_start() -> datetime:
    now = now_utc()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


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
        profile = get_profile(session, user_id)
        premium = bool(profile and profile.premium_unlocked)
        willingness_answered = bool(profile and profile.willingness_answered_at)
        if premium:
            return {"premium": True, "limit": None, "used": 0, "remaining": None, "willingness_answered": willingness_answered}
        with user_lock(session, user_id, "action-quota"):
            used = int(session.exec(
                select(func.coalesce(func.sum(AIUsageRow.total_tokens), 0)).where(
                    AIUsageRow.user_id == UUID(str(user_id)),
                    AIUsageRow.request_type == "agent",
                    AIUsageRow.created_at >= _utc_day_start(),
                )
            ).one() or 0)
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
