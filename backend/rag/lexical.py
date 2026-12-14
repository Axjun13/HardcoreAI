"""Keyword (BM25) index beside each Chroma store, built on SQLite FTS5.

Vector search alone ranks ``USART1_TX`` or ``0x4001 3800`` by meaning, not by
the exact string. This index finds chunks that contain the exact terms.

The tokenizer keeps ``_`` inside tokens, so ``TIM1_CR1`` and
``HAL_UART_Transmit`` stay single terms. FTS5 ships with Python's sqlite3, so
this adds no dependency.

The index mirrors the Chroma collection chunk for chunk (same ids). It is
rebuilt from Chroma when the counts differ, which also covers stores created
before this index existed.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterable

_TOKEN = re.compile(r"[A-Za-z0-9_]+")

# Words that carry no meaning in a hardware question. Kept short on purpose:
# "pin", "clock" or "mode" are real signals here.
_STOPWORDS = frozenset(
    "a an and are as at be by can do does for from how i in is it its me my of on or "
    "the their there these this to under what when where which who why will with "
    "you your default".split()
)


_IDENT_TERM = re.compile(r"^(?=.*\d)(?=.*_)[a-z0-9_]{4,}$")


def tokens(text: str) -> list[str]:
    """Lowercase terms the way the FTS5 tokenizer splits them."""
    return [t.lower() for t in _TOKEN.findall(text or "")]


def query_terms(question: str) -> list[str]:
    seen: dict[str, None] = {}
    for term in tokens(question):
        if term in _STOPWORDS:
            continue
        seen.setdefault(term, None)
    return list(seen)


class LexicalIndex:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path))
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5("
            "node_id UNINDEXED, filename UNINDEXED, text, "
            "tokenize = \"unicode61 tokenchars '_'\")"
        )
        return conn

    def count(self) -> int:
        if not self.path.exists():
            return 0
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])

    def counts_by_filename(self) -> dict[str, int]:
        """Indexed chunks per file: how the document list knows a file is ready."""
        if not self.path.exists():
            return {}
        with closing(self._connect()) as conn:
            return {
                str(name): int(n)
                for name, n in conn.execute("SELECT filename, count(*) FROM chunks GROUP BY filename")
            }

    def add(self, rows: Iterable[tuple[str, str, str]]) -> None:
        """Add ``(node_id, filename, text)`` rows."""
        with closing(self._connect()) as conn, conn:
            conn.executemany("INSERT INTO chunks (node_id, filename, text) VALUES (?, ?, ?)", rows)

    def delete_filename(self, filename: str) -> None:
        if not self.path.exists():
            return
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM chunks WHERE filename = ?", (filename,))

    def rebuild(self, rows: Iterable[tuple[str, str, str]]) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM chunks")
            conn.executemany("INSERT INTO chunks (node_id, filename, text) VALUES (?, ?, ?)", rows)

    def search(self, question: str, limit: int) -> list[tuple[str, float]]:
        """Best-matching ``(node_id, bm25)`` pairs; lower bm25 is better."""
        terms = query_terms(question)
        if not terms or not self.path.exists():
            return []
        # Signal names match as prefixes too: PDF text often breaks or extends
        # them ("TIM2_CH1_ ETR", "TIM2_CH1_ETR" for a TIM2_CH1 question).
        match = " OR ".join(
            '"' + term.replace('"', '""') + '"' + ("*" if _IDENT_TERM.match(term) else "")
            for term in terms
        )
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT node_id, bm25(chunks) AS rank FROM chunks WHERE chunks MATCH ? "
                "ORDER BY rank LIMIT ?",
                (match, int(limit)),
            ).fetchall()
        return [(str(node_id), float(rank)) for node_id, rank in rows]
