"""Python-native RAG engine for HardcoreAI.

Provides hardware-manual context to the LLM agent in the IDE backend. This was
previously a thin wrapper that shelled out to a Go ``rag-cli`` binary; it is now
a fully in-process Python engine built on LlamaIndex + Chroma + fastembed
(ONNX, no torch). Embeddings are local and offline after the model is cached.

Storage scopes
--------------
* **project** (default): ``data/users/<user_id>/projects/<project_id>/`` —
  documents uploaded or scraped inside one project are only ever searched by
  that project.
* **library**: ``data/users/<user_id>/`` (the pre-project layout, kept in
  place) — documents indexed before per-project storage existed. A project
  searches them only when its ``include_library`` setting is on.

The public surface is kept compatible with the previous implementation so
callers (api/routers/rag.py, agent/tools.py) keep working:

  RAGService(user_id=, project_id=, scope=)
  .config.data_dir / .config.db_path   (Paths; routes call .exists()/.iterdir())
  .stage_documents(iterable) -> list[str]
  .ingest() -> dict
  .query(text, k=, max_tokens=, include_library=) -> dict
        (dict has returncode/stderr/stdout/context)
  .remove_document(filename) -> bool
  .get_settings() / .set_settings(...)

``query`` output still contains the marker the agent splits on:

    === LLM-READY PROMPT CONTEXT WINDOW ===

Ingestion is idempotent: every file carries a ``content_hash``; an unchanged
file is skipped, and a changed file replaces its old chunks.

Web-scraping extensions (search_web / ingest_url):
  - search_web(query)  → paid search through the authenticated cloud proxy,
    with key-less DuckDuckGo retained only as a local development fallback.
  - ingest_url(url)    → fetches the page with httpx, strips HTML, saves as a
    ``web__<slug>.txt`` file in data_dir, then indexes that file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from .hybrid import fuse
from .lexical import LexicalIndex
from .metadata import document_families, families_in_text, join_families, matches_family

CONTEXT_MARKER = "=== LLM-READY PROMPT CONTEXT WINDOW ==="

# fastembed model: small, fast, fully local ONNX (no torch). Override via env.
EMBED_MODEL = os.getenv("RAG_EMBED_MODEL", "BAAI/bge-small-en-v1.5")

# Chunking parameters (chars/tokens handled by LlamaIndex's SentenceSplitter).
CHUNK_SIZE = int(os.getenv("RAG_CHUNK_SIZE", "512"))
CHUNK_OVERLAP = int(os.getenv("RAG_CHUNK_OVERLAP", "64"))

# Name of the Chroma collection holding a store's chunks.
COLLECTION_NAME = "hardware_manuals"

# Prefix for filenames produced by ingest_url so the list endpoint can
# distinguish web-scraped documents from user-uploaded PDFs.
WEB_PREFIX = "web__"

# Maximum characters fetched per page before truncation (≈ 40 k tokens).
MAX_PAGE_CHARS = 200_000

SCOPE_PROJECT = "project"
SCOPE_LIBRARY = "library"
SCOPE_PACK = "pack"
SETTINGS_FILE = "rag_settings.json"
# packs: None = automatic (the installed packs for the project's MCU family),
# or a list of pack ids.
DEFAULT_SETTINGS: dict[str, Any] = {"include_library": False, "packs": None}
_UNSET: Any = object()

# Metadata kept for filtering/citation but never fed to the embedder or LLM.
_HIDDEN_METADATA = [
    "content_hash", "doc_category", "source_url", "scope", "mcu_families", "trust_tier",
    "content_type", "table", "pack",
]
# Section titles stay in the embedding text: the benchmark showed they help
# concept questions (recall@1 0.43 without them, higher with).
_EMBED_ONLY_HIDDEN: list[str] = []

# "hybrid" (vector + keyword, fused) or "vector" (the pre-Phase-1 behaviour).
RETRIEVAL_MODE = os.getenv("RAG_RETRIEVAL", "hybrid").strip().lower()
# Candidates each retriever contributes before fusion and filtering.
CANDIDATES = int(os.getenv("RAG_CANDIDATES", "30"))
LEXICAL_FILE = "lexical.sqlite3"
# Optional cross-encoder, e.g. "Xenova/ms-marco-MiniLM-L-6-v2" ("" = off),
# applied to the best RERANK_CANDIDATES chunks.
RERANKER = os.getenv("RAG_RERANKER", "").strip()
RERANK_CANDIDATES = int(os.getenv("RAG_RERANK_CANDIDATES", "20"))
WEB_SOURCES_FILE = "web_sources.json"
# "structured" (tables as records, section titles; needs pdfplumber) or
# "basic" (pypdf page text, the pre-Phase-1 behaviour).
PDF_PARSER = os.getenv("RAG_PDF_PARSER", "structured").strip().lower()

# Vendor domains whose pages and PDFs count as official documentation.
VENDOR_DOMAINS = (
    "st.com", "espressif.com", "ti.com", "nxp.com", "microchip.com", "infineon.com",
    "renesas.com", "nordicsemi.com", "raspberrypi.com", "raspberrypi.org", "arduino.cc",
    "analog.com", "onsemi.com", "silabs.com", "bosch-sensortec.com", "arm.com",
    "gd32mcu.com", "wch-ic.com",
)
# Ranking weight per trust tier: general web pages rank below documents of the
# same relevance from vendors or the user's own uploads.
TRUST_WEIGHTS = {"vendor": 1.0, "user_upload": 1.0, "web": 0.8}


def trust_tier_for_url(url: str) -> str:
    host = urlparse(url or "").hostname or ""
    host = host.lower()
    if any(host == d or host.endswith("." + d) for d in VENDOR_DOMAINS):
        return "vendor"
    return "web"

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _safe_segment(value: object, label: str) -> str:
    text = str(value)
    if not _SAFE_SEGMENT.match(text):
        raise ValueError(f"Invalid {label} for RAG storage: {text!r}")
    return text


class _TextExtractor(HTMLParser):
    """Minimal HTML-to-plaintext extractor using only stdlib html.parser.

    Skips <script>, <style>, <head> content. Collapses whitespace.
    Not a full sanitiser — good enough for extracting readable text from
    documentation and datasheet pages.
    """

    _SKIP_TAGS = {"script", "style", "head", "noscript"}

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # type: ignore[override]
        if tag in self._SKIP_TAGS:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:  # type: ignore[override]
        if tag in self._SKIP_TAGS and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            stripped = data.strip()
            if stripped:
                self._parts.append(stripped)

    def get_text(self) -> str:
        raw = " ".join(self._parts)
        # Collapse runs of whitespace into a single space.
        return re.sub(r"[ \t]{2,}", " ", raw).strip()


def _html_to_text(html: str) -> str:
    """Extract readable text from an HTML string using only stdlib."""
    parser = _TextExtractor()
    parser.feed(html)
    return parser.get_text()


def _slug_url(url: str) -> str:
    """Convert a URL into a safe, deterministic filename stem.

    The result must be a **flat** filename (no slashes) safe on both
    Windows and Linux. All non-word characters, including path separators,
    are replaced with underscores.

    Example::
        https://www.st.com/resource/en/reference_manual/rm0090.pdf
        → st.com_resource_en_reference_manual_rm0090_pdf
    """
    parsed = urlparse(url)
    # netloc without leading www.
    host = re.sub(r"^www\.", "", parsed.netloc)
    # Replace every non-word character (including / and .) with _
    path = re.sub(r"[^\w]", "_", parsed.path).strip("_")
    slug = f"{host}_{path}" if path else host
    # Also sanitise the host portion (dots → underscores to keep it clean)
    slug = re.sub(r"[^\w]", "_", slug)
    # Truncate so the full filename (web__ + slug + .txt) stays under 200 chars.
    return slug[:180]


def _split_csv(raw: str, default: list[str]) -> list[str]:
    values = [item.strip().lower() for item in raw.split(",") if item.strip()]
    return values or default


def file_content_hash(path: Path) -> str:
    """SHA-256 of a file's bytes, used to make ingestion idempotent."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# Title-page phrases, checked in order. Reference manuals and errata sheets
