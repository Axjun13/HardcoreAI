"""Structure-aware PDF reading: prose, tables and section titles per page.

Plain text extraction flattens a datasheet table into a stream of cells, so
a chunk holding ``PA5 I/O ... SPI1_SCK`` no longer says which column is the
default alternate function. Here each table row becomes a record that names
its columns (``Pin name: PA5; Alternate functions Default: SPI1_SCK``), and
every table chunk repeats the table caption.

Uses pdfplumber (MIT). If it is missing or a page fails, that page falls back
to pypdf's plain text, so ingestion never gets worse than before.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# Text for one table chunk before it is closed; well under CHUNK_SIZE tokens
# so the sentence splitter keeps each group whole.
TABLE_CHUNK_CHARS = 1000

_EMPTY_CELLS = {"", "-", "–", "—"}
# Rotated header text comes out reversed: ")1(epyT" -> "Type(1)",
# "001AGBFL" -> "LFBGA100".
_REVERSED_NOTE = re.compile(r"^\)\d+\(")
_REVERSED_PACKAGE = re.compile(r"^\d+[A-Z]{2,}[A-Z0-9/]*$")
_CAPTION = re.compile(r"^Table\s+\d+[.:]", re.I)
_NOT_SECTION = re.compile(r"^(Table|Figure)\s+\d+", re.I)


@dataclass
class PdfTable:
    caption: str
    columns: list[str]
    rows: list[list[str]]


@dataclass
class PdfPage:
    number: int  # 1-based
    label: str
    section: str
    text: str
    tables: list[PdfTable] = field(default_factory=list)


def _clean(cell: object) -> str:
    return " ".join(str(cell or "").split())


def _unreverse(cell: str) -> str:
    if _REVERSED_NOTE.match(cell):
        return cell[::-1]
    if _REVERSED_PACKAGE.match(cell):
        return "/".join(part[::-1] for part in cell.split("/"))
    return cell


def table_columns(raw_rows: list[list[str]]) -> tuple[list[str], int]:
    """Column names and the number of header rows.

    The first row is the header. When it has blank cells (a group header that
    spans several columns, e.g. "Pins" over package names), the second row is
    a sub-header: group names are carried right and joined with it.
    """
    if not raw_rows:
        return [], 0
    first = [_unreverse(c) for c in raw_rows[0]]
    if len(raw_rows) > 1 and any(not c for c in first) and any(first):
        second = [_unreverse(c) for c in raw_rows[1]]
        columns, group = [], ""
        for top, sub in zip(first, second):
            group = top or group
            columns.append(" ".join(part for part in (group, sub) if part) or "")
        header_rows = 2
    else:
        columns, header_rows = first, 1
    columns = [c or f"Column {i + 1}" for i, c in enumerate(columns)]
    return columns, header_rows


def fill_merged_cells(rows: list[list[str]]) -> list[list[str]]:
    """Fill a row's leading blank cells from the row above.

    A cell merged across rows (one ``VREFINT`` symbol over two condition
    rows) is extracted once, leaving the later rows without their key.
    Only cells before the row's first value are filled, and only when the row
    has values, so it reads as a continuation rather than a new entry.
    """
    filled: list[list[str]] = []
    for row in rows:
        lead = next((i for i, cell in enumerate(row) if cell), len(row))
        if filled and 0 < lead < len(row):
            previous = filled[-1]
            row = [previous[i] if i < lead and i < len(previous) else cell for i, cell in enumerate(row)]
        filled.append(row)
    return filled


def row_record(columns: list[str], row: list[str]) -> str:
    parts = [
        f"{name}: {value}"
        for name, value in zip(columns, row)
        if value not in _EMPTY_CELLS
    ]
    return "; ".join(parts)


def table_chunks(table: PdfTable, page_label: str, limit: int = TABLE_CHUNK_CHARS) -> list[str]:
    """Row records grouped into chunk texts, each headed by the caption."""
    title = table.caption or "Table"
    head = f"{title} (page {page_label})"
    chunks, current = [], [head]
    size = len(head)
    for row in table.rows:
        record = row_record(table.columns, row)
        if not record:
            continue
        if size + len(record) > limit and len(current) > 1:
            chunks.append("\n".join(current))
            current, size = [head], len(head)
        current.append(record)
        size += len(record) + 1
    if len(current) > 1:
        chunks.append("\n".join(current))
    return chunks


def _section_starts(reader) -> list[tuple[int, str]]:
    """(page index, title) for outline entries that are sections."""
    starts: list[tuple[int, str]] = []

    def walk(items) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item)
                continue
            try:
                title = _clean(item.title)
                page = reader.get_destination_page_number(item)
            except Exception:
                continue
            if title and page is not None and page >= 0 and not _NOT_SECTION.match(title):
                starts.append((page, title))

    try:
        walk(reader.outline)
    except Exception:
        return []
    return sorted(starts, key=lambda item: item[0])


def _section_for(starts: list[tuple[int, str]], index: int) -> str:
    """Sections on page *index*: the one running at the top of the page,
    then each that starts on it."""
    running, starting = "", []
    for page, name in starts:
        if page < index:
            running = name
        elif page == index:
            starting.append(name)
        else:
            break
    titles = ([running] if running else []) + starting
    return " / ".join(dict.fromkeys(titles))


def _caption_above(page, top: float) -> str:
    try:
        region = page.crop((0, max(0, top - 40), page.width, top))
        lines = [line.strip() for line in (region.extract_text() or "").splitlines()]
    except Exception:
        return ""
    captions = [line for line in lines if _CAPTION.match(line)]
    return captions[-1] if captions else ""


def _plumber_page(page) -> tuple[str, list[PdfTable]]:
    tables: list[PdfTable] = []
    prose_page = page
    for found in page.find_tables():
        raw = [[_clean(c) for c in row] for row in found.extract()]
        raw = [row for row in raw if any(row)]
        columns, header_rows = table_columns(raw)
        rows = fill_merged_cells(raw[header_rows:])
        if not columns or not rows:
            continue
        tables.append(PdfTable(_caption_above(page, found.bbox[1]), columns, rows))
        prose_page = prose_page.outside_bbox(found.bbox)
    text = prose_page.extract_text() or ""
    return text, tables


def read_pdf(path: Path, *, structured: bool = True) -> list[PdfPage]:
    """Pages of *path* with prose, tables and section titles."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    try:
        labels = list(reader.page_labels)
    except Exception:
        labels = []
    starts = _section_starts(reader)

    plumber = None
    if structured:
        try:
            import pdfplumber

            plumber = pdfplumber.open(str(path))
        except Exception:
            plumber = None

    pages: list[PdfPage] = []
    try:
        for index, pypdf_page in enumerate(reader.pages):
            label = labels[index] if index < len(labels) else str(index + 1)
            text, tables = "", []
            if plumber is not None:
                try:
                    text, tables = _plumber_page(plumber.pages[index])
                except Exception:
                    text, tables = "", []
            if not text.strip() and not tables:
                text = pypdf_page.extract_text() or ""
            pages.append(PdfPage(index + 1, label, _section_for(starts, index), text, tables))
    finally:
        if plumber is not None:
            plumber.close()
    return pages
