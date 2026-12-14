"""Search a project's own code by meaning ("where do we debounce the button?").

The symbol index (agent/code_index.py) answers exact names. This answers
descriptions: each source file is cut into function-sized chunks (plus one
chunk for the file's top: includes, macros, globals), embedded with the same
local model the document search uses, and ranked by meaning and by keywords,
fused like the document search (rag/hybrid.py).

Code is kept out of the document knowledge base on purpose: datasheet answers
should not be crowded by the project's own code. Embeddings are cached in
memory by chunk text, so after the first search only changed functions are
embedded again.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from dataclasses import dataclass

from agent.code_index import CodeIndex, index_for

MAX_CHUNK_LINES = 80
TOP_K = 6
SHOWN_LINES = 18

_EMBED_CACHE: dict[str, list[float]] = {}
_CACHE_LIMIT = 20000
_LOCK = threading.Lock()
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")


@dataclass
class CodeChunk:
    path: str
    start: int  # 1-based, inclusive
    end: int
    title: str
    text: str

    @property
    def key(self) -> str:
        return hashlib.sha1(self.text.encode("utf-8", "replace")).hexdigest()


def chunk_project(index: CodeIndex) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []
    for path in sorted(index.files):
        lines = index.files[path].split("\n")
        starts = sorted({s.line for s in index.outline(path) if s.kind == "function"})
        if not starts:
            for begin in range(0, len(lines), MAX_CHUNK_LINES):
                part = lines[begin:begin + MAX_CHUNK_LINES]
                if any(l.strip() for l in part):
                    chunks.append(CodeChunk(path, begin + 1, begin + len(part), path, "\n".join(part)))
            continue
        top_end = starts[0] - 1  # last line before the first function and its comment
        while top_end > 0 and lines[top_end - 1].strip().startswith(("//", "/*", "*", "*/")):
            top_end -= 1
        if top_end > 0:
            head = lines[:top_end][:MAX_CHUNK_LINES]
            if any(l.strip() for l in head):
                chunks.append(CodeChunk(path, 1, len(head), f"{path} (top of file)", "\n".join(head)))
        bounds = starts + [len(lines) + 1]
        names = {s.line: s.signature for s in index.outline(path) if s.kind == "function"}
        for begin, nxt in zip(bounds, bounds[1:]):
            # Comments right above a function belong to it, not to the previous one.
            end = nxt - 1
            while end > begin and lines[end - 1].strip().startswith(("//", "/*", "*")):
                end -= 1
            first = begin
            while first > 1 and lines[first - 2].strip().startswith(("//", "/*", "*", "*/")):
                first -= 1
            part = lines[first - 1:min(end, first - 1 + MAX_CHUNK_LINES)]
            chunks.append(CodeChunk(path, first, first + len(part) - 1, names.get(begin, path), "\n".join(part)))
    return chunks


def _embed(texts: list[str], query: bool = False) -> list[list[float]]:
    from rag.service import _get_embed_model

    model = _get_embed_model()
    if query:
        return [model.get_query_embedding(texts[0])]
    return model.get_text_embedding_batch(texts)


def _vectors(chunks: list[CodeChunk]) -> list[list[float]]:
    with _LOCK:
        missing = [c for c in chunks if c.key not in _EMBED_CACHE]
        if missing:
            texts = [f"{c.path}: {c.title}\n{c.text}"[:2000] for c in missing]
            for chunk, vector in zip(missing, _embed(texts)):
                _EMBED_CACHE[chunk.key] = vector
            if len(_EMBED_CACHE) > _CACHE_LIMIT:
                _EMBED_CACHE.clear()
                return _vectors(chunks)
        return [_EMBED_CACHE[c.key] for c in chunks]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
# Words people use for things firmware spells differently.
_SYNONYMS = {
    "interrupt": {"irq", "isr", "irqhandler"},
    "delay": {"delay", "sleep", "wait"},
    "timer": {"tim", "timer"},
    "debounce": {"debounce", "bounce", "bounces"},
    "button": {"button", "key", "switch"},
    "serial": {"uart", "usart", "serial"},
    "speed": {"baud", "baudrate", "speed"},
    "setup": {"init", "setup", "config", "configure"},
}


def _parts(text: str) -> set[str]:
    """Words of *text*, with identifiers also split at _ and at camel case."""
    out: set[str] = set()
    for word in _WORD.findall(text):
        out.add(word.lower())
        for piece in word.split("_"):
            if piece:
                out.add(piece.lower())
                out.update(p.lower() for p in _CAMEL.findall(piece))
    return out


def _keyword_rank(query: str, chunks: list[CodeChunk]) -> list[int]:
    terms = {t.lower() for t in _WORD.findall(query) if len(t) > 2} - {"the", "where", "what", "how", "does", "and", "for"}
    if not terms:
        return []
    scored = []
    for i, chunk in enumerate(chunks):
        parts = _parts(chunk.title + " " + chunk.text)
        hits = sum(1 for t in terms if t in parts or parts & _SYNONYMS.get(t, set()))
        if hits:
            scored.append((hits / len(terms), -len(chunk.text), i))
    return [i for *_score, i in sorted(scored, reverse=True)]


def search(files: dict[str, dict], query: str, k: int = TOP_K, embed=True) -> list[tuple[CodeChunk, float]]:
    index = index_for(files)
    chunks = chunk_project(index)
    if not chunks or not (query or "").strip():
        return []
    ranked_lists: list[list[str]] = []
    keyword = _keyword_rank(query, chunks)
    if keyword:
        ranked_lists.append([str(i) for i in keyword[:50]])
    if embed:
        try:
            vectors = _vectors(chunks)
            q = _embed([query], query=True)[0]
            by_meaning = sorted(range(len(chunks)), key=lambda i: _cosine(q, vectors[i]), reverse=True)
            ranked_lists.insert(0, [str(i) for i in by_meaning[:50]])
        except Exception:  # noqa: BLE001 — no model: keywords still work
            pass
    if not ranked_lists:
        return []
    from rag.hybrid import fuse

    fused = fuse(ranked_lists, {str(i): chunks[i].text for i in range(len(chunks))}, query)
    return [(chunks[int(node)], score) for node, score in fused[:k]]


def render(results: list[tuple[CodeChunk, float]], query: str) -> str:
    if not results:
        return f"No code in the project matches '{query}'."
    lines = [f"Code most related to '{query}' (best first):"]
    for chunk, _score in results:
        body = chunk.text.split("\n")
        shown = body[:SHOWN_LINES]
        lines.append(f"\n{chunk.path}:{chunk.start}-{chunk.end}  {chunk.title}")
        lines += [f"  {chunk.start + i:5}  {line}" for i, line in enumerate(shown)]
        if len(body) > SHOWN_LINES:
            lines.append(f"  ... {len(body) - SHOWN_LINES} more line(s): view_file('{chunk.path}', "
                         f"{chunk.start + SHOWN_LINES}, {chunk.end})")
    return "\n".join(lines)
