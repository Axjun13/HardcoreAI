"""Project CRUD."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Body, Depends
from sqlmodel import select
import threading
from fastapi import HTTPException
from core.config import now_utc
from core.security import get_current_user_id
from db.models import CodeFileRow, ConversationRow, ProjectRow
from db.session import db_session
from schemas import ProjectCreate, ProjectOut, ProjectUpdate
from services.projects import default_files, default_project_path, get_project_or_404, project_out
from agent.git_manager import GitManager
from services.free_tier import FREE_PROJECT_LIMIT, project_limit_unlocked, record_event, user_lock

router = APIRouter()


@router.post("/api/pick-folder")
def pick_folder(user_id: str = Depends(get_current_user_id)) -> dict[str, str | None]:
    """Open a native OS folder picker on the server machine and return the chosen path."""
    result: dict[str, str | None] = {"path": None}

    def _show_dialog():
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        result["path"] = filedialog.askdirectory(title="Choose project location") or None
        root.destroy()

    t = threading.Thread(target=_show_dialog)
    t.start()
    t.join()
    return result

@router.get("/api/projects", response_model=list[ProjectOut])
def list_projects(user_id: str = Depends(get_current_user_id)) -> list[ProjectOut]:
    with db_session(user_id) as session:
        projects = session.exec(
            select(ProjectRow).where(ProjectRow.user_id == UUID(user_id)).order_by(ProjectRow.updated_at.desc())
        ).all()
        return [project_out(p) for p in projects]



@router.post("/api/projects", response_model=ProjectOut)
def create_project(payload: ProjectCreate, user_id: str = Depends(get_current_user_id)) -> ProjectOut:
    project_name = payload.name.strip()
    if not project_name:
        raise HTTPException(status_code=422, detail="Project name cannot be empty.")

    with db_session(user_id) as session:
        # Serialize the check and insert per user so two simultaneous requests
        # cannot bypass the default two-project allowance.
        with user_lock(session, user_id, "create-project"):
            project_count = session.exec(
                select(ProjectRow).where(ProjectRow.user_id == UUID(user_id))
            ).all()
            unlocked = project_limit_unlocked(session, user_id)
            if len(project_count) >= FREE_PROJECT_LIMIT and not unlocked:
                raise HTTPException(
                    status_code=403,
                    detail=f"Project limit reached. Each account can create up to {FREE_PROJECT_LIMIT} projects. Contact an administrator to unlock additional projects.",
                )

            is_import = bool(payload.path)
            local_path = Path(payload.path).expanduser() if is_import else default_project_path(project_name)
            local_path.mkdir(parents=True, exist_ok=is_import)

            from boards.registry import registry
            # Allow creating projects without an initial board selection. Keep
            # `default_files` backwards-compatible by passing the optional
            # board_id only when provided; when no board is selected, pass
            # None so `default_files` does NOT fall back to the registry
            # default and will therefore avoid generating a platformio.ini
            # pre-configured for Blue Pill. Persist an empty string in the DB
            # only for compatibility with older schemas that disallow NULL.
            resolved_board_id_db = payload.board_id or ""
            resolved_board_id_for_files = payload.board_id or None
            project = ProjectRow(
                name=project_name,
                description=payload.description.strip(),
                user_id=UUID(user_id),
                path=str(local_path),
                board_id=resolved_board_id_db,
            )
            session.add(project)
            session.commit()
            session.refresh(project)

        if is_import:
            # Register whatever's actually on disk — don't touch existing files.
            _register_existing_files(session, project, local_path)
        else:
            files = default_files(project.name, resolved_board_id_for_files)
            for path, language, content in files:
                session.add(CodeFileRow(project_id=project.id, path=path, language=language, content=content))

            files_dict = {p: {"language": l, "content": c} for p, l, c in files}
            git_mgr = GitManager(str(project.id))
            git_mgr.sync_db_to_disk(files_dict)

            import os, subprocess
            for rel_path, _language, content in files:
                full_path = os.path.join(project.path, rel_path)
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                with open(full_path, "w", encoding="utf-8") as f:
                    f.write(content)
            try:
                subprocess.run(["git", "init"], cwd=project.path, check=True, capture_output=True)
                subprocess.run(["git", "config", "user.name", "HardcoreAI Copilot"], cwd=project.path, capture_output=True)
                subprocess.run(["git", "config", "user.email", "copilot@hardcore-ai.local"], cwd=project.path, capture_output=True)
                subprocess.run(["git", "add", "."], cwd=project.path, capture_output=True)
                subprocess.run(["git", "commit", "-m", "Initial commit from HardcoreAI template"], cwd=project.path, capture_output=True)
                hash_res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project.path, capture_output=True, text=True)
                if hash_res.returncode == 0:
                    project.version_number = hash_res.stdout.strip()
            except Exception as e:
                print(f"Failed to auto-init git in {project.path}: {e}")

        session.commit()
        session.refresh(project)
        record_event(user_id, "project_created", str(project.id))
        return project_out(project)

_TEXT_EXTS_HINT = {".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".ino": "cpp",
                   ".py": "python", ".md": "markdown", ".ini": "ini", ".json": "json",
                   ".txt": "plaintext", ".yml": "yaml", ".yaml": "yaml"}

def _register_existing_files(session, project, root: Path) -> None:
    from services.projects import build_disk_tree, _is_binary_path

    def walk(nodes):
        for node in nodes:
            if node["isFolder"]:
                walk(node["children"])
            elif not node.get("isBinary"):
                full = root / node["path"].lstrip("/")
                try:
                    content = full.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                ext = full.suffix.lower()
                language = _TEXT_EXTS_HINT.get(ext, "plaintext")
                session.add(CodeFileRow(
                    project_id=project.id,
                    path=node["path"].lstrip("/"),
                    language=language,
                    content=content,
                ))

    walk(build_disk_tree(root))


@router.get("/api/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, user_id: str = Depends(get_current_user_id)) -> ProjectOut:
    with db_session(user_id) as session:
        return project_out(get_project_or_404(session, project_id, user_id))


@router.patch("/api/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, payload: ProjectUpdate, user_id: str = Depends(get_current_user_id)) -> ProjectOut:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        if payload.name is not None:
            project.name = payload.name.strip()
        if payload.description is not None:
            project.description = payload.description.strip()
        project.updated_at = now_utc()
        session.add(project)
        session.commit()
        session.refresh(project)
        return project_out(project)


@router.delete("/api/projects/{project_id}")
def delete_project(project_id: str, user_id: str = Depends(get_current_user_id)) -> dict[str, bool]:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        # ON DELETE CASCADE handles code_files / project_components /
        # project_connections, but we delete explicitly for clarity.
        for row in session.exec(
            select(CodeFileRow).where(CodeFileRow.project_id == project.id)
        ).all():
            session.delete(row)
        session.delete(project)
        session.commit()
        return {"deleted": True}


# --- Chat history (one JSON list per project) -------------------------------
# The frontend used to read and write this table straight through Supabase;
# with the local database it goes through the backend like everything else.

@router.get("/api/projects/{project_id}/conversation")
def get_conversation(project_id: str, user_id: str = Depends(get_current_user_id)) -> dict:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        row = session.exec(select(ConversationRow).where(ConversationRow.project_id == project.id)).first()
        return {"history": row.history if row and isinstance(row.history, list) else []}


@router.put("/api/projects/{project_id}/conversation")
def save_conversation(project_id: str, payload: dict = Body(...), user_id: str = Depends(get_current_user_id)) -> dict:
    history = payload.get("history")
    if not isinstance(history, list):
        raise HTTPException(status_code=422, detail="history must be a list")
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        row = session.exec(select(ConversationRow).where(ConversationRow.project_id == project.id)).first()
        if row is None:
            row = ConversationRow(project_id=project.id, history=history)
            session.add(row)
        else:
            row.history = history
            row.updated_at = now_utc()
            session.add(row)
        session.commit()
    return {"saved": True, "count": len(history)}


@router.delete("/api/projects/{project_id}/conversation")
def delete_conversation(project_id: str, user_id: str = Depends(get_current_user_id)) -> dict:
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        row = session.exec(select(ConversationRow).where(ConversationRow.project_id == project.id)).first()
        if row is not None:
            session.delete(row)
            session.commit()
    return {"deleted": True}
