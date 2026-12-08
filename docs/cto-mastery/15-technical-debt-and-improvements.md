# 15 — Technical debt & improvement backlog

*Audit date 2026-12-07. Ordered by risk to the business. All items verified in code unless tagged.*

## Architecture
1. **Three sources of truth for files** (DB `code_files`, disk workspace, git) synced imperatively from many call sites. Research state lives only on disk; chat lives in the browser→Supabase; RAG per user on disk relative to CWD.
2. **Deployment model is ambiguous**: local fat backend vs. hosted backend + local hardware agent (`api.ts` comments) vs. direct DB credential (`config.py`). Pick one (see 17).
3. **Two agent endpoints with different semantics**: `/agent/stream` proposes; `/agent/solve` persists directly and is still exported from `api.ts` (`askAgent`).
4. **Library code in the router package**: `hal_codegen.py` (4.3k lines), `arduino_codegen.py`, `espidf_codegen.py` live in `api/routers/` and are imported by `agent/`.
5. **Two schema systems** (SQL migrations + startup DDL) that can drift.
6. Legacy wiring/workbench concepts (`WiringToolbox`, `project_components`, `/generate`, `services/firmware.py`, `services/workbench.py`) still compiled and partly wired into prompts.

## Code health
7. Orphaned frontend: `ResearchPanel.svelte` (2.5k lines), `LibraryManager.svelte`, `Loader.svelte`, empty `react.svg`, `legacy/App.legacy.svelte.txt`.
8. Junk: `backend/api - Shortcut.lnk`, `backend/package.json` (npm `httpx`), empty `backend/README.md`.
9. `requirements.txt` drifted from `pyproject.toml`/`uv.lock`.
10. Ports/doc drift: README 32018 vs code 62018; comments mention 62017; `chat-first-ui-mapping.md` lists `/api/debug/*` but routes are `/api/projects/{id}/debug/*`.
11. `GitManager` fallback path `data/workspaces` is **CWD-relative** while `services/hardware.WORKSPACES_DIR` is `backend/data/workspaces` (absolute) — agree only when CWD = `backend/`.
12. Mixed indentation in `solver.run_agent_phase` (2- and 4-space blocks), `print()` logging, `print("RUN() STARTED")` debug line in `agent_stream`.
13. Dead stubs `run_wiring_phase`/`run_coding_phase` raise `NotImplementedError`.
14. Frontend god objects: `store.ts` 2.6k lines, `sendAiMessage` ≈400 lines.

## Quality gates
15. No CI tests (414 passing tests that nobody runs automatically), no frontend tests, no lint/format config, no type-checking of Python (mypy/pyright).
16. Large uncommitted working tree at audit time — risk of loss and of reviewing the wrong revision.

## Product gaps (not debt, but often mistaken for features)
Serial monitor, simulation, flash rollback/verify, multi-probe selection, per-project RAG.

See [13](13-security-audit.md) and [14](14-performance-and-scalability.md) for security and performance items.
