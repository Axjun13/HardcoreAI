"""Serial-output assertions, shared by the real serial port and the simulator.

An expectation list is one expectation per line (or separated by "|"):

* plain text            must appear somewhere in the output (case-sensitive)
* ``/regex/``           a regular expression that must match
* ``!text`` / ``!/re/`` must NOT appear (e.g. ``!HardFault``, ``!Error``)
* ``text x3``           must appear at least 3 times (shows a loop is running)
"""

from __future__ import annotations

import re
from typing import Any

_COUNT = re.compile(r"^(.*?)\s+x(\d{1,4})$")


def parse_expectations(expect: str) -> list[dict[str, Any]]:
    items = []
    for raw in re.split(r"\n|\s\|\s", expect or ""):
        text = raw.strip()
        if not text:
            continue
        negate = text.startswith("!")
        if negate:
            text = text[1:].strip()
        times = 1
        count = _COUNT.match(text)
        if count and not negate:
            text, times = count.group(1).strip(), int(count.group(2))
        if len(text) >= 2 and text.startswith("/") and text.endswith("/"):
            try:
                pattern = re.compile(text[1:-1], re.M)
            except re.error as exc:
                raise ValueError(f"bad regular expression {text}: {exc}") from exc
        else:
            pattern = re.compile(re.escape(text))
        items.append({"text": raw.strip(), "pattern": pattern, "negate": negate, "times": times})
    return items


def check_output(output: str, expect: str) -> dict[str, Any]:
    """{"passed": bool, "met": [...], "unmet": [...]} for *expect* on *output*."""
    met, unmet = [], []
    for item in parse_expectations(expect):
        hits = len(item["pattern"].findall(output or ""))
        ok = hits == 0 if item["negate"] else hits >= item["times"]
        (met if ok else unmet).append(
            item["text"] + ("" if item["negate"] or item["times"] == 1 else f" (seen {hits})")
        )
    return {"passed": not unmet, "met": met, "unmet": unmet}


def render_check(result: dict[str, Any]) -> str:
    lines = [f"Expected output: {'ALL MET' if result['passed'] else 'NOT MET'}"]
    lines += [f"  ok   {m}" for m in result["met"]]
    lines += [f"  MISSING {m}" for m in result["unmet"]]
    return "\n".join(lines)
