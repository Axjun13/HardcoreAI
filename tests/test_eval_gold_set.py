"""The retrieval benchmark's gold set stays well-formed and matches its PDFs."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parent / "eval"
sys.path.insert(0, str(EVAL_DIR))

import run_retrieval_eval as bench  # noqa: E402


def test_gold_set_schema():
    gold = bench.load_gold(bench.DEFAULT_GOLD)
    assert len(gold["questions"]) >= 30
    assert {q["kind"] for q in gold["questions"]} == {"concept", "identifier"}


def test_gold_set_matches_corpus_pages():
    gold = bench.load_gold(bench.DEFAULT_GOLD)
    try:
        paths = bench.resolve_corpus(gold, bench.DEFAULT_CORPUS)
    except FileNotFoundError as exc:
        pytest.skip(f"benchmark corpus not downloaded: {exc}")
    assert bench.validate_gold(gold, paths) == []


def test_scoring_counts_first_correct_page():
    gold = {
        "documents": {"D": {"filename": "d.pdf"}},
        "questions": [
            {"id": "q1", "kind": "concept", "doc": "D", "expected_pages": [5]},
            {"id": "q2", "kind": "identifier", "doc": "D", "expected_pages": [9]},
        ],
    }
    results = {
        "q1": [{"filename": "d.pdf", "page": 4}, {"filename": "d.pdf", "page": 5}],
        "q2": [{"filename": "other.pdf", "page": 9}],
    }
    report = bench.score(gold, results)
    assert report["overall"]["recall@1"] == 0.0
    assert report["overall"]["recall@3"] == 0.5
    assert report["overall"]["mrr@10"] == 0.25


def test_agent_task_suite_is_valid():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parent / "eval" / "run_agent_eval.py"
    spec = importlib.util.spec_from_file_location("run_agent_eval", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    suite = module.load_tasks()
    assert module.validate_tasks(suite) == []
    assert sum(t["kind"] == "firmware" for t in suite["tasks"]) >= 15
    summary = module.summarise([
        {"kind": "firmware", "compiled": "passed", "first_build_ok": True, "build_attempts": 1},
        {"kind": "firmware", "compiled": "failed", "build_attempts": 3, "invented_symbols": ["USART1->BRRX"]},
    ])["firmware"]
    assert summary["compile_pass_rate"] == 0.5 and summary["tasks_with_invented_symbols"] == 1
