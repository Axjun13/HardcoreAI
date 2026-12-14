"""The document list reports each file's real indexing state, not 'Processing...' forever."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from api.routers import rag as rag_router
from rag.lexical import LexicalIndex


class FakeService:
    def __init__(self, data_dir: Path, counts: dict[str, int]):
        self.config = SimpleNamespace(data_dir=data_dir)
        self.user_id, self.project_id = "u1", "7"
        self._counts = counts

    def web_sources(self):
        return {}

    def chunk_counts(self):
        return self._counts


def _entries(tmp_path, counts):
    return {d["name"]: d for d in rag_router._document_entries(FakeService(tmp_path, counts), "project")}


def test_each_state(tmp_path):
    for name in ("ready.pdf", "busy.pdf", "broken.pdf", "scanned.pdf"):
        (tmp_path / name).write_bytes(b"%PDF")
    rag_router._set_ingest_state("u1", "7", ["busy.pdf"], rag_router.INDEXING)
    rag_router._set_ingest_state("u1", "7", ["broken.pdf"], "failed: pypdf could not read the file")
    try:
        docs = _entries(tmp_path, {"ready.pdf": 42})
    finally:
        rag_router._set_ingest_state("u1", "7", ["busy.pdf", "broken.pdf"], None)
    assert docs["ready.pdf"]["status"] == "ready" and docs["ready.pdf"]["chunks"] == 42
    assert docs["busy.pdf"]["status"] == "indexing"
    assert docs["broken.pdf"]["status"] == "failed"
    assert "pypdf" in docs["broken.pdf"]["error"]
    assert docs["scanned.pdf"]["status"] == "no_text"


def test_background_ingest_clears_or_records_state(tmp_path, monkeypatch):
    upload = tmp_path / "upload"; upload.mkdir()
    (upload / "a.pdf").write_bytes(b"%PDF")

    class Svc:
        def __init__(self, **kw): pass
        def stage_documents(self, files): return [str(f) for f in files]
        def ingest(self): return {"returncode": 1, "stderr": "Traceback...\nValueError: bad xref"}

    monkeypatch.setattr(rag_router, "RAGService", Svc)
    rag_router._set_ingest_state("u1", "9", ["a.pdf"], rag_router.INDEXING)
    rag_router._ingest_in_background("u1", "9", str(upload))
    assert rag_router._ingest_state("u1", "9", "a.pdf") == "failed: ValueError: bad xref"
    assert not upload.exists()

    upload.mkdir(); (upload / "a.pdf").write_bytes(b"%PDF")
    Svc.ingest = lambda self: {"returncode": 0}
    rag_router._ingest_in_background("u1", "9", str(upload))
    assert rag_router._ingest_state("u1", "9", "a.pdf") is None


def test_lexical_counts_per_file(tmp_path):
    index = LexicalIndex(tmp_path / "lex.sqlite3")
    assert index.counts_by_filename() == {}
    index.add([("n1", "a.pdf", "gpio"), ("n2", "a.pdf", "uart"), ("n3", "b.pdf", "spi")])
    assert index.counts_by_filename() == {"a.pdf": 2, "b.pdf": 1}
