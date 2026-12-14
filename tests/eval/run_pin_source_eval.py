"""How often the question workflow's sources contain the right pin-table rows.

For each question in retrieval/stm32f1_pin_questions.json, run the workflow's
source selection (agent.workflows.question._search_docs) over the datasheet and
count expected (pin, signal) rows found together in one source. Rows that are
in no chunk of the index at all are reported separately (an ingestion gap,
not a retrieval miss).

    backend/.venv/Scripts/python.exe tests/eval/run_pin_source_eval.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
GOLD = HERE / "retrieval" / "stm32f1_pin_questions.json"


def has_row(text: str, pin: str, signal: str) -> bool:
    import re

    return bool(re.search(rf"\b{re.escape(pin)}\b", text)) and signal in text


def main() -> int:
    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(REPO / "backend"))
    os.chdir(REPO / "backend")
    import core.config  # noqa: F401
    from agent.workflows import question as q
    from run_retrieval_eval import build_service

    gold = json.loads(GOLD.read_text(encoding="utf-8"))["questions"]
    with tempfile.TemporaryDirectory(prefix="hc-pin-eval-", ignore_cleanup_errors=True) as tmp:
        svc = build_service(Path(tmp))
        svc.stage_documents(sorted((HERE / "corpus").glob("*.pdf")))
        svc.ingest()
        everything = [n.node.get_content() for n in svc.search("pin definitions alternate functions remap", k=400)]
        ctx = SimpleNamespace(family="STM32F1")
        found = total = missing_from_index = 0
        sources_used = []
        for item in gold:
            nodes = q._search_docs(svc, ctx, item["q"])
            texts = [n.node.get_content() for n in nodes]
            sources_used.append(len(texts))
            row_hits = []
            for pin, signal in item["rows"]:
                in_index = any(has_row(t, pin, signal) for t in everything)
                hit = any(has_row(t, pin, signal) for t in texts)
                if not in_index:
                    missing_from_index += 1
                    row_hits.append(f"{pin}/{signal}=not-in-index")
                    continue
                total += 1
                found += hit
                row_hits.append(f"{pin}/{signal}={'ok' if hit else 'MISS'}")
            print(f"- {item['q'][:60]:60} " + " ".join(row_hits))
        svc.close()
    print(f"\nrows found in sources: {found}/{total} = {found / max(total, 1):.2f}"
          f"  (mean {sum(sources_used) / len(sources_used):.1f} document sources per question;"
          f" {missing_from_index} expected rows not in the index)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
