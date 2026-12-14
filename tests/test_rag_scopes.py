"""RAG storage scopes, idempotent ingest, per-document delete and labels.

Offline: a mock embedding model and small .txt documents keep these fast.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("chromadb")
pytest.importorskip("llama_index.core")

from llama_index.core.embeddings import MockEmbedding  # noqa: E402

from rag import RAGService  # noqa: E402
from rag.service import classify_pdf_text  # noqa: E402

USER = "11111111-2222-3333-4444-555555555555"


def _svc(root: Path, project: str | None = "1", scope: str = "project") -> RAGService:
    return RAGService(
        user_id=USER,
        project_id=project,
        scope=scope,
        embed_model=MockEmbedding(embed_dim=16),
        users_root=root,
    )


def _add(svc: RAGService, name: str, text: str) -> None:
    svc.config.data_dir.mkdir(parents=True, exist_ok=True)
    (svc.config.data_dir / name).write_text(text, encoding="utf-8")
    assert svc.ingest()["returncode"] == 0


def _filenames(svc: RAGService) -> list[str]:
    _, collection = svc._chroma_collection(create=False)
    metas = collection.get(include=["metadatas"])["metadatas"]
    return sorted(m["filename"] for m in metas)


def test_projects_have_separate_stores(tmp_path):
    a, b = _svc(tmp_path, "1"), _svc(tmp_path, "2")
    assert a.config.db_path != b.config.db_path
    assert "projects" in a.config.db_path.parts

    _add(a, "a.txt", "USART1 TX is on PA9 for project A.")
    assert a.query("USART1", k=3)["returncode"] == 0
    # Project B has no documents of its own and must not see project A's.
    result = b.query("USART1", k=3)
    assert result["returncode"] != 0
    assert "no such table: chunks" in result["stderr"]


def test_reingest_skips_unchanged_files(tmp_path):
    svc = _svc(tmp_path)
    _add(svc, "one.txt", "First document about the HSE oscillator.")
    first = len(_filenames(svc))
    _add(svc, "two.txt", "Second document about the LSI oscillator.")
    names = _filenames(svc)
    assert names.count("one.txt") == first, "re-ingest duplicated an unchanged file"
    assert "two.txt" in names


def test_changed_file_replaces_its_chunks(tmp_path):
    svc = _svc(tmp_path)
    _add(svc, "doc.txt", "old text " * 50)
    _add(svc, "doc.txt", "new text about TIM1_CR1")
    _, collection = svc._chroma_collection(create=False)
    docs = collection.get(where={"filename": "doc.txt"}, include=["documents"])["documents"]
    assert docs and all("old text" not in d for d in docs)


def test_remove_document_deletes_only_that_document(tmp_path):
    svc = _svc(tmp_path)
    _add(svc, "keep.txt", "Keep this one.")
    _add(svc, "drop.txt", "Drop this one.")
    assert svc.remove_document("drop.txt") is True
    assert not (svc.config.data_dir / "drop.txt").exists()
    assert set(_filenames(svc)) == {"keep.txt"}
    assert svc.remove_document("drop.txt") is False
    assert svc.remove_document("../keep.txt") is False


def test_library_is_opt_in(tmp_path):
    library = _svc(tmp_path, project=None)
    assert library.scope == "library"
    _add(library, "legacy.txt", "Legacy upload about ADC calibration.")

    project = _svc(tmp_path, "7")
    assert project.get_settings() == {"include_library": False, "packs": None}
    assert project.query("ADC", k=3)["returncode"] != 0

    project.set_settings(include_library=True)
    assert json.loads((tmp_path / USER / "projects" / "7" / "rag_settings.json").read_text())["include_library"]
    result = project.query("ADC", k=3)
    assert result["returncode"] == 0
    assert "legacy.txt" in result["context"]
    assert "scope: user library" in result["context"]
    # An explicit argument overrides the saved setting.
    assert project.query("ADC", k=3, include_library=False)["returncode"] != 0


def test_labels_are_not_hardcoded(tmp_path):
    svc = _svc(tmp_path)
    _add(svc, "web__example_com_page.txt", "# source: https://example.com/page\n\nA tutorial page.")
    _add(svc, "notes.txt", "Plain project notes.")
    context = svc.query("page notes", k=5)["context"]
    assert "doc_type: reference_manual" not in context
    assert "doc_type: web_page" in context
    assert "doc_type: document" in context


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DS5319 Rev 20 STM32F103x8 Datasheet - production data", "datasheet"),
        ("RM0090 Reference manual STM32F405/415 ... see the datasheet", "reference_manual"),
        ("ES096 Errata sheet STM32F103x8 device limitations, datasheet", "errata_sheet"),
        ("AN4013 Application note Timer overview", "application_note"),
        ("Some vendor brochure", "document"),
    ],
)
def test_classify_pdf_text(text, expected):
    assert classify_pdf_text(text) == expected


def test_unsafe_path_segments_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        _svc(tmp_path, project="../other")
