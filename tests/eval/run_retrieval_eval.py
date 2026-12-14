"""Retrieval benchmark for HardcoreAI's RAG engine (Phase 0).

Builds a throwaway index from a corpus folder, asks every question in a gold
set, and reports where the first correct page ranks.

    backend/.venv/Scripts/python.exe tests/eval/run_retrieval_eval.py \
        --gold tests/eval/retrieval/stm32f1_gold.json \
        --corpus tests/eval/corpus

    # Check the gold set against the PDFs only (no index, no model):
    ... run_retrieval_eval.py --validate

A question counts as answered at rank r when the r-th retrieved chunk comes
from the expected document and its page is one of the expected pages.

Metrics: recall@1/3/5/10, MRR@10, per question kind (identifier vs concept),
query latency p50/p95, ingest time, index size and peak process memory.
Results are written to tests/eval/results/<label>-<timestamp>.json so runs can
be compared before and after a retrieval change.

The corpus PDFs are vendor documents and are not committed. Each gold set
names its files, their SHA-256 and where to download them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
DEFAULT_GOLD = REPO_ROOT / "tests" / "eval" / "retrieval" / "stm32f1_gold.json"
DEFAULT_CORPUS = REPO_ROOT / "tests" / "eval" / "corpus"
RESULTS_DIR = REPO_ROOT / "tests" / "eval" / "results"
RECALL_KS = (1, 3, 5, 10)


def load_gold(path: Path) -> dict:
    gold = json.loads(path.read_text(encoding="utf-8"))
    ids = [q["id"] for q in gold["questions"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate question ids in gold set.")
    for q in gold["questions"]:
        if q["doc"] not in gold["documents"]:
            raise ValueError(f"{q['id']}: unknown doc {q['doc']!r}")
        if not q["expected_pages"] or not q["must_contain_any"]:
            raise ValueError(f"{q['id']}: expected_pages and must_contain_any are required")
    return gold


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_corpus(gold: dict, corpus: Path) -> dict[str, Path]:
    """Map doc id -> file, failing loudly on missing or different files."""
    paths: dict[str, Path] = {}
    problems: list[str] = []
    for doc_id, doc in gold["documents"].items():
        path = corpus / doc["filename"]
        if not path.is_file():
            problems.append(f"{doc_id}: missing {path} (download from {doc.get('obtain_from', '?')})")
            continue
        if doc.get("sha256") and _sha256(path) != doc["sha256"]:
            problems.append(f"{doc_id}: {path.name} is a different revision (SHA-256 mismatch)")
            continue
        paths[doc_id] = path
    if problems:
        raise FileNotFoundError("\n".join(problems))
    return paths


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").lower()


def validate_gold(gold: dict, corpus_paths: dict[str, Path]) -> list[str]:
    """Return one message per question whose expected pages lack its phrases."""
    from pypdf import PdfReader

    page_text: dict[str, list[str]] = {
        doc_id: [_normalise(p.extract_text() or "") for p in PdfReader(str(path)).pages]
        for doc_id, path in corpus_paths.items()
    }
    errors = []
    for q in gold["questions"]:
        pages = page_text[q["doc"]]
        for page in q["expected_pages"]:
            if not 1 <= page <= len(pages):
                errors.append(f"{q['id']}: page {page} is out of range")
                continue
            if not any(_normalise(phrase) in pages[page - 1] for phrase in q["must_contain_any"]):
                errors.append(f"{q['id']}: page {page} contains none of {q['must_contain_any']}")
    return errors


def peak_memory_mb() -> float | None:
    """Peak resident memory of this process, where the platform reports it."""
    try:
        import psutil  # type: ignore

        info = psutil.Process().memory_info()
        return round(getattr(info, "peak_wset", info.rss) / 2**20, 1)
    except ImportError:
        pass
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PMC()
        counters.cb = ctypes.sizeof(PMC)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        handle = kernel32.GetCurrentProcess()
        if kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return round(counters.PeakWorkingSetSize / 2**20, 1)
        return None
    try:
        import resource

        kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(kb / (2**20 if sys.platform == "darwin" else 2**10), 1)
    except Exception:
        return None


def _dir_size_mb(path: Path) -> float:
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return round(total / 2**20, 2)


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]


def build_service(work: Path):
    """A RAGService over an isolated temp store (the production default model)."""
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from rag import RAGConfig, RAGService

    config = RAGConfig.from_env()
    config.data_dir = work / "documents"
    config.upload_dir = work / "uploads"
    config.db_path = work / "chroma" / "chroma.sqlite3"
    service = RAGService(config=config)
    service._chroma_dir = work / "chroma"
    return service


def retrieve(
    service, question: str, k: int, mode: str = "hybrid", chip_family: str = "", reranker: str = ""
) -> list[dict]:
    """Adapter between the benchmark and the engine under test.

    Returns ranked hits as ``{"filename", "page", "score"}``. ``mode`` is
    ``hybrid`` (vector + keyword, fused) or ``vector`` (the pre-Phase-1
    retriever), so both can be scored on the same index.
    """
    hits = []
    for node in service.retrieve_nodes(question, k, chip_family, mode=mode, reranker=reranker):
        meta = node.node.metadata or {}
        page = meta.get("page_label", meta.get("page_number"))
        try:
            page = int(str(page))
        except (TypeError, ValueError):
            page = None
        hits.append({
            "filename": meta.get("filename", meta.get("file_name")),
            "page": page,
            "score": float(node.score) if node.score is not None else None,
        })
    return hits


def score(gold: dict, results: dict[str, list[dict]]) -> dict:
    def first_hit_rank(q: dict, hits: list[dict]) -> int | None:
        filename = gold["documents"][q["doc"]]["filename"]
        for rank, hit in enumerate(hits, start=1):
            if hit["filename"] == filename and hit["page"] in q["expected_pages"]:
                return rank
        return None

    def summarise(questions: list[dict]) -> dict:
        ranks = [first_hit_rank(q, results[q["id"]]) for q in questions]
        n = len(ranks) or 1
        return {
            "questions": len(ranks),
            **{f"recall@{k}": round(sum(1 for r in ranks if r and r <= k) / n, 3) for k in RECALL_KS},
            "mrr@10": round(sum(1 / r for r in ranks if r and r <= 10) / n, 3),
        }

    per_question = [
        {"id": q["id"], "kind": q["kind"], "rank": first_hit_rank(q, results[q["id"]]),
         "top_pages": [h["page"] for h in results[q["id"]][:5]]}
        for q in gold["questions"]
    ]
    kinds = sorted({q["kind"] for q in gold["questions"]})
    return {
        "overall": summarise(gold["questions"]),
        "by_kind": {kind: summarise([q for q in gold["questions"] if q["kind"] == kind]) for kind in kinds},
        "per_question": per_question,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--k", type=int, default=10, help="chunks retrieved per question")
    parser.add_argument("--label", default=None, help="name for this run (default: the mode)")
    parser.add_argument(
        "--mode", action="append", choices=["hybrid", "vector"],
        help="retrieval mode to score; repeat to compare (default: hybrid and vector)",
    )
    parser.add_argument("--validate", action="store_true", help="only check the gold set against the PDFs")
    parser.add_argument("--embed-model", help="fastembed embedding model (sets RAG_EMBED_MODEL for this run)")
    parser.add_argument(
        "--reranker", action="append",
        help="fastembed cross-encoder to re-score candidates, or 'none'; repeat to compare (default: none)",
    )
    args = parser.parse_args(argv)

    modes = args.mode or ["hybrid", "vector"]
    # Read by the engine at import time, so set before build_service().
    if args.embed_model:
        os.environ["RAG_EMBED_MODEL"] = args.embed_model
    rerankers = ["" if r.lower() == "none" else r for r in (args.reranker or ["none"])]
    gold = load_gold(args.gold)
    corpus_paths = resolve_corpus(gold, args.corpus)
    errors = validate_gold(gold, corpus_paths)
    if errors:
        print("Gold set does not match the corpus:\n  " + "\n  ".join(errors))
        return 1
    print(f"Gold set OK: {len(gold['questions'])} questions match their expected pages.")
    if args.validate:
        return 0

    with tempfile.TemporaryDirectory(prefix="hc-rag-eval-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        service = build_service(work)
        service.stage_documents(corpus_paths.values())

        started = time.perf_counter()
        ingest = service.ingest()
        ingest_seconds = time.perf_counter() - started
        if ingest["returncode"] != 0:
            print(f"Ingest failed: {ingest['stderr']}")
            return 1

        retrieve(service, "warm-up query", 1, modes[0])  # load the model before timing
        _, collection = service._chroma_collection(create=False)
        index_info = {
            "chunks": collection.count(),
            "ingest_seconds": round(ingest_seconds, 1),
            "size_mb": _dir_size_mb(work),
        }
        reports = []
        runs = [(mode, reranker) for mode in modes for reranker in rerankers]
        for mode, reranker in runs:
            if reranker:
                retrieve(service, "warm-up query", 1, mode, reranker=reranker)
            results: dict[str, list[dict]] = {}
            latencies: list[float] = []
            for q in gold["questions"]:
                started = time.perf_counter()
                results[q["id"]] = retrieve(service, q["question"], args.k, mode, reranker=reranker)
                latencies.append((time.perf_counter() - started) * 1000)
            name = mode + (f"+{reranker.split('/')[-1]}" if reranker else "")
            reports.append({
                "label": f"{args.label}-{name}" if args.label and len(runs) > 1 else (args.label or name),
                "mode": name,
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "gold_set": args.gold.name,
                "engine": {
                    "embed_model": os.getenv("RAG_EMBED_MODEL", "BAAI/bge-small-en-v1.5"),
                    "chunk_size": int(os.getenv("RAG_CHUNK_SIZE", "512")),
                    "chunk_overlap": int(os.getenv("RAG_CHUNK_OVERLAP", "64")),
                    "k": args.k,
                    "reranker": reranker or None,
                    "pdf_parser": os.getenv("RAG_PDF_PARSER", "structured"),
                },
                "index": index_info,
                "latency_ms": {
                    "p50": round(statistics.median(latencies), 1),
                    "p95": round(_percentile(latencies, 95), 1),
                },
                "peak_memory_mb": peak_memory_mb(),
                **score(gold, results),
            })

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    print(json.dumps({"index": index_info}, indent=2))
    for report in reports:
        out = RESULTS_DIR / f"{report['label']}-{stamp}.json"
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print()
        print(f"== {report['mode']} ==  latency {report['latency_ms']}  peak memory {report['peak_memory_mb']} MB")
        print(f"overall: {report['overall']}")
        for kind, summary in report["by_kind"].items():
            print(f"{kind}: {summary}")
        missed = [p["id"] for p in report["per_question"] if p["rank"] is None]
        print(f"not found in top {args.k}: {missed or 'none'}")
        print(f"results: {out.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
