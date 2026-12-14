"""RAG document management — upload, list, search, delete reference manuals."""

from __future__ import annotations

import shutil
import threading
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    UploadFile,
)

from core.security import get_current_user_id
from db.session import db_session
from rag import RAGService
from rag.service import SCOPE_LIBRARY, SCOPE_PROJECT
from schemas import RagQueryRequest
from services.projects import get_project_or_404

router = APIRouter()


# Upload ingest state per (user, project, file): "indexing" while the
# background task runs, or the failure reason. Files absent here are either
# indexed (they have chunks) or have no searchable text.
_INGEST_STATE: dict[tuple[str, str, str], str] = {}
_INGEST_LOCK = threading.Lock()
INDEXING = "indexing"


def _set_ingest_state(user_id: str, project_id: str, names: list[str], state: str | None) -> None:
    with _INGEST_LOCK:
        for name in names:
            key = (str(user_id), str(project_id), name)
            if state is None:
                _INGEST_STATE.pop(key, None)
            else:
                _INGEST_STATE[key] = state


def _ingest_state(user_id: str, project_id: str, name: str) -> str | None:
    with _INGEST_LOCK:
        return _INGEST_STATE.get((str(user_id), str(project_id), name))


def _ingest_in_background(user_id: str, project_id: str, temp_dir: str):
    names = [f.name for f in Path(temp_dir).iterdir() if f.is_file()]
    try:
        svc = RAGService(user_id=user_id, project_id=project_id)
        staged = svc.stage_documents(Path(temp_dir).iterdir())
        result = svc.ingest() if staged else {"returncode": 0}
        if result.get("returncode", 0) != 0:
            reason = str(result.get("stderr") or "indexing failed").strip().splitlines()[-1][:200]
            _set_ingest_state(user_id, project_id, names, f"failed: {reason}")
        else:
            _set_ingest_state(user_id, project_id, names, None)
    except Exception as exc:  # keep the reason for the document list
        _set_ingest_state(user_id, project_id, names, f"failed: {str(exc)[:200] or type(exc).__name__}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@router.post("/api/projects/{project_id}/rag/upload")
async def upload_documents(
    project_id: str,
    background_tasks: BackgroundTasks,
    documents: list[UploadFile] = File(...),
    user_id: str = Depends(get_current_user_id),
):
    if not documents:
        raise HTTPException(status_code=400, detail="No files uploaded")

    # Verify project exists for user
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)

    # Save immediately to a temp dir so we don't block the request long
    tmpdir = tempfile.mkdtemp()
    tmp_path = Path(tmpdir)
    for doc in documents:
        if doc.filename:
            file_path = tmp_path / Path(doc.filename).name
            with open(file_path, "wb") as f:
                shutil.copyfileobj(doc.file, f)

    _set_ingest_state(user_id, project_id, [f.name for f in tmp_path.iterdir()], INDEXING)
    background_tasks.add_task(_ingest_in_background, user_id, project_id, tmpdir)
    return {"message": "Files uploaded successfully and are being ingested."}


def _document_entries(svc: RAGService, scope: str) -> list[dict]:
    """Describe the files in one store's documents folder.

    Each entry includes ``name``, ``size``, ``source`` (``"web"`` for scraped
    pages and PDFs, ``"pdf"`` for uploaded files), ``url`` (web documents
    only), ``scope`` (``"project"`` or ``"library"``) and ``trust_tier``
    (``"vendor"``, ``"web"`` or ``"user_upload"``).
    """
    if not svc.config.data_dir.exists():
        return []

    from rag.service import WEB_PREFIX, trust_tier_for_url

    web_pdfs = svc.web_sources()
    chunk_counts = svc.chunk_counts()
    documents = []
    for f in sorted(svc.config.data_dir.iterdir()):
        if not f.is_file():
            continue
        is_web = f.name.startswith(WEB_PREFIX)
        source_url = web_pdfs.get(f.name, "")
        if is_web and not source_url:
            # Read only the first line to extract the stored URL header.
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    first_line = fh.readline().rstrip()
                if first_line.startswith("# source: "):
                    source_url = first_line[len("# source: "):]
            except OSError:
                pass
        documents.append({
            "name": f.name,
            "size": f.stat().st_size,
            "source": "web" if is_web else "pdf",
            "url": source_url,
            "scope": scope,
            "trust_tier": trust_tier_for_url(source_url) if is_web else "user_upload",
            **_document_status(svc, f.name, chunk_counts.get(f.name, 0)),
        })
    return documents