# mention "datasheet" in their body text, so the datasheet rule comes last.
_PDF_CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("errata_sheet", re.compile(r"\berrata sheet\b|\bdevice errata\b", re.I)),
    ("reference_manual", re.compile(r"\breference manual\b", re.I)),
    ("programming_manual", re.compile(r"\bprogramming manual\b", re.I)),
    ("application_note", re.compile(r"\bapplication note\b", re.I)),
    ("user_manual", re.compile(r"\buser manual\b", re.I)),
    ("datasheet", re.compile(r"\bdata ?sheet\b", re.I)),
]


def classify_pdf_text(first_page_text: str) -> str:
    """Best-effort document category from a PDF's title page.

    Returns ``"document"`` when no rule matches, never a guess such as
    ``reference_manual``.
    """
    head = (first_page_text or "")[:1500]
    for category, pattern in _PDF_CATEGORY_RULES:
        if pattern.search(head):
            return category
    return "document"


def _trust_tier_for(node) -> str:
    meta = (getattr(node, "metadata", None) or {}) if node is not None else {}
    tier = str(meta.get("trust_tier") or "")
    if tier:
        return tier
    # Chunks indexed before trust tiers existed.
    if meta.get("source") == "web":
        return trust_tier_for_url(str(meta.get("source_url") or ""))
    return "user_upload"


def _doc_category_for(meta: dict) -> str:
    category = str(meta.get("doc_category") or "").strip()
    if category:
        return category
    # Chunks indexed before categories existed.
    return "web_page" if meta.get("source") == "web" else "document"


