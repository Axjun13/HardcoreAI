"""Fuse vector and keyword results with Reciprocal Rank Fusion.

Each list votes ``1 / (RRF_K + rank)`` for every chunk it returns; the votes
are summed. Chunks containing exact identifiers from the question (a pin such
as ``PA9``, a register such as ``USART1_TX``, an address such as ``0x4001``)
get one extra vote, scaled by the share of identifiers they contain.
"""

from __future__ import annotations

import re

from .lexical import tokens

RRF_K = 60

# Terms that look like identifiers: they mix letters with digits or contain
# an underscore (PA9, I2C2_SCL, STM32F103, 0x4001, TIM1_CR1), or are numbers
# of three or more digits (3800).
_IDENTIFIER = re.compile(r"^(?=.*[a-z])(?=.*[0-9_])[a-z0-9_]{2,}$|^[0-9]{3,}$")


def identifiers(question: str) -> list[str]:
    return list(dict.fromkeys(t for t in tokens(question) if _IDENTIFIER.match(t)))


def fuse(
    ranked_lists: list[list[str]],
    texts: dict[str, str],
    question: str,
    *,
    identifier_boost: bool = True,
) -> list[tuple[str, float]]:
    """Return ``(node_id, score)`` sorted best first."""
    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, node_id in enumerate(ranked, start=1):
            scores[node_id] = scores.get(node_id, 0.0) + 1.0 / (RRF_K + rank)

    wanted = identifiers(question) if identifier_boost else []
    if wanted:
        for node_id in scores:
            present = set(tokens(texts.get(node_id, "")))
            share = sum(1 for term in wanted if term in present) / len(wanted)
            scores[node_id] += share / (RRF_K + 1)

    return sorted(scores.items(), key=lambda item: item[1], reverse=True)