def _document_status(svc: RAGService, name: str, chunks: int) -> dict:
    """``status``: indexing, ready, failed (with ``error``) or no_text."""
    state = _ingest_state(svc.user_id or "", svc.project_id or "", name) if svc.project_id else None
    if state == INDEXING:
        return {"chunks": chunks, "status": "indexing"}
    if state and state.startswith("failed: "):
        return {"chunks": chunks, "status": "failed", "error": state[len("failed: "):]}
    if chunks > 0:
        return {"chunks": chunks, "status": "ready"}
    return {"chunks": 0, "status": "no_text",
            "error": "No searchable text was found in this file (a scanned PDF needs OCR first)."}


def _board_family(board_id: str | None) -> str:
    """MCU family of a board id, or "" when unknown."""
    if not board_id:
        return ""
    try:
        from boards.registry import registry

        board = registry.get(board_id)
    except Exception:
        return ""
    family = getattr(board, "family", "") if board else ""
    return "" if not family or family.startswith("unknown") else family


def _pack_entries(selected: list[str] | None, family: str) -> dict:
    from rag.packs import installed_packs, load_catalog, packs_for

    active = {p["id"] for p in packs_for(selected, family)}
    installed = [
        {
            "id": p["id"],
            "title": p.get("title", p["id"]),
            "version": p.get("version", ""),
            "families": p.get("families", []),
            "documents": len(p.get("documents", [])),
            "compatible": p["compatible"],
            "active": p["id"] in active,
        }
        for p in installed_packs()
    ]
    have = {(p["id"], p["version"]) for p in installed}
    available = [
        {k: e.get(k) for k in ("id", "title", "version", "families", "size_mb")}
        for e in load_catalog()
        if (e["id"], str(e.get("version", ""))) not in have
    ]
    return {"installed": installed, "available": available, "mode": "auto" if selected is None else "manual"}


@router.get("/api/projects/{project_id}/rag/packs")
async def list_packs(project_id: str, user_id: str = Depends(get_current_user_id)):
    """Installed knowledge packs (with whether this project searches each)
    and catalog packs not installed yet."""
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        family = _board_family(getattr(project, "board_id", None))
    settings = RAGService(user_id=user_id, project_id=project_id).get_settings()
    return {"family": family, **_pack_entries(settings.get("packs"), family)}


@router.post("/api/projects/{project_id}/rag/packs/{pack_id}/install")
async def install_catalog_pack(project_id: str, pack_id: str, user_id: str = Depends(get_current_user_id)):
    """Download a catalog pack, verify its SHA-256 and install it.

    Only ids from the catalog are accepted: the server never fetches a URL
    supplied by the client.
    """
    from fastapi.concurrency import run_in_threadpool
    from rag.packs import PackError, install_from_catalog

    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    try:
        manifest = await run_in_threadpool(install_from_catalog, pack_id)
    except PackError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Pack download failed: {exc}") from exc
    return {"installed": manifest.get("id"), "version": manifest.get("version")}


@router.get("/api/projects/{project_id}/rag/documents")
async def list_documents(project_id: str, user_id: str = Depends(get_current_user_id)):
    """List this project's documents, plus the user's library.

    ``documents`` holds only this project's files. ``library_documents`` holds
    files indexed before per-project storage existed; the project searches
    them only when ``include_library`` is on.
    """
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    svc = RAGService(user_id=user_id, project_id=project_id)
    library = svc.library()
    return {
        "documents": _document_entries(svc, SCOPE_PROJECT),
        "library_documents": _document_entries(library, SCOPE_LIBRARY) if library else [],
        "include_library": bool(svc.get_settings().get("include_library")),
    }


@router.post("/api/projects/{project_id}/rag/search")
async def search_documents(project_id: str, payload: RagQueryRequest, user_id: str = Depends(get_current_user_id)):
    with db_session(user_id) as session:
        project = get_project_or_404(session, project_id, user_id)
        family = _board_family(getattr(project, "board_id", None))
    svc = RAGService(user_id=user_id, project_id=project_id)
    res = svc.query(payload.query, chip_family=family, k=payload.k, include_library=payload.include_library)
    if res.get("returncode") != 0 and "no such table: chunks" in str(res.get("stderr", "")):
        return {"context": [], "message": "Knowledge base not initialized"}
    return res


