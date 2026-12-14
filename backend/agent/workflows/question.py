"""Question workflow: answer from numbered sources and check the citations.

1. Gather sources: the project's documents and knowledge packs (filtered to
   the project's MCU family), the part's SVD register data for peripherals or
   registers the question names, and the project's board facts.
2. One LLM call that must cite every fact as ``[S1]``.
3. A deterministic check: every pin, register, address or peripheral name in
   a cited sentence must appear in a source that sentence cites. Values that
   do not are listed under the answer as unverified.

When there is no source at all the workflow returns None and the general
agent answers instead (it can search the web).
"""

from __future__ import annotations

import re
from typing import Any

MAX_DOC_SOURCES = 5
MAX_SVD_SOURCES = 3
SOURCE_CHARS = 1800

_SYSTEM = """You answer questions about microcontroller hardware and firmware.
Use ONLY the numbered sources below for facts about this part: pins, registers,
addresses, bit fields, limits and electrical values.

Rules:
- Put the source number right after each fact, like this: "USART1_TX is on PA9 [S2]."
- Every pin, register, address, bit name or number you state needs a citation.
- If the sources do not contain the answer, say so plainly and say which document
  would have it. You may add general background only in a final paragraph that
  starts with "General knowledge (not from the sources):", with no citations.
- Never invent addresses, pin numbers or values.
- You can only answer. You cannot save notes, remember decisions, or change
  files: never say you did. If asked to, say it needs a separate request.
- Be concise: answer first, then any detail."""

# Things a reader would copy into code or wiring: these must be backed.
_IDENT = re.compile(
    r"\b(?:P[A-K]\d{1,2}|0x[0-9A-Fa-f]{1,8}(?:[ _][0-9A-Fa-f]{4})?|[A-Z][A-Z0-9]{1,}_[A-Z0-9_]{2,}|"
    r"(?:USART|UART|SPI|I2C|TIM|ADC|DAC|CAN|DMA)\d{1,2})\b"
)
_CITE = re.compile(r"\[S(\d+)(?:\s*,\s*S?(\d+))*\]")
_CITE_NUMS = re.compile(r"S?(\d+)")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_GENERAL = re.compile(r"general knowledge \(not from the sources\)", re.I)
_SVD_TARGET = re.compile(
    r"\b((?:USART|UART|SPI|I2C|TIM|ADC|DAC|CAN|GPIO[A-K]|RCC|DMA\d?|EXTI|AFIO|FLASH|PWR|RTC|IWDG|WWDG)\d*)"
    r"(?:\s*->\s*|_)?([A-Z][A-Z0-9]+)?\b"
)


def _norm(text: str) -> str:
    return re.sub(r"[\s_]", "", (text or "").upper())


_SIGNALS = ("TX", "RX", "CK", "CTS", "RTS", "SCK", "MISO", "MOSI", "NSS", "SCL", "SDA", "SMBA",
            "CH1", "CH2", "CH3", "CH4", "ETR", "BKIN", "IN0", "IN1", "IN2", "IN3", "OUT")
_PERIPH_NAME = re.compile(r"\b((?:USART|UART|SPI|I2C|I2S|TIM|ADC|DAC)\d{1,2}|CAN\d?)\b", re.I)


def identifier_query(question: str) -> str:
    """Datasheet-style signal names for a plain-English question.

    "Which pins carry USART1 TX and RX?" -> "USART1_TX USART1_RX". Pin tables
    list these exact names, and keyword search ranks exact names highly, so
    this finds rows that the prose question misses.
    """
    upper = (question or "").upper()
    words = set(re.findall(r"[A-Z0-9]+", upper))
    names = []
    for match in _PERIPH_NAME.finditer(upper):
        periph = match.group(1)
        signals = [sig for sig in _SIGNALS if sig in words]
        for sig in signals:
            # ST names CAN pins both ways across datasheets: CAN_RX and CANRX.
            variants = [f"{periph}_{sig}"] + ([f"{periph}{sig}"] if periph.startswith("CAN") else [])
            for name in variants:
                if name not in names:
                    names.append(name)
    return " ".join(names)


