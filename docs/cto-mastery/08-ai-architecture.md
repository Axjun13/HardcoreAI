# 08 — AI architecture

*Audit date 2026-12-07.*

## 8.1 Provider layer — [llm/core.py](../../backend/llm/core.py)
```mermaid
flowchart LR
  call["llm.complete / llm.stream(provider, messages, mode)"] --> q{"mode == agent?"}
  q -- yes --> quota["free_tier.action_allowance (DB, sync)"]
  q -- no --> route
  quota --> route{provider}
  route -- "cloud alias + GEMINI_API_KEY + HARDCOREAI_LLM!=proxy" --> gem["Direct Gemini (OpenAI-compatible)"]
  route -- "cloud alias" --> gw["POST {HARDCOREAI_PROXY_URL}/api/llm<br/>Bearer = user's Supabase token<br/>SSE response"]
  route -- llamacpp --> lc["POST LLAMACPP_URL/v1/chat/completions"]
  route -- ollama --> ol["POST OLLAMA_URL/v1/chat/completions"]
  gem & gw & lc & ol --> res["CompletionText(str) + usage, model, context_window, quota"]
  res --> rec["db.usage.record_usage (sync, best effort)"]
```
- Cloud aliases `cloud/openrouter/gemini/deepseek/sarvam` all map to **"HardcoreAI Cloud"** — the **server picks the model** by `mode` (`agent`, `research`, …). [VERIFIED client side; server behaviour UNKNOWN]
- Gateway payload: `{mode, messages, projectId?, agentRunId?}`; `agentRunId` is **required** for `mode="agent"` so the proxy can tie a whole run to one quota reservation.
- Retries: up to `CLOUD_MAX_ATTEMPTS=3` on 500/502/503/504 and network errors **only if no text has arrived yet** (prevents duplicated output). Quota metadata arrives in `x-hardcoreai-quota` header.
- `TEMPERATURE=0.1`, `MAX_TOKENS=4096` (Gemini 32768). Local defaults: llama.cpp `prism-bonsai-8b-1bit`, Ollama `qwen2.5-coder:7b`.
- `CompletionText` subclasses `str` so legacy callers treat it as text while new callers read `.usage`.

## 8.2 Agent loop — [agent/parser.py](../../backend/agent/parser.py) `run_phase`
**Protocol (not JSON):** the model must emit
```
THINK: one sentence
CALL tool_name("arg", 3)
```code fence body for wants_body tools```
```
Rationale (from the file docstring): small local models produce C-style calls more reliably than nested JSON and it costs fewer tokens. Optional native function-calling exists for Gemini (`GEMINI_NATIVE_TOOLS=1`, `native_call` + `tool_schemas`).

Loop per step: budget checks (`AGENT_MAX_STEPS`=80, `AGENT_MAX_DURATION_SECONDS`=5400, per-call timeout 300 s, `AGENT_MAX_RETRIES`=4) → context check (estimate tokens; if < 20 % left, **compact**: keep system, last 4 prior messages, original prompt + summary, last 6 step messages; max 2 compactions) → `complete_fn(messages)` → parse → execute tool → append `assistant` raw + `user` `TOOL RESULT: …` → emit SSE.

**Terminal conditions:** model replies without a CALL (final answer), `ask_user` / `propose_plan` / `ConfirmActionException` (pauses the run, waits for the next HTTP request), budget exhausted, context low.

**Human-in-the-loop gates [VERIFIED]:**
- `build` requires either session auto-approve or that the *previous assistant message* asked "Allow the build to run?" and the user answered yes.
- `flash` **always** requires an explicit per-flash "yes"; auto-approve never covers it; the model's `confirmed=true` argument is ignored.
- File writes are **proposals** (`proposal` SSE events with old/new content).

## 8.3 Tools ([agent/tools.py](../../backend/agent/tools.py), `CodingToolbox`)
Inspection: `show_problem`, `list_workbench`, `list_wires`, `component_context`, `describe_component`, `netlist`, `list_files`, `view_file`, `grep_search`, `read_project_config`, `get_board_details`, `list_supported_boards`, `git_log/diff/show`, `read_build_output`, `search_hardware_manuals` (RAG), `search_and_ingest_web`, `detect_connected_board`.
Mutation (in-memory, become proposals): `write_file`, `file_edit` (fuzzy match via `editmatch.py`), `sed_replace`, `create_file`, `delete_file`, `copy_file`, `move_file`, `set_project_config`, `remove_project_config`, `generate_hal`, `install/uninstall_library`, `select_project_board`, `prepare_component_libraries`.
Side effects on real hardware/disk: `build`, `flash`.
Control: `ask_user`, `propose_plan`.

## 8.4 Hallucination / output-validation defences [VERIFIED]
- `write_file` guards: refuse empty body; refuse non-C-looking content for `.c/.h`; refuse shrinking a >400-byte file by >50 % (truncation detection); refuse STM32 HAL markers on non-STM32 boards; refuse `main.c` for Arduino; refuse Arduino idioms for ESP-IDF; auto-append `SysTick_Handler` when `HAL_Init` used.
- Bare code fences are never written (earlier bug documented in code).
- `generate_hal` refuses a board id different from the project target.
- Build-fix loop guard: same error signature twice or 3 failed builds → "STOP" instruction.
- Deterministic pin design (`pin_design.py`) + generated `pins.h` header staged before the model runs, so the model does not invent pin numbers.
- Board facts injected via `build_board_context(device)`.

## 8.5 Context sent to cloud models
`source_safety.filter_project_files` drops `.git/.pio/build/dist/node_modules`, `.env*`, keys/certs, binaries (`.bin/.elf/.hex`), and redacts lines like `WIFI_PASS = …`, `#define API_KEY …`, PEM private keys. A `context_manifest` (included/excluded/redacted) is streamed to the UI. Local providers receive unfiltered files.

## 8.6 Research AI
`services/research.py` (chat + understanding evaluation, max 4 clarification rounds), `component_discovery.py` (LLM proposes candidates → web enrichment → upsert into shared `components`), `board_profiles.extract_requirements_with_model`, `integration_verification.verify_component_online` (web search → fetch datasheet PDF → pypdf text → LLM extraction of pins/voltages/protocols), "condense" produces the hand-off text injected into the agent prompt.

## 8.7 RAG ([rag/service.py](../../backend/rag/service.py))
LlamaIndex `VectorStoreIndex` over Chroma persisted at `data/users/<uid>/chroma`; embeddings by **fastembed** (ONNX, CPU, process-global lazy singleton); `PDFReader`; `SentenceSplitter`; default top-k 3, 3000-token answer budget. Web pages ingested as `web__<slug>.txt`.

## 8.8 AI risks to own
Prompt injection via datasheets/web pages/RAG content flowing into the agent context; LLM-discovered components written into a **shared global catalogue** (one user's injected/hallucinated part becomes everyone's); model-generated `platformio.ini` changes (e.g. `extra_scripts`, `lib_deps` git URLs) execute code at build time; token estimates are `len/4` heuristics.