class RagSettingsRequest(BaseModel):
    include_library: bool | None = None
    # Omit to keep; null = automatic (packs for the project's MCU family).
    packs: list[str] | None = Field(default=None)


@router.get("/api/projects/{project_id}/rag/settings")
async def get_rag_settings(project_id: str, user_id: str = Depends(get_current_user_id)):
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    return RAGService(user_id=user_id, project_id=project_id).get_settings()


@router.put("/api/projects/{project_id}/rag/settings")
async def update_rag_settings(
    project_id: str,
    payload: RagSettingsRequest,
    user_id: str = Depends(get_current_user_id),
):
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    svc = RAGService(user_id=user_id, project_id=project_id)
    changes = {}
    if payload.include_library is not None:
        changes["include_library"] = payload.include_library
    if "packs" in payload.model_fields_set:
        changes["packs"] = payload.packs
    try:
        return svc.set_settings(**changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/projects/{project_id}/rag/documents/{filename}")
async def delete_document(
    project_id: str,
    filename: str,
    scope: Literal["project", "library"] = SCOPE_PROJECT,
    user_id: str = Depends(get_current_user_id),
):
    """Delete one document and its chunks from the project or the library."""
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)
    svc = RAGService(user_id=user_id, project_id=project_id)
    target = svc.library() if scope == SCOPE_LIBRARY else svc
    if target is None or not target.remove_document(filename):
        raise HTTPException(status_code=404, detail="File not found")
    return {"message": "Document deleted"}


# ---------------------------------------------------------------------------
# Web-scraping endpoints
# ---------------------------------------------------------------------------


class ScrapeUrlRequest(BaseModel):
    url: str


class WebSearchRequest(BaseModel):
    query: str
    num_results: int = 5


class ScrapeSearchRequest(BaseModel):
    query: str
    num_results: int = 3


@router.post("/api/projects/{project_id}/rag/scrape-url")
async def scrape_url(
    project_id: str,
    payload: ScrapeUrlRequest,
    user_id: str = Depends(get_current_user_id),
):
    """Fetch a URL, extract its text, and ingest it into the RAG index.

    Returns immediately with the ingestion result. The operation is
    *synchronous* (not backgrounded) because the frontend polls for the
    document to appear in the list, and a fast scrape typically finishes
    in under 5 s.
    """
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)

    if not payload.url.strip():
        raise HTTPException(status_code=400, detail="URL must not be empty")

    svc = RAGService(user_id=user_id, project_id=project_id)
    result = svc.ingest_url(payload.url.strip())

    if result.get("error"):
        raise HTTPException(status_code=422, detail=result["error"])

    return result


@router.post("/api/projects/{project_id}/rag/web-search")
async def web_search(
    project_id: str,
    payload: WebSearchRequest,
    user_id: str = Depends(get_current_user_id),
):
    """Run a web search and return result metadata without ingesting anything.

    Useful for previewing results before deciding which pages to ingest.
    """
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)

    svc = RAGService(user_id=user_id, project_id=project_id)
    results = svc.search_web(payload.query, num_results=payload.num_results)
    return {"results": results}


@router.post("/api/projects/{project_id}/rag/scrape-search")
async def scrape_search(
    project_id: str,
    payload: ScrapeSearchRequest,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
):
    """Run a web search, fetch the top N result pages, and ingest them all.

    The first URL is ingested synchronously so the caller gets at least one
    result in the response. The remaining URLs are queued as a background task
    so the HTTP response is not held open for the full fetch-and-index time.
    """
    with db_session(user_id) as session:
        get_project_or_404(session, project_id, user_id)

    svc = RAGService(user_id=user_id, project_id=project_id)
    search_results = svc.search_web(payload.query, num_results=payload.num_results)

    urls = [r["url"] for r in search_results if r.get("url") and not r.get("error")]
    if not urls:
        return {"ingested": [], "search_results": search_results}

    # Ingest the first URL synchronously so the UI can refresh immediately.
    first_result = svc.ingest_url(urls[0])
    ingested = [first_result]

    # Remaining URLs are ingested in the background.
    def _ingest_remaining(remaining_urls: list[str], uid: str, pid: str) -> None:
        _svc = RAGService(user_id=uid, project_id=pid)
        for u in remaining_urls:
            _svc.ingest_url(u)

    if len(urls) > 1:
        background_tasks.add_task(_ingest_remaining, urls[1:], user_id, project_id)

    return {
        "ingested": ingested,
        "search_results": search_results,
        "background_urls": urls[1:],
    }