@dataclass(slots=True)
class RAGConfig:
    db_path: Path
    data_dir: Path
    upload_dir: Path
    default_k: int
    default_max_tokens: int
    allowed_extensions: list[str]
    max_upload_size_mb: int

    @classmethod
    def from_env(cls) -> "RAGConfig":
        # Relative defaults used to resolve against the process's working
        # directory, which is the install folder in the packaged app.
        from core.paths import DATA_DIR
        return cls(
            db_path=Path(os.getenv("RAG_DB_PATH", str(DATA_DIR / "rag.db"))),
            data_dir=Path(os.getenv("RAG_DATA_DIR", str(DATA_DIR))),
            upload_dir=Path(os.getenv("UPLOAD_DIR", str(DATA_DIR / "uploads"))),
            default_k=int(os.getenv("RAG_K", "3")),
            default_max_tokens=int(os.getenv("RAG_MAX_TOKENS", "3000")),
            allowed_extensions=_split_csv(os.getenv("ALLOWED_EXTENSIONS", ".pdf,.txt"), [".pdf", ".txt"]),
            max_upload_size_mb=int(os.getenv("MAX_UPLOAD_SIZE_MB", "50")),
        )


# The embedding model is process-global and lazily loaded once: constructing it
# downloads/loads the ONNX weights, which is expensive to repeat per request.
_embed_lock = threading.Lock()
_embed_model = None


def _get_embed_model():
    global _embed_model
    if _embed_model is None:
        with _embed_lock:
            if _embed_model is None:
                from llama_index.embeddings.fastembed import FastEmbedEmbedding

                _embed_model = FastEmbedEmbedding(model_name=EMBED_MODEL)
    return _embed_model


_rerankers: dict[str, Any] = {}


def _get_reranker(name: str):
    with _embed_lock:
        if name not in _rerankers:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            _rerankers[name] = TextCrossEncoder(model_name=name)
        return _rerankers[name]


def _rerank(name: str, query: str, nodes: list) -> list:
    """Re-score *nodes* with cross-encoder *name*, best first."""
    if not nodes:
        return nodes
    from llama_index.core.schema import NodeWithScore

    texts = [n.node.get_content() for n in nodes]
    scores = list(_get_reranker(name).rerank(query, texts))
    ranked = sorted(zip(nodes, scores), key=lambda item: item[1], reverse=True)
    return [NodeWithScore(node=n.node, score=float(score)) for n, score in ranked]


# One lock per store directory: uploads and web ingests for the same project
# run in background tasks and must not interleave dedup checks and writes.
_store_locks: dict[str, threading.Lock] = {}
_store_locks_guard = threading.Lock()


def _store_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _store_locks_guard:
        return _store_locks.setdefault(key, threading.Lock())


