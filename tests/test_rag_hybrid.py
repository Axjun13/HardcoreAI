"""Hybrid retrieval: keyword index, fusion, MCU family filter, trust tiers."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("chromadb")
pytest.importorskip("llama_index.core")

from llama_index.core.embeddings import MockEmbedding  # noqa: E402

from rag import RAGService  # noqa: E402
from rag.hybrid import fuse, identifiers  # noqa: E402
from rag.lexical import LexicalIndex, query_terms  # noqa: E402
from rag.metadata import families_in_text, matches_family, normalise_family  # noqa: E402
from rag.service import trust_tier_for_url  # noqa: E402

USER = "11111111-2222-3333-4444-555555555555"


def _svc(root: Path, project: str = "1") -> RAGService:
    return RAGService(
        user_id=USER, project_id=project, embed_model=MockEmbedding(embed_dim=16), users_root=root
    )


def _add(svc: RAGService, name: str, text: str) -> None:
    svc.config.data_dir.mkdir(parents=True, exist_ok=True)
    (svc.config.data_dir / name).write_text(text, encoding="utf-8")
    assert svc.ingest()["returncode"] == 0


FILLER = "General description of the peripheral and its clock configuration. " * 3


def test_lexical_keeps_underscore_identifiers(tmp_path):
    index = LexicalIndex(tmp_path / "lex.sqlite3")
    index.add([("a", "f.txt", "USART1_TX is on PA9"), ("b", "f.txt", "USART1 overview")])
    hits = [node_id for node_id, _ in index.search("Which pin is USART1_TX?", 5)]
    assert hits[0] == "a"
    assert "which" not in query_terms("Which pin is USART1_TX?")


def test_identifiers_are_detected():
    assert identifiers("Which pins are I2C2_SCL and PA9 at 0x4001 3800?") == ["i2c2_scl", "pa9", "0x4001", "3800"]
    assert identifiers("How much flash memory is there?") == []


def test_fusion_rewards_agreement_and_identifiers():
    texts = {"a": "pa9 usart1_tx", "b": "unrelated", "c": "also unrelated"}
    fused = fuse([["b", "a"], ["a", "c"]], texts, "Which pin is USART1_TX?")
    assert fused[0][0] == "a"


def test_hybrid_finds_exact_identifier_that_vectors_miss(tmp_path):
    svc = _svc(tmp_path)
    # A mock embedder ranks arbitrarily; the keyword index must still surface
    # the one chunk holding the exact register name.
    for i in range(12):
        _add(svc, f"filler{i}.txt", f"{FILLER} Section {i}.")
    _add(svc, "target.txt", "The register TIM1_CR1 controls the advanced timer counter.")
    hits = svc.retrieve_nodes("What does TIM1_CR1 do?", 3, mode="hybrid")
    assert hits[0].node.metadata["filename"] == "target.txt"


def test_keyword_index_follows_deletes_and_backfills(tmp_path):
    svc = _svc(tmp_path)
    _add(svc, "keep.txt", "SPI1_SCK is on PA5.")
    _add(svc, "drop.txt", "SPI2_SCK is on PB13.")
    lexical = svc._lexical()
    _, collection = svc._chroma_collection(create=False)
    assert lexical.count() == collection.count()

    svc.remove_document("drop.txt")
    assert lexical.count() == collection.count()
    assert [n for n, _ in lexical.search("SPI2_SCK", 5)] == []

    # A store from before the keyword index existed is backfilled on query.
    lexical.path.unlink()
    hits = svc.retrieve_nodes("SPI1_SCK", 1, mode="hybrid")
    assert hits and hits[0].node.metadata["filename"] == "keep.txt"
    assert lexical.count() == collection.count()


def test_family_filter_drops_other_mcus_but_keeps_generic(tmp_path):
    svc = _svc(tmp_path)
    _add(svc, "f1.txt", "STM32F103C8 USART1 setup uses PA9 and PA10.")
    _add(svc, "h7.txt", "STM32H755 USART1 setup uses PB14 and PB15.")
    _add(svc, "generic.txt", "Any USART needs matching baud rates on both ends.")
    names = {
        n.node.metadata["filename"]
        for n in svc.retrieve_nodes("USART1 setup", 10, chip_family="STM32F1", mode="hybrid")
    }
    assert names == {"f1.txt", "generic.txt"}
    # The vector-only path applies the same filter.
    names = {
        n.node.metadata["filename"]
        for n in svc.retrieve_nodes("USART1 setup", 10, chip_family="STM32F1", mode="vector")
    }
    assert "h7.txt" not in names


def test_family_helpers():
    assert families_in_text("STM32F103x8 STM32F103xB Datasheet") == ["STM32F1"]
    assert families_in_text("RM0090 STM32F405/415, STM32F407/417") == ["STM32F4"]
    assert "ESP32S3" in families_in_text("ESP32-S3 Series datasheet")
    assert normalise_family("stm32f1") == "STM32F1"
    assert matches_family("", "STM32F1")
    assert matches_family("STM32F1,STM32F4", "stm32f4")
    assert not matches_family("STM32H7", "STM32F1")
    assert matches_family("STM32H7", "")


def test_trust_tiers(tmp_path):
    assert trust_tier_for_url("https://www.st.com/resource/en/datasheet/stm32f103c8.pdf") == "vendor"
    assert trust_tier_for_url("https://docs.espressif.com/projects/esp-idf/") == "vendor"
    assert trust_tier_for_url("https://www.pinterest.com/pin/123") == "web"
    assert trust_tier_for_url("https://notst.com/x") == "web"

    svc = _svc(tmp_path)
    _add(svc, "web__pinterest_com_pin.txt", "# source: https://www.pinterest.com/pin/1\n\nSTM32 pin chart.")
    _add(svc, "web__st_com_page.txt", "# source: https://www.st.com/en/page\n\nSTM32 pin chart.")
    context = svc.query("STM32 pin chart", k=5)["context"]
    assert "trust: unofficial web page" in context
    assert "trust: vendor documentation" in context
    hits = svc.retrieve_nodes("STM32 pin chart", 2, mode="hybrid")
    # Same text and relevance: the vendor page must rank first.
    assert hits[0].node.metadata["filename"] == "web__st_com_page.txt"


def test_reranker_reorders_candidates(tmp_path, monkeypatch):
    import rag.service as service

    class FakeCrossEncoder:
        # Scores a chunk by whether it mentions "PB13", whatever the retrievers thought.
        def rerank(self, query, texts):
            return [1.0 if "PB13" in t else 0.0 for t in texts]

    monkeypatch.setattr(service, "_get_reranker", lambda name: FakeCrossEncoder())
    svc = _svc(tmp_path)
    _add(svc, "a.txt", "SPI1_SCK is on PA5.")
    _add(svc, "b.txt", "SPI2_SCK is on PB13.")
    plain = svc.retrieve_nodes("SPI1_SCK", 2, mode="hybrid", reranker="")
    assert plain[0].node.metadata["filename"] == "a.txt"
    reranked = svc.retrieve_nodes("SPI1_SCK", 2, mode="hybrid", reranker="fake/model")
    assert reranked[0].node.metadata["filename"] == "b.txt"
    assert reranked[0].score == 1.0
