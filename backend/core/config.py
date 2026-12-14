"""Application configuration and small shared helpers.

Loads ``backend/.env`` (development only — an installed app has none) and
chooses the database:

* ``DATABASE_URL`` set  -> that database (the Supabase Postgres used in development).
* ``DATABASE_URL`` unset -> a local SQLite file in the user's data directory.
  This is what the packaged desktop app uses: each install keeps its own projects
  and never holds a shared database password.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

# backend/ — the directory that contains this package's parent.
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=True)

from core.paths import DATA_DIR  # noqa: E402


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    # HARDCOREAI_LOCAL_DB=1 forces the local database even when backend/.env
    # names a server (tests, and trying the desktop mode in development).
    if os.environ.get("HARDCOREAI_LOCAL_DB", "").lower() in {"1", "true", "yes"}:
        url = ""
    if not url:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(DATA_DIR / 'hardcoreai.db').as_posix()}"
    if "YOUR-PASSWORD" in url:
        raise RuntimeError(
            "DATABASE_URL still contains the YOUR-PASSWORD placeholder. "
            "Edit backend/.env, or remove DATABASE_URL to use the local database."
        )
    return url


DATABASE_URL = _database_url()
IS_SQLITE = DATABASE_URL.startswith("sqlite")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
