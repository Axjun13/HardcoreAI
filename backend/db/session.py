"""Database engine and session management.

SQLite (the desktop default): one local file per install; the backend is the
only client, so ownership is enforced by the queries (``user_id`` filters).

Postgres (development against Supabase): ``db_session(user_id)`` also sets the
RLS context (``authenticated`` role + the JWT ``sub`` claim) so row-level
security policies scope every query to that user.
"""

from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import event, text
from sqlmodel import Session, create_engine

from core.config import DATABASE_URL, IS_SQLITE

if IS_SQLITE:
    # FastAPI runs sync endpoints in a thread pool, so the connection must be
    # usable from any thread; the timeout waits out a concurrent writer.
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()
else:
    # psycopg (v3) connection. pool_pre_ping recovers from Supabase idle drops.
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)


@contextmanager
def db_session(user_id: str | None = None):
    with Session(engine) as session:
        if user_id and not IS_SQLITE:
            try:
                session.execute(text("SET LOCAL ROLE authenticated"))
                session.execute(
                    text("SELECT set_config('request.jwt.claim.sub', :user_id, true)"),
                    {"user_id": str(user_id)},
                )
            except Exception as e:
                raise RuntimeError(f"Failed to configure session RLS context: {e}")
        yield session
