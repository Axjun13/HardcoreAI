"""Knowledge packs: build, export, install, and use from a project."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

pytest.importorskip("chromadb")
pytest.importorskip("llama_index.core")

from llama_index.core.embeddings import MockEmbedding  # noqa: E402

from rag import RAGService  # noqa: E402
from rag import packs  # noqa: E402

USER = "11111111-2222-3333-4444-555555555555"


@pytest.fixture()
def embed():
    return MockEmbedding(embed_dim=16)


@pytest.fixture()
def root(tmp_path, monkeypatch):
    path = tmp_path / "packs"
    monkeypatch.setenv("RAG_PACKS_DIR", str(path))
    return path


def _doc(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build(tmp_path, root, embed, pack_id="stm32f1", family="STM32F1"):
    doc = _doc(tmp_path, f"{pack_id}.txt", f"{family} pack: SPI1_SCK is on PA5 for this family.")
    return packs.build_pack(
        pack_id, f"{family} docs", [family], [doc],
        source_urls={doc.name: "https://www.st.com/x.pdf"}, root=root, embed_model=embed,
    )


def test_build_writes_manifest_without_source_files(tmp_path, root, embed):
    pack_dir = _build(tmp_path, root, embed)
    manifest = packs.read_manifest(pack_dir)
    assert manifest["families"] == ["STM32F1"]
    assert manifest["chunks"] >= 1
    assert manifest["documents"][0]["source_url"] == "https://www.st.com/x.pdf"
    assert not (pack_dir / "documents").exists()
    assert (pack_dir / "lexical.sqlite3").exists()


def test_project_uses_family_packs_automatically(tmp_path, root, embed):
    _build(tmp_path, root, embed, "stm32f1", "STM32F1")
    _build(tmp_path, root, embed, "stm32h7", "STM32H7")
    project = RAGService(user_id=USER, project_id="1", embed_model=embed, users_root=tmp_path / "users")

    context = project.query("SPI1_SCK pin", chip_family="STM32F1", k=5)["context"]
    assert "STM32F1 pack" in context and "STM32H7 pack" not in context
    assert "scope: knowledge pack STM32F1 docs" in context
    assert "trust: vendor documentation" in context

    # No known family: no packs unless chosen.
    assert project.query("SPI1_SCK pin", k=5)["returncode"] == 1
    project.set_settings(packs=["stm32h7"])
    context = project.query("SPI1_SCK pin", k=5)["context"]
    assert "STM32H7 pack" in context and "STM32F1 pack" not in context
    # A chosen pack still obeys the family filter.
    assert "STM32H7 pack" not in project.query("SPI1_SCK pin", chip_family="STM32F1", k=5)["context"]
    project.set_settings(packs=None)
    assert project.get_settings()["packs"] is None


def test_incompatible_embedding_model_is_skipped(tmp_path, root, embed):
    _build(tmp_path, root, embed)
    other = MockEmbedding(embed_dim=16)
    other.model_name = "some/other-model"
    assert packs.packs_for(None, "STM32F1", root, "some/other-model") == []
    assert [p["compatible"] for p in packs.installed_packs(root, "some/other-model")] == [False]


def test_export_install_roundtrip_and_checksum(tmp_path, root, embed):
    _build(tmp_path, root, embed)
    archive, digest = packs.export_pack("stm32f1", tmp_path / "out" / "stm32f1.zip", root)
    assert packs.remove_pack("stm32f1", root)
    with pytest.raises(packs.PackError, match="checksum"):
        packs.install_pack(archive, "0" * 64, root)
    manifest = packs.install_pack(archive, digest, root)
    assert manifest["id"] == "stm32f1"
    # Reinstalling replaces the pack in place.
    packs.install_pack(archive, digest, root)
    assert [p["id"] for p in packs.installed_packs(root, manifest["embed_model"])] == ["stm32f1"]


def test_unsafe_archives_are_rejected(tmp_path, root):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../escape.txt", "x")
    with pytest.raises(packs.PackError, match="Unsafe"):
        packs.install_pack(evil, None, root)
    assert not (tmp_path / "escape.txt").exists()

    no_manifest = tmp_path / "empty.zip"
    with zipfile.ZipFile(no_manifest, "w") as archive:
        archive.writestr("chroma/x", "x")
    with pytest.raises(packs.PackError, match="manifest"):
        packs.install_pack(no_manifest, None, root)
    assert [p.name for p in root.iterdir()] == []


def test_catalog_lists_only_complete_entries(tmp_path):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        '{"packs": [{"id": "a", "url": "https://x/a.zip", "sha256": "ab"}, {"id": "b"}]}', encoding="utf-8"
    )
    assert [e["id"] for e in packs.load_catalog(catalog)] == ["a"]
    with pytest.raises(packs.PackError, match="not in the catalog"):
        packs.install_from_catalog("b", tmp_path, catalog)
