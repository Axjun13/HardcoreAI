"""Hardware metadata for indexed documents.

Tags each document with the MCU families its title pages name, so retrieval
can keep an STM32F1 project from being answered out of an STM32H7 manual.

Only the first pages are read: datasheets and reference manuals name their
parts there, while later pages mention other parts in passing (ordering
tables, migration notes). A document that names no part gets no family and
is treated as generic.
"""

from __future__ import annotations

import re

from boards.family_map import derive_espressif_info, derive_family_info

# STM32F103x8, STM32H755ZI, STM32WB55, STM32F405/415 (the "/415" tail is
# ignored: the prefix is enough for the family).
_STM32 = re.compile(r"\bSTM32[A-Z]{1,2}\d{1,3}[A-Za-z0-9]*", re.I)
# ESP32, ESP32-S3, ESP32-C3, ESP32S2
_ESP32 = re.compile(r"\bESP32(?:-?[SCHP]\d)?\b", re.I)

# Text a project's family may be written as, e.g. "stm32f1", "ESP32-S3".
_FAMILY_CLEAN = re.compile(r"[^A-Z0-9]")


def normalise_family(family: str | None) -> str:
    """Canonical family key: 'stm32f1' / 'STM32F1' -> 'STM32F1', 'esp32-s3' -> 'ESP32S3'."""
    return _FAMILY_CLEAN.sub("", (family or "").upper())


def families_in_text(text: str) -> list[str]:
    """MCU families named in *text*, most specific first, without duplicates."""
    found: list[str] = []
    for match in _STM32.finditer(text or ""):
        family = derive_family_info(match.group(0)).get("family", "unknown")
        if family != "unknown":
            found.append(family)
    for match in _ESP32.finditer(text or ""):
        found.append(derive_espressif_info(match.group(0)).get("family", "ESP32"))
    normalised = [normalise_family(f) for f in found]
    return list(dict.fromkeys(f for f in normalised if f))


def document_families(page_texts: list[str], pages: int = 2) -> list[str]:
    """Families named on a document's first *pages* pages."""
    return families_in_text("\n".join(page_texts[:pages]))


def join_families(families: list[str]) -> str:
    """Chroma metadata values must be scalars, so families are stored joined."""
    return ",".join(families)


def matches_family(stored: str | None, family: str | None) -> bool:
    """True when a chunk may answer a question about *family*.

    Chunks with no family (generic or web pages) always match. A request with
    no family matches everything.
    """
    wanted = normalise_family(family)
    if not wanted or not stored:
        return True
    return wanted in {normalise_family(f) for f in str(stored).split(",")}
