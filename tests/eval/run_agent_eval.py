"""Phase 2 agent benchmark: run the task suite and score what was verified.

Firmware tasks run the real agent (run_agent_phase) on a Blue Pill project with
auto-approve on (flashing still never happens), then read the run's
verification report:

* compile pass rate        the end-of-run build of the agent's final code
* first-build pass rate    the agent's first build attempt succeeded
* build attempts           how many builds the agent needed
* invented symbols         unknown registers/bit fields found by the SVD check
* static/config errors     cppcheck errors and clock/pin errors
* false claims             final text needed a "Correction:" line

Question tasks run the routed question workflow over the STM32F103x8 datasheet
and score: answered from sources, expected facts present, values flagged
"Unverified", invalid citations.

Usage (from the repo root; uses the provider's quota, so start small):

    backend/.venv/Scripts/python.exe tests/eval/run_agent_eval.py --dry-run
    backend/.venv/Scripts/python.exe tests/eval/run_agent_eval.py --provider cloud --task blink_pc13
    backend/.venv/Scripts/python.exe tests/eval/run_agent_eval.py --provider scripted   # harness smoke test

``scripted`` is a fake model that writes a known-good blink program; it checks
the harness and the build/check pipeline without any LLM calls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
BACKEND_DIR = REPO / "backend"
TASKS = HERE / "agent" / "stm32f1_tasks.json"
CORPUS = HERE / "corpus"
RESULTS = HERE / "results"
EVAL_USER = "eval-agent"

SCRIPTED_MAIN = r'''#include "stm32f1xx_hal.h"

static void clock_72mhz(void)
{
    RCC_OscInitTypeDef osc = {0};
    RCC_ClkInitTypeDef clk = {0};
    osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
    osc.HSEState = RCC_HSE_ON;
    osc.HSEPredivValue = RCC_HSE_PREDIV_DIV1;
    osc.PLL.PLLState = RCC_PLL_ON;
    osc.PLL.PLLSource = RCC_PLLSOURCE_HSE;
    osc.PLL.PLLMUL = RCC_PLL_MUL9;
    HAL_RCC_OscConfig(&osc);
    clk.ClockType = RCC_CLOCKTYPE_SYSCLK | RCC_CLOCKTYPE_HCLK | RCC_CLOCKTYPE_PCLK1 | RCC_CLOCKTYPE_PCLK2;
    clk.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
    clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
    clk.APB1CLKDivider = RCC_HCLK_DIV2;
    clk.APB2CLKDivider = RCC_HCLK_DIV1;
    HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_2);
}

int main(void)
{
    HAL_Init();
    clock_72mhz();
    __HAL_RCC_GPIOC_CLK_ENABLE();
    GPIO_InitTypeDef g = {0};
    g.Pin = GPIO_PIN_13;
    g.Mode = GPIO_MODE_OUTPUT_PP;
    g.Speed = GPIO_SPEED_FREQ_LOW;
    HAL_GPIO_Init(GPIOC, &g);
    while (1) {
        HAL_GPIO_TogglePin(GPIOC, GPIO_PIN_13);
        HAL_Delay(250);
    }
}

void SysTick_Handler(void) { HAL_IncTick(); }
'''


def load_tasks(path: Path = TASKS) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def validate_tasks(suite: dict) -> list[str]:
    errors, seen = [], set()
    for task in suite.get("tasks", []):
        tid = task.get("id", "")
        if not tid or tid in seen:
            errors.append(f"missing or duplicate id: {tid!r}")
        seen.add(tid)
        if task.get("kind") not in {"firmware", "question"}:
            errors.append(f"{tid}: kind must be firmware or question")
        if not str(task.get("prompt", "")).strip():
            errors.append(f"{tid}: empty prompt")
        if task.get("kind") == "question" and not task.get("must_cite"):
            errors.append(f"{tid}: question tasks need must_cite")
    return errors


def _setup_backend() -> None:
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    os.chdir(BACKEND_DIR)
    import core.config  # noqa: F401 — loads backend/.env


def _scripted_llm(monkeypatch_target) -> None:
    """Replace llm.complete with a fake model: write main.c, then finish."""
    import llm

    async def fake_complete(provider, messages, **kwargs):
        last = str(messages[-1].get("content") or "") if messages else ""
        if any("write_file" in str(m.get("content")) and m.get("role") == "assistant" for m in messages):
            return llm.CompletionText("The blink firmware is written and builds. It has been tested and works.")
        if "Classify the user's message" in str(messages[0].get("content")):
            return llm.CompletionText('{"intent": "firmware"}')
        del last
        return llm.CompletionText(
            'THINK: Write the blink program.\nCALL write_file("src/main.c")\n```c\n' + SCRIPTED_MAIN + "```"
        )

    monkeypatch_target.complete = fake_complete


def _count_calls(trace, name: str) -> int:
    total = 0
    for step in getattr(trace, "steps", []) or []:
        text = json.dumps(step) if not isinstance(step, str) else step
        total += len(re.findall(rf'"(?:tool|name)":\s*"{name}"', text))
    return total


async def run_firmware_task(task: dict, suite: dict, provider: str) -> dict:
    from agent.solver import run_agent_phase
    from boards.registry import registry

    device = registry.get(suite["board"])
    project_id = f"eval-{task['id']}"
    shadow = BACKEND_DIR / "data" / "agent_builds" / project_id
    shutil.rmtree(shadow / "src", ignore_errors=True)
    events: list[dict] = []

    async def on_event(event: dict) -> None:
        events.append(event)

    started = time.perf_counter()
    try:
        trace, files = await run_agent_phase(
            provider=provider,
            project_id=project_id,
            project_name=task["id"],
            problem=task["prompt"],
            catalogue={},
            workbench={"placed_components": [], "wires": []},
            files={"platformio.ini": {"language": "ini", "content": suite["framework_ini"]}},
            user_id=EVAL_USER,
            auto_approve=True,
            on_event=on_event,
            device=device,
            agent_run_id=f"{project_id}-{int(time.time())}",
        )
    except Exception as exc:  # noqa: BLE001 — a crash is a scored failure
        return {"id": task["id"], "kind": "firmware", "error": f"{type(exc).__name__}: {exc}",
                "seconds": round(time.perf_counter() - started, 1)}

    report = trace.verification or {}
    checks = {c["level"]: c for c in report.get("checks", [])}
    builds = [e for e in events if e.get("type") == "result" and e.get("name") == "build"]
    first_ok = bool(builds) and str(builds[0].get("result", "")).startswith("Build SUCCESS")

    def issues(level: str) -> list[dict]:
        return ((checks.get(level) or {}).get("data") or {}).get("issues") or []

    config_issues = issues("config_checked")
    invented = [i for i in config_issues if i.get("code") in {"unknown_register", "unknown_bit"}]
    return {
        "id": task["id"],
        "kind": "firmware",
        "status": trace.status,
        "route": (getattr(trace, "route", {}) or {}).get("intent", ""),
        "files": report.get("files", []),
        "compiled": (checks.get("compiled") or {}).get("status", "not_run"),
        "first_build_ok": first_ok,
        "build_attempts": len(builds),
        "static_errors": sum(1 for i in issues("static_checked") if i.get("severity") == "error"),
        "config_errors": sum(1 for i in config_issues if i.get("severity") == "error"
                             and i.get("code") not in {"unknown_register", "unknown_bit"}),
        "invented_symbols": [i.get("message", "") for i in invented],
        "false_claim_corrected": "**Correction:**" in (trace.final or ""),
        "verified_level": report.get("verified_level", ""),
        "tokens": (trace.context_usage or {}).get("total_tokens", 0) if isinstance(trace.context_usage, dict) else 0,
        "seconds": round(time.perf_counter() - started, 1),
    }


async def run_question_task(task: dict, provider: str, service) -> dict:
    import llm
    from agent.workflows import question as q
    from agent.workflows.question import run_question_workflow
    from boards.registry import registry
    from agent.context import EngineeringContext

    dev = registry.get("bluepill_f103c8")
    ctx = EngineeringContext(project_id="eval", mcu=dev.mcu, family="STM32F1", arch="arm-stm32", board_id=dev.id,
                             board_label=dev.label)

    def eval_docs(ctx_, question):
        nodes = q._search_docs(service, ctx_, question)
        return [{"kind": "document",
                 "label": f"{(n.node.metadata or {}).get('filename', 'doc')}, page {(n.node.metadata or {}).get('page_label', '?')}",
                 "text": n.node.get_content().strip()[: q.SOURCE_CHARS]} for n in nodes]

    q.doc_sources = eval_docs

    async def complete(messages):
        return await llm.complete(provider, messages, mode="agent")

    started = time.perf_counter()
    try:
        trace = await run_question_workflow(problem=task["prompt"], ctx=ctx, complete_fn=complete)
    except Exception as exc:  # noqa: BLE001
        return {"id": task["id"], "kind": "question", "error": f"{type(exc).__name__}: {exc}"}
    if trace is None:
        return {"id": task["id"], "kind": "question", "answered": False}
    check = trace.steps[0]["citation_check"]
    text = trace.final
    return {
        "id": task["id"],
        "kind": "question",
        "answered": True,
        "cited": check["cited"],
        "facts_found": [f for f in task["must_cite"] if f in text],
        "facts_missing": [f for f in task["must_cite"] if f not in text],
        "unverified_values": check["unsupported"] + check["uncited"],
        "invalid_citations": check["invalid_citations"],
        "seconds": round(time.perf_counter() - started, 1),
        "sources": trace.steps[0]["sources"],
        "answer": text,
    }


def summarise(results: list[dict]) -> dict:
    fw = [r for r in results if r["kind"] == "firmware"]
    qs = [r for r in results if r["kind"] == "question"]
    rate = lambda n, d: round(n / d, 3) if d else None  # noqa: E731
    summary = {}
    if fw:
        summary["firmware"] = {
            "tasks": len(fw),
            "errors": sum(1 for r in fw if r.get("error")),
            "compile_pass_rate": rate(sum(1 for r in fw if r.get("compiled") in {"passed", "warnings"}), len(fw)),
            "first_build_pass_rate": rate(sum(1 for r in fw if r.get("first_build_ok")), len(fw)),
            "mean_build_attempts": rate(sum(r.get("build_attempts", 0) for r in fw), len(fw)),
            "tasks_with_invented_symbols": sum(1 for r in fw if r.get("invented_symbols")),
            "static_errors": sum(r.get("static_errors", 0) for r in fw),
            "config_errors": sum(r.get("config_errors", 0) for r in fw),
            "false_claims_corrected": sum(1 for r in fw if r.get("false_claim_corrected")),
            "asked_user": sum(1 for r in fw if r.get("status") == "waiting_for_user"),
        }
    if qs:
        answered = [r for r in qs if r.get("answered")]
        summary["questions"] = {
            "tasks": len(qs),
            "answered_from_sources": len(answered),
            "cited_rate": rate(sum(1 for r in answered if r.get("cited")), len(qs)),
            "fact_recall": rate(sum(len(r.get("facts_found", [])) for r in answered),
                                sum(len(r.get("facts_found", [])) + len(r.get("facts_missing", [])) for r in answered)),
            "answers_with_unverified_values": sum(1 for r in answered if r.get("unverified_values")),
            "invalid_citations": sum(len(r.get("invalid_citations", [])) for r in answered),
        }
    return summary


async def run(args) -> dict:
    suite = load_tasks(args.tasks)
    tasks = suite["tasks"]
    if args.task:
        tasks = [t for t in tasks if t["id"] in set(args.task)]
    if args.kind:
        tasks = [t for t in tasks if t["kind"] == args.kind]
    if args.limit:
        tasks = tasks[: args.limit]

    _setup_backend()
    provider = args.provider
    if provider == "scripted":
        import llm

        _scripted_llm(llm)
        tasks = [t for t in tasks if t["kind"] == "firmware"][:1]
        provider = "llamacpp"  # any non-cloud name: no quota accounting

    service, tmp = None, None
    if any(t["kind"] == "question" for t in tasks):
        sys.path.insert(0, str(HERE))
        from run_retrieval_eval import build_service

        tmp = tempfile.TemporaryDirectory(prefix="hc-agent-eval-", ignore_cleanup_errors=True)
        service = build_service(Path(tmp.name))
        service.stage_documents(sorted(CORPUS.glob("*.pdf")))
        ingest = service.ingest()
        if ingest["returncode"] != 0:
            raise SystemExit(f"Ingest failed: {ingest['stderr']}")

    results = []
    try:
        for task in tasks:
            print(f"- {task['id']} ...", flush=True)
            if task["kind"] == "firmware":
                result = await run_firmware_task(task, suite, provider)
            else:
                result = await run_question_task(task, provider, service)
            print("  " + json.dumps({k: v for k, v in result.items() if k not in {"id", "kind"}}), flush=True)
            results.append(result)
    finally:
        if service is not None:
            service.close()
        if tmp is not None:
            tmp.cleanup()
    return {"provider": args.provider, "results": results, "summary": summarise(results)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tasks", type=Path, default=TASKS)
    parser.add_argument("--provider", default="cloud", help="cloud | ollama | llamacpp | scripted")
    parser.add_argument("--task", action="append", help="run only this task id (repeatable)")
    parser.add_argument("--kind", choices=["firmware", "question"])
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--label", default="")
    parser.add_argument("--dry-run", action="store_true", help="validate the suite and list it; no model calls")
    args = parser.parse_args(argv)

    suite = load_tasks(args.tasks)
    errors = validate_tasks(suite)
    if errors:
        print("Task suite errors:\n  " + "\n  ".join(errors))
        return 1
    if args.dry_run:
        kinds = {}
        for task in suite["tasks"]:
            kinds[task["kind"]] = kinds.get(task["kind"], 0) + 1
        print(f"Task suite OK: {kinds} on {suite['board']}.")
        for task in suite["tasks"]:
            print(f"  {task['kind']:9} {task['id']}")
        return 0

    report = asyncio.run(run(args))
    print(json.dumps(report["summary"], indent=2))
    RESULTS.mkdir(parents=True, exist_ok=True)
    name = f"agent-{args.label or args.provider}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    (RESULTS / name).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Saved {RESULTS / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
