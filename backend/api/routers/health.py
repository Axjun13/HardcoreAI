"""Health check.

The Windows launcher polls this to know the backend is up, and uses ``app`` to
tell a running HardcoreAI apart from another program on the same port.
"""

from __future__ import annotations

from fastapi import APIRouter

from core.paths import BACKEND_DIR

router = APIRouter()


def app_version() -> str:
    """The release version (VERSION at the repository or install root)."""
    try:
        return (BACKEND_DIR.parent / "VERSION").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


@router.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "hardcoreai", "version": app_version()}