MAX_NAME_SEARCHES = 6
MAX_SOURCES_WITH_NAMES = 10
HITS_PER_NAME = 3  # default pins + partial remap + full remap


def _search_docs(svc, ctx, question: str) -> list:
    nodes = svc.search(question, chip_family=ctx.family, k=MAX_DOC_SOURCES)
    names = identifier_query(question).split()[:MAX_NAME_SEARCHES]
    if not names:
        return nodes
    # One search per signal name: a signal's default row and its remap rows
    # all carry the exact name, so the top hits usually are those rows.
    # Round-robin (every name's best hit before any second hit), then the
    # prose results, without duplicates.
    per_name = [svc.search(f"{name} pin", chip_family=ctx.family, k=HITS_PER_NAME) for name in names]
    ordered = [hits[i] for i in range(HITS_PER_NAME) for hits in per_name if len(hits) > i] + nodes
    merged, seen = [], set()
    for node in ordered:
        key = node.node.node_id
        if key not in seen:
            seen.add(key)
            merged.append(node)
    return merged[:MAX_SOURCES_WITH_NAMES]


def doc_sources(ctx, question: str) -> list[dict[str, Any]]:
    if not ctx.project_id:
        return []
    try:
        from rag import RAGService
        from rag.service import _trust_tier_for

        svc = RAGService(user_id=ctx.user_id, project_id=ctx.project_id) if getattr(ctx, "user_id", None) else None
        if svc is None:
            return []
        nodes = _search_docs(svc, ctx, question)
    except Exception:
        return []
    sources = []
    for node in nodes:
        meta = node.node.metadata or {}
        where = f"{meta.get('filename', 'document')}"
        if meta.get("page_label"):
            where += f", page {meta['page_label']}"
        if meta.get("section"):
            where += f" ({meta['section']})"
        if meta.get("scope") == "pack":
            where += f" [knowledge pack {meta.get('pack', '')}]".rstrip()
        if _trust_tier_for(node.node) == "web":
            where += " [unofficial web page]"
        sources.append({"kind": "document", "label": where, "text": node.node.get_content().strip()[:SOURCE_CHARS]})
    return sources


def svd_sources(ctx, question: str) -> list[dict[str, Any]]:
    if not ctx.mcu:
        return []
    try:
        from boards import avr_regs
        from boards.svd import lookup
    except Exception:
        return []
    if avr_regs.is_avr(ctx.mcu):
        return avr_register_sources(ctx, question)
    sources, seen = [], set()
    for match in _SVD_TARGET.finditer(question.upper()):
        query = match.group(1) + (f"_{match.group(2)}" if match.group(2) else "")
        if query in seen:
            continue
        seen.add(query)
        try:
            text = lookup(ctx.mcu, query, max_registers=25)
        except Exception:
            continue
        if text.startswith("No SVD") or " has no peripheral " in text:
            continue
        sources.append({"kind": "svd", "label": f"{ctx.mcu} register file (SVD), {query}", "text": text[:SOURCE_CHARS]})
        if len(sources) >= MAX_SVD_SOURCES:
            break
    return sources


def avr_register_sources(ctx, question: str) -> list[dict[str, Any]]:
    """avr-libc register facts for AVR register or bit names in the question."""
    from boards import avr_regs

    names = avr_regs.all_names()
    sources = []
    for token in dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", question.upper())):
        if token not in names["registers"] and token not in names["bits"]:
            continue
        text = avr_regs.lookup(ctx.mcu, token)
        if text.startswith("No avr-libc"):
            return []
        sources.append({"kind": "svd", "label": f"{ctx.mcu} register header (avr-libc), {token}",
                        "text": text[:SOURCE_CHARS]})
        if len(sources) >= MAX_SVD_SOURCES:
            break
    return sources


def board_source(ctx) -> list[dict[str, Any]]:
    if not ctx.has_board:
        return []
    lines = [ctx.summary()]
    for item in ctx.pin_assignments[:40]:
        lines.append(f"{item.get('component')}.{item.get('component_pin')} -> {item.get('board_pin')} ({item.get('signal')})")
    return [{"kind": "board", "label": f"Project board facts ({ctx.board_label})", "text": "\n".join(lines)}]