class RAGService:
    def __init__(
        self,
        config: RAGConfig | None = None,
        user_id: str | None = None,
        project_id: str | None = None,
        embed_model: Any | None = None,
        scope: str = SCOPE_PROJECT,
        users_root: Path | None = None,
        base_dir: Path | None = None,
        title: str = "",
    ) -> None:
        self.config = config or RAGConfig.from_env()
        # Tests and offline deployments can inject any LlamaIndex-compatible
        # embedding model. Production keeps the lazy FastEmbed default.
        self._injected_embed_model = embed_model
        self.user_id = str(user_id) if user_id else None
        self.project_id = str(project_id) if project_id else None
        if users_root is None:
            from core.paths import DATA_DIR
            users_root = DATA_DIR / "users"
        self._users_root = Path(users_root)
        self._settings_path: Path | None = None
        self.title = title

        if scope == SCOPE_PACK:
            # A knowledge pack: shared, read-only store outside any user.
            if base_dir is None:
                raise ValueError("A pack store needs base_dir.")
            self.scope = scope
            self._apply_base(Path(base_dir))
            return
        if self.user_id and scope == SCOPE_PROJECT and not self.project_id:
            scope = SCOPE_LIBRARY
        self.scope = scope

        if self.user_id:
            user_base = self._users_root / _safe_segment(self.user_id, "user id")
            if scope == SCOPE_PROJECT:
                base = user_base / "projects" / _safe_segment(self.project_id, "project id")
                self._settings_path = base / SETTINGS_FILE
            else:
                # The pre-project layout, kept in place as the user's library.
                base = user_base
            self._apply_base(base)
        else:
            self._chroma_dir = self.config.db_path.parent

    def _apply_base(self, base: Path) -> None:
        # Chroma persists into a directory; db_path points at the sqlite file
        # Chroma actually creates there, so route checks (.exists()) keep working.
        self._chroma_dir = base / "chroma"
        self.config.db_path = self._chroma_dir / "chroma.sqlite3"
        self.config.data_dir = base / "documents"
        self.config.upload_dir = base / "uploads"

    def pack_stores(self, chip_family: str = "", selected: Any = _UNSET) -> list["RAGService"]:
        """Stores of the knowledge packs this project searches."""
        from .packs import packs_for, packs_root

        if selected is _UNSET:
            selected = self.get_settings().get("packs")
        root = packs_root()
        model = getattr(self._injected_embed_model, "model_name", None)
        stores = []
        for pack in packs_for(selected, chip_family, root, model):
            store = RAGService(
                scope=SCOPE_PACK,
                base_dir=root / pack["id"],
                embed_model=self._injected_embed_model,
                title=str(pack.get("title") or pack["id"]),
            )
            if store.config.db_path.exists():
                stores.append(store)
        return stores

    def close(self) -> None:
        """Release Chroma's file handles (needed before moving a store on Windows)."""
        from .packs import _forget_clients

        _forget_clients(self._chroma_dir)

    def library(self) -> "RAGService | None":
        """The user's library store, or None outside a user context."""
        if not self.user_id:
            return None
        return RAGService(
            user_id=self.user_id,
            embed_model=self._injected_embed_model,
            scope=SCOPE_LIBRARY,
            users_root=self._users_root,
        )

    # -- settings -----------------------------------------------------------

    def get_settings(self) -> dict[str, Any]:
        settings = dict(DEFAULT_SETTINGS)
        if self._settings_path and self._settings_path.is_file():
            try:
                stored = json.loads(self._settings_path.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    settings["include_library"] = bool(stored.get("include_library", False))
                    packs = stored.get("packs")
                    if isinstance(packs, list):
                        settings["packs"] = [str(p) for p in packs]
            except (OSError, ValueError):
                pass
        return settings

    def set_settings(self, *, include_library: Any = _UNSET, packs: Any = _UNSET) -> dict[str, Any]:
        """Update project settings; arguments left out keep their value.

        ``packs=None`` returns to automatic pack selection.
        """
        if not self._settings_path:
            raise ValueError("RAG settings exist only for project-scoped stores.")
        settings = self.get_settings()
        if include_library is not _UNSET:
            settings["include_library"] = bool(include_library)
        if packs is not _UNSET:
            settings["packs"] = None if packs is None else [_safe_segment(p, "pack id") for p in packs]
        self._settings_path.parent.mkdir(parents=True, exist_ok=True)
        self._settings_path.write_text(json.dumps(settings), encoding="utf-8")
        return settings

    # -- public API -------------------------------------------------------

    def health_check(self) -> dict[str, object]:
        return {
            "ok": True,
            "scope": self.scope,
            "db_exists": self.config.db_path.exists(),
            "data_dir_exists": self.config.data_dir.exists(),
            "rag_db_path": str(self.config.db_path),
            "rag_data_dir": str(self.config.data_dir),
            "upload_dir": str(self.config.upload_dir),
            "embed_model": getattr(self._injected_embed_model, "model_name", EMBED_MODEL),
        }

    def search(
        self,
        query: str,
        chip_family: str = "",
        k: int | None = None,
        include_library: bool | None = None,
    ) -> list:
        """Best chunks over every store this project searches, best first.

        Stores: this project, the user's library when enabled, and the
        knowledge packs for the project. Raises LookupError when none exists.
        """
        top_k = k or self.config.default_k
        settings = self.get_settings()
        if include_library is None:
            include_library = bool(settings.get("include_library"))
        stores: list[RAGService] = []
        if self.config.db_path.exists():
            stores.append(self)
        if include_library and self.scope == SCOPE_PROJECT:
            library = self.library()
            if library is not None and library.config.db_path.exists():
                stores.append(library)
        if self.scope == SCOPE_PROJECT:
            stores.extend(self.pack_stores(chip_family, settings.get("packs")))
        if not stores:
            raise LookupError("no such table: chunks")

        nodes = []
        for store in stores:
            for node in store.retrieve_nodes(query, top_k, chip_family):
                node.node.metadata = {**(node.node.metadata or {}), "scope": store.scope}
                if store.scope == SCOPE_PACK:
                    node.node.metadata["pack"] = store.title
                nodes.append(node)
        # Same embedding model and distance in every store, so scores compare.
        nodes.sort(key=lambda n: n.score if n.score is not None else 0.0, reverse=True)
        return nodes[:top_k]

    def query(
        self,
        query: str,
        chip_family: str = "",
        k: int | None = None,
        max_tokens: int | None = None,
        include_library: bool | None = None,
    ) -> dict[str, object]:
        top_k = k or self.config.default_k
        budget = max_tokens or self.config.default_max_tokens
        try:
            nodes = self.search(query, chip_family, top_k, include_library)
        except LookupError:
            # Mirror the old "no such table: chunks" signal the agent checks for.
            return self._result(stdout="", stderr="no such table: chunks", returncode=1)
        except Exception as exc:  # surface as a non-zero "process" result
            return self._result(stdout="", stderr=str(exc), returncode=1)
        stdout = self._render_stdout(query, chip_family, top_k, budget, nodes)
        return self._result(stdout=stdout, stderr="", returncode=0)

    def ingest(
        self,
        data_dir: str | Path | None = None,
        db_path: str | Path | None = None,
    ) -> dict[str, object]:
        target_dir = Path(data_dir) if data_dir else self.config.data_dir
        if db_path:
            self.config.db_path = Path(db_path)
            self._chroma_dir = self.config.db_path.parent

        files = sorted(
            p for p in target_dir.glob("*")
            if p.is_file() and p.suffix.lower() in self.config.allowed_extensions
        ) if target_dir.exists() else []

        if not files:
            return self._result(
                stdout=f"No documents found in directory: {target_dir}",
                stderr="",
                returncode=0,
            )

        try:
            stats = self._index_files(files)
        except Exception as exc:
            return self._result(stdout="", stderr=str(exc), returncode=1)

        return self._result(
            stdout=(
                "INGESTION COMPLETE\n"
                f"Indexed {stats['indexed']} new or changed file(s), skipped "
                f"{stats['skipped']} unchanged; {stats['chunks']} chunks in store."
            ),
            stderr="",
            returncode=0,
        )

    def stage_documents(self, files: Iterable[Path]) -> list[str]:
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        copied: list[str] = []
        for file_path in files:
            file_path = Path(file_path)
            if not file_path.is_file():
                continue
            suffix = file_path.suffix.lower()
            if suffix not in self.config.allowed_extensions:
                raise ValueError(f"Unsupported file type: {file_path.name}")
            destination = self.config.data_dir / file_path.name
            shutil.copy2(file_path, destination)
            copied.append(str(destination))
        return copied

    def remove_document(self, filename: str) -> bool:
        """Delete one document's file and its chunks. Returns False if absent."""
        if not filename or filename != Path(filename).name or filename in {".", ".."}:
            return False
        file_path = self.config.data_dir / filename
        if not file_path.is_file():
            return False
        with _store_lock(self._chroma_dir):
            if self.config.db_path.exists():
                try:
                    _, collection = self._chroma_collection(create=False)
                    collection.delete(where={"filename": filename})
                except Exception:
                    # No collection yet: nothing indexed to remove.
                    pass
            self._lexical().delete_filename(filename)
            file_path.unlink()
            sources = self.web_sources()
            if sources.pop(filename, None) is not None:
                self._web_sources_path().write_text(json.dumps(sources, indent=1), encoding="utf-8")
        return True

    # -- web-search / url-scrape -----------------------------------------

    def search_web(self, query: str, num_results: int = 5) -> list[dict]:
        """Run an in-process web search and return result metadata.

        Delegates to ``rag.web_search.search_web`` (authenticated cloud proxy,
        or the key-less DuckDuckGo local-development fallback).

        Returns a list of dicts::

            [{"title": str, "url": str, "snippet": str}, ...]

        Never raises — returns a single-element list with an ``error`` key on
        failure so the agent tool can surface a readable message.
        """
        from .web_search import search_web as _search_web

        return _search_web(query, num_results=num_results)

    def ingest_url(self, url: str) -> dict:
        """Fetch *url* and add it to the RAG index.

        HTML and plain text are saved as ``web__<slug>.txt`` (with a
        ``# source:`` header line). PDFs, such as vendor datasheets, are saved
        as ``web__<slug>.pdf`` and their URL is recorded in ``web_sources.json``.
        A URL that was already fetched is a no-op (dedup).

        Returns::

            {
                "filename": str,
                "url": str,
                "size": int,        # bytes written (0 if skipped)
                "skipped": bool,    # True when the URL was already indexed
                "error": str | None,
            }
        """
        import httpx

        slug = _slug_url(url)
        text_name, pdf_name = f"{WEB_PREFIX}{slug}.txt", f"{WEB_PREFIX}{slug}.pdf"
        for existing in (text_name, pdf_name):
            if (self.config.data_dir / existing).exists():
                return {"filename": existing, "url": url, "size": 0, "skipped": True, "error": None}

        max_bytes = self.config.max_upload_size_mb * 1024 * 1024
        filename = text_name
        try:
            with httpx.Client(
                timeout=30.0,
                follow_redirects=True,
                headers={"User-Agent": "HardcoreAI-RAG/1.0 (+https://github.com/vardhin/HardcoreAI)"},
            ) as client:
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    content_type = resp.headers.get("content-type", "").lower()
                    is_pdf = "application/pdf" in content_type
                    if not is_pdf and not ("text/html" in content_type or "text/plain" in content_type):
                        return {
                            "filename": filename,
                            "url": url,
                            "size": 0,
                            "skipped": False,
                            "error": f"Unsupported content-type: {content_type!r}",
                        }
                    chunks: list[bytes] = []
                    received = 0
                    for chunk in resp.iter_bytes():
                        received += len(chunk)
                        if received > max_bytes:
                            return {
                                "filename": filename,
                                "url": url,
                                "size": 0,
                                "skipped": False,
                                "error": f"Larger than {self.config.max_upload_size_mb} MB",
                            }
                        chunks.append(chunk)
                    body_bytes = b"".join(chunks)
                    encoding = resp.encoding or "utf-8"
        except Exception as exc:
            return {"filename": filename, "url": url, "size": 0, "skipped": False, "error": str(exc)}

        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        if is_pdf:
            if not body_bytes.startswith(b"%PDF"):
                return {"filename": pdf_name, "url": url, "size": 0, "skipped": False, "error": "Response is not a PDF"}
            filename = pdf_name
            dest = self.config.data_dir / filename
            dest.write_bytes(body_bytes)
            self._record_web_source(filename, url)
        else:
            text = body_bytes.decode(encoding, errors="replace")
            raw_text = _html_to_text(text) if "html" in content_type else text
            if not raw_text.strip():
                return {"filename": filename, "url": url, "size": 0, "skipped": False, "error": "Empty page text"}
            # Truncate very large pages to stay within token budget.
            raw_text = raw_text[:MAX_PAGE_CHARS]
            dest = self.config.data_dir / filename
            # A source-URL header line lets _load_documents and the list
            # endpoint recover the URL.
            dest.write_text(f"# source: {url}\n\n{raw_text}", encoding="utf-8")
        size = dest.stat().st_size

        try:
            # Only index the new file, not the entire corpus.
            self._index_files([dest])
        except Exception as exc:
            # The file is already on disk; report the indexing error but don't
            # delete the file — ingest() can pick it up on the next full run.
            return {"filename": filename, "url": url, "size": size, "skipped": False, "error": f"Index error: {exc}"}

        return {"filename": filename, "url": url, "size": size, "skipped": False, "error": None}

    # -- web source records ---------------------------------------------------

    def _web_sources_path(self) -> Path:
        return self.config.data_dir.parent / WEB_SOURCES_FILE

    def web_sources(self) -> dict[str, str]:
        """``filename -> url`` for web PDFs (text pages carry their URL inline)."""
        try:
            data = json.loads(self._web_sources_path().read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _record_web_source(self, filename: str, url: str) -> None:
        sources = self.web_sources()
        sources[filename] = url
        self._web_sources_path().parent.mkdir(parents=True, exist_ok=True)
        self._web_sources_path().write_text(json.dumps(sources, indent=1), encoding="utf-8")

    # -- internals --------------------------------------------------------

    def _chroma_collection(self, *, create: bool):
        import chromadb

        self._chroma_dir.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(self._chroma_dir))
        if create:
            return client, client.get_or_create_collection(COLLECTION_NAME)
        return client, client.get_collection(COLLECTION_NAME)

    def _load_documents(self, path: Path, content_hash: str) -> list:
        """Load one PDF or .txt file as LlamaIndex documents with metadata."""
        from llama_index.core import Document
        from llama_index.readers.file import PDFReader

        suffix = path.suffix.lower()
        if suffix == ".pdf":
            if PDF_PARSER == "structured":
                docs = self._structured_pdf_documents(path)
            else:
                docs = PDFReader().load_data(file=path)
            category = classify_pdf_text(docs[0].text if docs else "")
            families = document_families([d.text for d in docs])
            source_url = self.web_sources().get(path.name, "")
            extra = {
                "filename": path.name,
                "source": "web" if source_url else "pdf",
                "source_url": source_url,
                "doc_category": category,
                "mcu_families": join_families(families),
                "trust_tier": trust_tier_for_url(source_url) if source_url else "user_upload",
            }
        elif suffix == ".txt":
            # Read the raw text; strip the source-URL header line if present.
            raw = path.read_text(encoding="utf-8", errors="replace")
            source_url = self.web_sources().get(path.name, "")
            lines = raw.splitlines()
            if lines and lines[0].startswith("# source: "):
                source_url = lines[0][len("# source: "):].strip()
                raw = "\n".join(lines[1:]).strip()
            is_web = path.name.startswith(WEB_PREFIX) or bool(source_url)
            docs = [Document(text=raw)]
            extra = {
                "filename": path.name,
                "source": "web" if is_web else "text",
                "source_url": source_url,
                "doc_category": "web_page" if is_web else "document",
                "mcu_families": join_families(families_in_text(raw[:3000])),
                "trust_tier": trust_tier_for_url(source_url) if is_web else "user_upload",
            }
        else:
            return []

        for doc in docs:
            doc.metadata = {
                **(doc.metadata or {}),
                **extra,
                "content_hash": content_hash,
                "scope": self.scope,
            }
            doc.excluded_embed_metadata_keys = list(
                set(doc.excluded_embed_metadata_keys or []) | set(_HIDDEN_METADATA) | set(_EMBED_ONLY_HIDDEN)
            )
            doc.excluded_llm_metadata_keys = list(
                set(doc.excluded_llm_metadata_keys or []) | {"section"}
            )
            doc.excluded_llm_metadata_keys = list(
                set(doc.excluded_llm_metadata_keys or []) | set(_HIDDEN_METADATA)
            )
        return docs

    @staticmethod
    def _structured_pdf_documents(path: Path) -> list:
        """One document per page of prose, plus one per group of table rows.

        Table rows are kept out of the prose so the splitter never cuts a row
        in half or separates rows from their caption and column names.
        """
        from llama_index.core import Document

        from .pdf_structure import read_pdf, table_chunks

        docs = []
        for page in read_pdf(path):
            base = {"page_label": page.label}
            if page.section:
                base["section"] = page.section
            if page.text.strip():
                docs.append(Document(text=page.text, metadata={**base, "content_type": "text"}))
            for table in page.tables:
                for chunk in table_chunks(table, page.label):
                    meta = {**base, "content_type": "table"}
                    if table.caption:
                        meta["table"] = table.caption
                    docs.append(Document(text=chunk, metadata=meta))
        return docs

    def _index_files(self, files: list[Path]) -> dict[str, int]:
        """Index files idempotently.

        A file whose ``content_hash`` is already stored is skipped. Otherwise
        any older chunks with the same filename (an edited re-upload, or a
        legacy chunk without a hash) are removed before indexing it again.
        """
        from llama_index.core import StorageContext, VectorStoreIndex
        from llama_index.core.node_parser import SentenceSplitter
        from llama_index.vector_stores.chroma import ChromaVectorStore

        with _store_lock(self._chroma_dir):
            _, collection = self._chroma_collection(create=True)
            documents = []
            skipped = 0
            for path in files:
                content_hash = file_content_hash(path)
                existing = collection.get(
                    where={"content_hash": content_hash}, limit=1, include=[]
                )
                if existing.get("ids"):
                    skipped += 1
                    continue
                collection.delete(where={"filename": path.name})
                documents.extend(self._load_documents(path, content_hash))

            indexed = len(files) - skipped
            lexical = self._lexical()
            # Keep the keyword index in step with Chroma before adding to both.
            self._sync_lexical(collection, lexical)
            for path in files:
                if any(d.metadata.get("filename") == path.name for d in documents):
                    lexical.delete_filename(path.name)
            if documents:
                from llama_index.core.schema import MetadataMode

                splitter = SentenceSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
                nodes = splitter.get_nodes_from_documents(documents)
                vector_store = ChromaVectorStore(chroma_collection=collection)
                storage_context = StorageContext.from_defaults(vector_store=vector_store)
                VectorStoreIndex(
                    nodes,
                    storage_context=storage_context,
                    embed_model=self._embedding_model(),
                    show_progress=False,
                )
                lexical.add(
                    (n.node_id, n.metadata.get("filename", ""), n.get_content(metadata_mode=MetadataMode.NONE))
                    for n in nodes
                )
            return {"indexed": indexed, "skipped": skipped, "chunks": collection.count()}

    # Kept for callers/tests that used the old name.
    def _build_index(self, files: list[Path]) -> int:
        return self._index_files(files)["chunks"]

    def _lexical(self) -> LexicalIndex:
        return LexicalIndex(self._chroma_dir.parent / LEXICAL_FILE)

    def chunk_counts(self) -> dict[str, int]:
        """Indexed chunks per document file name (0 / missing = not searchable)."""
        try:
            return self._lexical().counts_by_filename()
        except Exception:
            return {}

    @staticmethod
    def _sync_lexical(collection, lexical: LexicalIndex) -> None:
        """Rebuild the keyword index from Chroma when the two disagree."""
        if lexical.count() == collection.count():
            return
        data = collection.get(include=["documents", "metadatas"])
        lexical.rebuild(
            (node_id, (meta or {}).get("filename", ""), text or "")
            for node_id, text, meta in zip(data["ids"], data["documents"], data["metadatas"])
        )

    def retrieve_nodes(
        self,
        query: str,
        top_k: int,
        chip_family: str = "",
        mode: str | None = None,
        reranker: str | None = None,
    ):
        """Ranked chunks for *query*, optionally re-scored by a cross-encoder.

        ``reranker`` (default ``RAG_RERANKER``; "" for none) names a fastembed
        cross-encoder that re-scores the best ``RAG_RERANK_CANDIDATES``
        chunks against the question.
        """
        reranker = RERANKER if reranker is None else reranker
        if not reranker:
            return self._retrieve_ranked(query, top_k, chip_family, mode)
        candidates = self._retrieve_ranked(query, max(top_k, RERANK_CANDIDATES), chip_family, mode)
        return _rerank(reranker, query, candidates)[:top_k]

    def _retrieve_ranked(self, query: str, top_k: int, chip_family: str = "", mode: str | None = None):
        """Ranked chunks for *query*.

        ``hybrid`` (default): vector and keyword candidates fused with RRF plus
        an exact-identifier boost. ``vector``: the dense retriever alone.
        Chunks tagged with another MCU family than *chip_family* are dropped.
        """
        mode = (mode or RETRIEVAL_MODE).lower()
        pool = max(top_k, CANDIDATES)
        dense = self._retrieve(query, pool if mode == "hybrid" or chip_family else top_k, chip_family)
        if mode != "hybrid":
            kept = [n for n in dense if matches_family(n.node.metadata.get("mcu_families"), chip_family)]
            return kept[:top_k]

        from llama_index.core.schema import NodeWithScore

        with _store_lock(self._chroma_dir):
            _, collection = self._chroma_collection(create=False)
            lexical = self._lexical()
            self._sync_lexical(collection, lexical)
        keyword_ids = [node_id for node_id, _ in lexical.search(query, pool)]

        nodes = {n.node.node_id: n.node for n in dense}
        missing = [i for i in keyword_ids if i not in nodes]
        if missing:
            for node in self._nodes_by_id(collection, missing):
                nodes[node.node_id] = node

        texts = {node_id: node.get_content() for node_id, node in nodes.items()}
        fused = fuse([[n.node.node_id for n in dense], keyword_ids], texts, query)
        fused = sorted(
            ((node_id, score * TRUST_WEIGHTS.get(_trust_tier_for(nodes.get(node_id)), 1.0))
             for node_id, score in fused),
            key=lambda item: item[1],
            reverse=True,
        )
        results = []
        for node_id, score in fused:
            node = nodes.get(node_id)
            if node is None or not matches_family(node.metadata.get("mcu_families"), chip_family):
                continue
            results.append(NodeWithScore(node=node, score=score))
            if len(results) >= top_k:
                break
        return results

    @staticmethod
    def _nodes_by_id(collection, ids: list[str]) -> list:
        from llama_index.core.schema import TextNode
        from llama_index.core.vector_stores.utils import metadata_dict_to_node

        data = collection.get(ids=ids, include=["documents", "metadatas"])
        nodes = []
        for node_id, text, meta in zip(data["ids"], data["documents"], data["metadatas"]):
            meta = meta or {}
            try:
                node = metadata_dict_to_node(meta)
                node.set_content(text or "")
            except Exception:
                clean = {k: v for k, v in meta.items() if not k.startswith("_")}
                node = TextNode(id_=node_id, text=text or "", metadata=clean)
            nodes.append(node)
        return nodes

    def _retrieve(self, query: str, top_k: int, chip_family: str):
        from llama_index.core import VectorStoreIndex
        from llama_index.vector_stores.chroma import ChromaVectorStore

        _, collection = self._chroma_collection(create=False)
        vector_store = ChromaVectorStore(chroma_collection=collection)
        index = VectorStoreIndex.from_vector_store(
            vector_store, embed_model=self._embedding_model()
        )
        retriever = index.as_retriever(similarity_top_k=top_k)
        return retriever.retrieve(query)

    def _embedding_model(self):
        return self._injected_embed_model or _get_embed_model()

    # -- output formatting ------------------------------------------------

    def _render_stdout(self, query, chip_family, top_k, budget, nodes) -> str:
        lines: list[str] = []
        lines.append(f"Running {RETRIEVAL_MODE} retrieval for: {query!r}")
        lines.append(f"Options: ChipFamily={chip_family}, K={top_k}, MaxTokens={budget}")
        lines.append("")
        lines.append("=== RANKED SEARCH RESULTS ===")
        for i, node in enumerate(nodes, start=1):
            meta = node.node.metadata or {}
            filename = meta.get("filename", meta.get("file_name", "unknown"))
            page = meta.get("page_label", meta.get("page_number", "N/A"))
            score = node.score if node.score is not None else 0.0
            snippet = node.node.get_content().strip().replace("\n", " ")[:120]
            lines.append(f"Rank {i} (Score: {score:.4f})")
            lines.append(f"  - File: {filename} (Page {page})")
            lines.append(f'  - Snippet: "{snippet}..."')
        lines.append("")

        context, used, dropped = self._build_context(nodes, budget)
        lines.append(CONTEXT_MARKER)
        lines.append(f"Used Chunks: {used} | Trimmed Chunks: {dropped}")
        lines.append("-" * 70)
        lines.append(context)
        lines.append("-" * 70)
        return "\n".join(lines)

    def _build_context(self, nodes, budget: int) -> tuple[str, int, int]:
        """Assemble formatted chunks under a token budget (approx 4 chars/token)."""
        char_budget = max(budget, 1) * 4
        blocks: list[str] = []
        used = 0
        running = 0
        for node in nodes:
            block = self._format_node(node)
            if running + len(block) > char_budget and used > 0:
                break
            blocks.append(block)
            running += len(block)
            used += 1
        dropped = len(nodes) - used
        return "\n".join(blocks).strip(), used, dropped

    @staticmethod
    def _format_node(node) -> str:
        meta = node.node.metadata or {}
        filename = meta.get("filename", meta.get("file_name", "unknown"))
        page = meta.get("page_label", meta.get("page_number", "N/A"))
        text = node.node.get_content().strip()
        header = f"[Source: {filename} | doc_type: {_doc_category_for(meta)}"
        if meta.get("scope") == SCOPE_LIBRARY:
            header += " | scope: user library"
        elif meta.get("scope") == SCOPE_PACK:
            header += f" | scope: knowledge pack {meta.get('pack') or ''}".rstrip()
        tier = _trust_tier_for(node.node)
        if tier == "web":
            header += " | trust: unofficial web page"
        elif tier == "vendor":
            header += " | trust: vendor documentation"
        if meta.get("source_url"):
            header += f" | url: {meta['source_url']}"
        where = f"Page: {page}"
        if meta.get("section"):
            where += f" | Section: {meta['section']}"
        return f"{header}]\n{where}\n\n{text}\n\n---\n"

    @staticmethod
    def _result(stdout: str, stderr: str, returncode: int) -> dict[str, object]:
        return {
            "context": RAGService._extract_context(stdout),
            "stdout": stdout,
            "stderr": stderr,
            "returncode": returncode,
        }

    @staticmethod
    def _extract_context(stdout: str | None) -> str:
        if not stdout:
            return ""
        if CONTEXT_MARKER not in stdout:
            return stdout.strip()
        _, context_block = stdout.split(CONTEXT_MARKER, 1)
        lines = [line.rstrip() for line in context_block.splitlines()]
        trimmed = [line for line in lines if line.strip("- ").strip()]
        return "\n".join(trimmed).strip()
