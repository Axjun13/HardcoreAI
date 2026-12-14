"""Structure-aware PDF reading: table columns, row records, chunks."""

from __future__ import annotations

from pathlib import Path

import pytest

from rag.pdf_structure import (
    PdfTable,
    _unreverse,
    fill_merged_cells,
    read_pdf,
    row_record,
    table_chunks,
    table_columns,
)

CORPUS = Path(__file__).resolve().parent / "eval" / "corpus" / "stm32f103c8.pdf"


def test_rotated_header_text_is_restored():
    assert _unreverse(")1(epyT") == "Type(1)"
    assert _unreverse("001AGBFL") == "LFBGA100"
    assert _unreverse("84NPFQFU/84PFQL") == "UFQFPN48/LQFP48"
    assert _unreverse("PA9") == "PA9"
    assert _unreverse("Pin name") == "Pin name"


def test_group_header_is_joined_with_sub_header():
    rows = [
        ["Pins", "", "Pin name", "Alternate functions", ""],
        ["46PFQL", "84PFQL", "", "Default", "Remap"],
        ["14", "10", "PA4", "SPI1_NSS", "-"],
    ]
    columns, header_rows = table_columns(rows)
    assert header_rows == 2
    assert columns == ["Pins LQFP64", "Pins LQFP48", "Pin name", "Alternate functions Default", "Alternate functions Remap"]


def test_single_header_row():
    columns, header_rows = table_columns([["Symbol", "Min", "Max"], ["VDD", "2.0", "3.6"]])
    assert (columns, header_rows) == (["Symbol", "Min", "Max"], 1)


def test_merged_cells_and_records():
    rows = fill_merged_cells([["VREFINT", "Ref", "1.16"], ["", "", "1.18"], ["", "", ""]])
    assert rows[1] == ["VREFINT", "Ref", "1.18"]
    assert rows[2] == ["", "", ""]  # a blank row is not a continuation
    assert row_record(["Symbol", "Min", "Max"], ["VDD", "-", "3.6"]) == "Symbol: VDD; Max: 3.6"


def test_table_chunks_repeat_caption_and_split():
    table = PdfTable("Table 5. Pin definitions", ["Pin", "AF"], [[f"PA{i}", f"AF{i}"] for i in range(80)])
    chunks = table_chunks(table, "28", limit=300)
    assert len(chunks) > 1
    assert all(c.startswith("Table 5. Pin definitions (page 28)") for c in chunks)
    assert sum(c.count("Pin: PA") for c in chunks) == 80


@pytest.mark.skipif(not CORPUS.exists(), reason="benchmark corpus not downloaded")
def test_datasheet_pin_table_keeps_columns():
    pages = read_pdf(CORPUS)
    assert len(pages) > 100
    page = pages[28]  # Table 5 continues on page 29 with PA5
    text = "\n".join(c for t in page.tables for c in table_chunks(t, page.label))
    assert "Pin name: PA5" in text
    assert "Alternate functions(4) Default: SPI1_SCK(9)/ ADC12_IN5" in text
    assert page.section.startswith("3 ") or "3 Pinouts" in page.section