def render_sources(sources: list[dict[str, Any]]) -> str:
    return "\n\n".join(f"[S{i}] {s['label']}\n{s['text']}" for i, s in enumerate(sources, start=1))


def check_citations(answer: str, sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Find values the answer states without support in its cited sources."""
    texts = {i: _norm(s["text"] + " " + s["label"]) for i, s in enumerate(sources, start=1)}
    unsupported: list[str] = []
    uncited: list[str] = []
    bad_numbers: set[int] = set()
    cited_any = False
    general = False
    for sentence in _SENTENCE.split(answer or ""):
        if _GENERAL.search(sentence):
            general = True  # everything from here on is declared background
        nums = set()
        for cite in _CITE.finditer(sentence):
            nums.update(int(n) for n in _CITE_NUMS.findall(cite.group(0)))
        cited_any = cited_any or bool(nums)
        bad_numbers.update(n for n in nums if n not in texts)
        idents = {m.group(0) for m in _IDENT.finditer(_CITE.sub("", sentence))}
        if not idents or general:
            continue
        valid = [n for n in nums if n in texts]
        for ident in sorted(idents):
            key = _norm(ident)
            if valid:
                if not any(key in texts[n] for n in valid):
                    unsupported.append(ident)
            elif not any(key in t for t in texts.values()):
                uncited.append(ident)
    return {
        "cited": cited_any,
        "unsupported": sorted(set(unsupported)),
        "uncited": sorted(set(uncited)),
        "invalid_citations": sorted(bad_numbers),
    }


def compose_final(answer: str, sources: list[dict[str, Any]], check: dict[str, Any]) -> str:
    lines = [answer.strip(), "", "**Sources**"]
    used = {int(n) for c in _CITE.finditer(answer) for n in _CITE_NUMS.findall(c.group(0))}
    for i, source in enumerate(sources, start=1):
        if i in used:
            lines.append(f"- [S{i}] {source['label']}")
    if not used:
        lines.append("- (the answer cites none of the sources)")
    problems = check["unsupported"] + check["uncited"]
    if problems:
        lines += ["", "**Unverified:** these values are not in the cited sources, so check them before use: "
                  + ", ".join(problems) + "."]
    if check["invalid_citations"]:
        lines += ["", "Citations to sources that do not exist were ignored: "
                  + ", ".join(f"S{n}" for n in check["invalid_citations"]) + "."]
    return "\n".join(lines)


async def run_question_workflow(*, problem: str, ctx, complete_fn, messages=None, on_event=None):
    """Answer *problem* from sources. Returns an AgentTrace, or None to fall back."""
    from agent.parser import AgentTrace

    async def emit(event: dict) -> None:
        if on_event is not None:
            try:
                await on_event(event)
            except Exception:  # noqa: BLE001
                pass

    sources = doc_sources(ctx, problem) + svd_sources(ctx, problem)
    if not sources:
        return None  # nothing to cite: the general agent (with web search) answers
    sources += board_source(ctx)
    kinds = sorted({s["kind"] for s in sources})
    await emit({"type": "note", "message": f"Answering from {len(sources)} source(s): {', '.join(kinds)}."})

    history = [m for m in (messages or []) if m.get("role") in {"user", "assistant"}][-6:]
    prompt = f"Sources:\n\n{render_sources(sources)}\n\nQuestion: {problem}"
    answer = str(await complete_fn([{"role": "system", "content": _SYSTEM}, *history,
                                    {"role": "user", "content": prompt}])).strip()
    check = check_citations(answer, sources)
    final = compose_final(answer, sources, check)

    trace = AgentTrace(phase="coding", final=final)
    trace.steps = [{"workflow": "question", "sources": [s["label"] for s in sources], "citation_check": check}]
    trace.messages = [*(messages or []), {"role": "user", "content": problem}, {"role": "assistant", "content": answer}]
    await emit({"type": "final", "text": final})
    return trace
