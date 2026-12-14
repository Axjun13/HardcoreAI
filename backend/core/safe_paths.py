"""Project-relative file paths that cannot escape the project folder.

File paths come from the editor, the AI agent and imported projects. Every
place that turns one into a path on disk must go through here, or a name like
``../../x`` or ``C:/Windows/x`` writes outside the project.
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath


class UnsafePathError(ValueError):
    """The path is absolute, empty, or leaves the project folder."""


def clean_relative_path(path: str) -> str:
    """Return *path* as a normalised POSIX path inside the project, or raise.

    Leading slashes are dropped ("/src/main.cpp" is the editor's spelling of
    "src/main.cpp"); drive letters, ``..`` and NUL bytes are refused.
    """
    raw = (path or "").replace("\\", "/")
    if "\x00" in raw:
        raise UnsafePathError("File names cannot contain NUL characters.")
    raw = raw.lstrip("/")
    parts = [p for p in PurePosixPath(raw).parts if p not in ("", ".")]
    if not parts:
        raise UnsafePathError("A file path is required.")
    if any(p == ".." for p in parts) or ":" in parts[0]:
        raise UnsafePathError(f"'{path}' points outside the project folder.")
    return "/".join(parts)


def resolve_inside(root: Path, path: str) -> Path:
    """The absolute path of project file *path* under *root*, checked to stay there
    (also after symlinks are resolved)."""
    rel = clean_relative_path(path)
    base = Path(root).resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise UnsafePathError(f"'{path}' points outside the project folder.")
    return target
