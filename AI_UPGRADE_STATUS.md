# AI Upgrade Status — the four phases

Audit of the code as it is, 2026-12-14. Numbers come from the stored result files in
`tests/eval/results/` and the test suite; nothing here is estimated.

Legend: **Done** = implemented and covered by automated tests · **Measured** = a benchmark run
exists · **Partial** · **Not started**

## Phase 1 — RAG and knowledge infrastructure

| Feature | Status | Where | Evidence |
|---|---|---|---|
| Hybrid retrieval (vector + BM25) | Done, Measured | `rag/hybrid.py`, `rag/lexical.py` | `tests/test_rag_hybrid.py`; recall@5 0.611 → 0.972 on 36 STM32F1 questions |
| Reciprocal Rank Fusion | Done | `rag/hybrid.py` | `tests/test_rag_hybrid.py` |
| Embedding model benchmark | Measured | `tests/eval/run_retrieval_eval.py` | bge-small (default) hybrid recall@5 0.972; bge-base 0.889; arctic-embed-s 0.833 |
| Reranker integration + benchmark | Done, Measured, **off by default** | `rag/service.py` (`RAG_RERANKER`) | jina-tiny: MRR 0.791 (vs 0.781 without), +1.9 GB peak memory; MiniLM: recall@5 1.0 but MRR 0.719. Kept opt-in: gain too small for the memory |
| PDF table preservation / structure | Done | `rag/pdf_structure.py` | `tests/test_rag_pdf_structure.py` |
| MCU-aware metadata filtering | Done | `rag/metadata.py`, `rag/service.py` | `tests/test_rag_scopes.py` |
| Global vs project RAG separation | Done | `rag/service.py` scopes | `tests/test_rag_scopes.py` |
| Knowledge packs (per family) | Partial | `rag/packs.py`, `rag/pack_sources.json` | 30 pack recipes, 1,032 boards mapped; only the STM32F1 pack is built; 8 Microchip/Nordic PDFs need manual download; **pack hosting for customers not decided** |

## Phase 2 — engineering intelligence and verification

| Feature | Status | Where | Evidence |
|---|---|---|---|
| Task routing (question / firmware / debug …) | Done | `agent/router.py` | `tests/test_router_workflows.py` |
| Cited datasheet answers | Done | `agent/workflows/question.py` | live run: cited rate 1.0, fact recall 1.0 (1 question — a small sample) |
| Firmware verification ledger (compiled / static / config / simulated) | Done | `agent/verification.py`, `agent/tools.py` | `tests/test_agent_contract.py` |
| Static analysis (cppcheck) | Done | `services/static_analysis.py` | tests |
| Config checks: clock tree, pins, serial ports, peripherals | Done, all families | `services/config_checks.py`, `services/pin_rules.py`, `boards/families.py` | `tests/test_board_families.py`, `tests/test_sim_extensions.py`; clock rules 1,154 boards, pin rules 1,021 |
| Register checks (SVD / avr-libc) | Done | `boards/svd.py`, `boards/avr_regs.py`, `boards/registers.py` | 1,027 boards |
| Simulation | Done | `services/simulation.py`, `services/sim/` | Renode, generated Cortex-M model, built-in AVR simulator, QEMU AVR, Espressif QEMU; 910 boards; live-verified on STM32F4/L4 and ATmega328P/32U4/2560 |
| Simulation debugger (GDB) | Done (ESP32 path untested) | `services/debug_probe.py`, `services/sim/avr_gdb.py`, `services/debug.py` | live on STM32L4 and ATmega328P; the IDE's Debug button now runs AVR boards without on-chip debug (Uno, Nano, Mega…) in this simulator, verified in the UI and by `tests/test_debug_session.py` (BUG-031…036); ESP32 needs Espressif QEMU + GDB (download not approved) |
| Hardware debugger / serial expect | Done, **not hardware-verified** | `services/debug_probe.py`, `services/serial_expect.py` | unit tests only — no board was connected |

## Phase 3 — domain dataset and model fine-tuning

| Item | Status | Notes |
|---|---|---|
| Evaluation datasets | Done | `tests/eval/retrieval/stm32f1_gold.json` (36 Q), `stm32f1_pin_questions.json`, `tests/eval/agent/stm32f1_tasks.json`; STM32F1 only |
| Training dataset preparation | **Not started** | no code that builds training examples |
| Fine-tuning pipeline (LoRA/SFT) | **Not started** | no training code; needs GPU and ~GBs of downloads (torch, transformers) — not approved |
| Trained / evaluated / deployed model | **No** | no model has been trained. The product uses hosted models (via the proxy) or local llama.cpp / Ollama |
| Full agent benchmark (old vs new agent) | Not run | user declined the live Gemini benchmark (~250 requests) |

Phase 3 was deliberately deferred: it depended on the full benchmark. It is **not a v1.0 release
requirement** — the assistant works without a custom model — and is listed in `DEVELOPMENT_ROADMAP.md`.

## Phase 4 — autonomous embedded engineering agent

| Feature | Status | Where | Evidence |
|---|---|---|---|
| Tool-using agent loop (read/write files, build, checks, simulate, debug) | Done | `agent/solver.py`, `agent/tools.py`, `agent/parser.py` | `tests/test_agent_contract.py`; scripted run: compile pass 1.0 on first build, 0 invented symbols |
| Code index / search over the project | Done | `agent/code_index.py`, `agent/code_search.py` | tests |
| Project memory | Done | `agent/memory.py`, `ProjectMemoryPanel.svelte` | `tests/test_project_memory.py` |
| Context budgeting | Done | `agent/context.py` | tests |
| "Code block ignored" retry fix | Done | `agent/parser.py` `code_block_intent` | tests |
| Edits need user approval (shadow workspace) | Done | `services/hardware.py` `prepare_shadow_workspace` | tests |

## Fixed during this audit
- Nothing in Phases 1, 2 or 4 was found broken; the latest additions (all-board simulation, pin rules, AVR debugger) are listed in `BUG_TRACKER.md` / `TEST_REPORT.md`.

## Open items
1. Phase 3 training pipeline and model — not started (needs GPU + downloads).
2. Knowledge-pack hosting for customers — decision needed.
3. Evaluation sets cover STM32F1 only; other families have no gold set yet.
4. Hardware-dependent features have unit tests only.
