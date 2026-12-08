# 01 — Complete repository map

*Audit date 2026-12-07. Status legend: **Active** (reachable at runtime), **Conditional** (only under a config/flag), **Library** (imported, not a route), **Test-only**, **Orphaned** (no runtime reference found), **Junk** (no purpose found). "U" = untracked (not yet committed) at audit time.*

## Top level

| Path | What it is | Status |
|---|---|---|
| `backend/` | FastAPI app (Python 3.12) | Active |
| `frontend/` | Svelte 5 + Vite SPA | Active |
| `supabase/` | `config.toml` (local Supabase CLI, Postgres 17) + 15 SQL migrations | Active (schema source) |
| `tests/` | 25 pytest files, repo-level contract suite | Active |
| `scripts/` | Node launchers: `dev.mjs`, `build.mjs`, `run-build.mjs`, `release.mjs`, `fetch-tools.mjs` | Active |
| `.github/workflows/release.yml` | Tag-triggered release packaging → GitHub Release | Active |
| `docs/` | `cloud-integration-checklist.md`, `chat-first-ui-mapping.md` (U), this folder | Docs |
| `package.json` (root) | Only `supabase` CLI devDependency | Tooling |
| `pytest.ini` | `pythonpath = . backend`, `testpaths = tests` | Tooling |
| `.agents/`, `.uv-cache/`, `.pytest_cache/`, `node_modules/` | Local tool state | Generated — ignore |

## backend/

| Path | Responsibility | Key symbols | Status |
|---|---|---|---|
| `main.py` | App wiring: FastAPI app, CORS, 18 routers, SPA static serving | `app`, `serve_frontend` | Active |
| `__init__.py` | Adds `backend/` to `sys.path` for tests | — | Test support |
| `core/config.py` | Loads `backend/.env`, **fails at import if `DATABASE_URL` missing** | `DATABASE_URL`, `now_utc` | Active |
| `core/security.py` | Supabase token verification, admin gate, per-request `ContextVar`s | `get_current_user`, `get_current_user_id`, `get_current_admin`, `set_cloud_request_context` | Active |
| `db/session.py` | SQLAlchemy engine; `db_session(user_id)` sets `ROLE authenticated` + JWT `sub` for RLS | `engine`, `db_session` | Active |
| `db/models.py` | SQLModel tables: components, pins, projects, project_components, project_connections, code_files, conversations, ai_usage | `ProjectRow`, `CodeFileRow`, … | Active |
| `db/migrations.py` | FastAPI `lifespan`: idempotent DDL run at **every startup** | `lifespan` | Active |
| `db/usage.py` | Best-effort AI token usage insert | `record_usage` | Active |
| `schemas/__init__.py` | Pydantic request/response models | `AgentRequest`, `WorkbenchState`, `BuildResult`, … | Active |
| `llm/core.py` | Provider router: cloud proxy, optional direct Gemini, llama.cpp, Ollama; quota precheck; usage record | `complete`, `stream`, `PROVIDERS`, `CompletionText`, `LLMError` | Active |
| `agent/parser.py` | THINK/CALL protocol parser, `@tool` registry, the agent loop `run_phase`, context compaction | `run_phase`, `parse_call`, `tool`, `AgentTrace` | Active |
| `agent/solver.py` | Builds system/user prompts, safety-filters files, runs one agent phase | `run_agent_phase`, `_AGENT_SYSTEM` | Active |
| `agent/tools.py` | All agent tools (`Toolbox`, `WiringToolbox`, `CodingToolbox`) | `write_file`, `file_edit`, `build`, `flash`, `generate_hal`, … | Active (`WiringToolbox` is legacy, unused by solver) |
| `agent/editmatch.py` | Fuzzy search/replace matching for `file_edit` | — | Library |
| `agent/board_context.py` | Renders board facts block for prompts | `build_board_context`, `get_device_for_project` | Active |
| `agent/git_manager.py` | Shells out to `git`; DB↔disk sync | `GitManager.sync_db_to_disk`, `sync_disk_to_db`, `commit_changes` | Active |
| `api/routers/*.py` | HTTP routes — see [06-api-reference](06-api-reference.md) | — | Active |
| `api/routers/hal_codegen.py` | 4,306-line **template generator** for STM32 HAL (not a router) | `generate_hal_files`, `SUPPORTED_FAMILIES` | Library (misplaced) |
| `api/routers/arduino_codegen.py`, `espidf_codegen.py` | Arduino / ESP-IDF scaffolding (not routers) | `generate_arduino_files`, `generate_espidf_files` | Library (misplaced) |
| `api/routers/board_context.py` | `importlib` shim re-exporting `agent/board_context.py`; never mounted | — | **Test-only** (used by `test_stm32_family_coverage.py`) |
| `api - Shortcut.lnk` | Windows shortcut committed by accident | — | **Junk** |
| `boards/registry.py` | Board registry: curated `_SEED` → imported cache (`data/boards_cache.json`) → custom boards | `registry`, `Device` lookup | Active |
| `boards/device.py` | `Device` pydantic model (MCU, arch, upload/debug tooling, pinout) | `Device`, `uses_arduino_framework` | Active |
| `boards/pio_importer.py` | Imports board metadata via `pio boards --json-output` | `import_boards` | Active (on refresh) |
| `boards/detector.py`, `usb_ids.py` | USB VID/PID + workspace-based board candidates | `detect_from_workspace` | Active |
| `boards/family_map.py`, `stm32_part.py`, `stm32_metadata.py`, `pinout.py`, `catalog.py`, `catalog/priority.json`, `device_manager.py` | Family derivation, package pin counts, STM32 XML metadata import, pinouts, catalog ordering | — | Active |
| `services/hardware.py` | PlatformIO provisioning, `platformio.ini` templates, build/flash, detection (OpenOCD probe, esptool, avrdude, VID/PID) | `ensure_platformio`, `build_project_stream`, `flash_project`, `auto_detect_board`, `workspace_dir` | Active |
| `services/debug.py` | OpenOCD + `arm-none-eabi-gdb --interpreter=mi2` session manager | `DebugSession` | Active |
| `services/research.py` | Research state (JSON file on disk), prompts, markdown renderers | `load_research_state`, `stream_research_response` | Active |
| `services/integration_verification.py` | Phase-3 datasheet verification (web search + PDF text + LLM) | `verify_component_online` | Active |
| `services/component_discovery.py` | LLM-proposed parts + web enrichment → upsert into `components` | `propose_component_candidates` | Active |
| `services/component_resolution.py` | Selected parts → libraries/pins context; can install libs | `resolve_component_context` | Active |
| `services/board_selection.py` (M), `board_profiles.py` (U) | Requirements → board ranking | `select_board_for_plan`, `fit_score` | Active |
| `services/pin_design.py` (U), `pin_setup.py` (U) | Deterministic pin allocation, design checks, `pins.h` header | `design_pin_assignments`, `check_design`, `render_pin_header` | Active |
| `services/build_diagnostics.py` (U) | GCC/linker output parser + summary for the agent | `parse_build_output`, `summarize_build` | Active |
| `services/free_tier.py` (U) | Project limit, daily 500k-token Action allowance, product events | `action_allowance`, `record_event` | Active |
| `services/source_safety.py` | Excludes/redacts secrets before cloud LLM sees files | `filter_project_files` | Active |
| `services/library_service.py` | Curated library registry + `lib_deps` edits | `install_library` | Active |
| `services/projects.py`, `workbench.py`, `catalogue.py`, `firmware.py`, `workspace_search.py` | Project helpers, legacy wiring canvas state, component catalogue, legacy netlist→code generator, grep search | — | Active (workbench/firmware are legacy paths) |
| `rag/service.py`, `rag/web_search.py` | LlamaIndex + Chroma + fastembed RAG; cloud/DDG search | `RAGService`, `search_web` | Active |
| `rag/corpus/rm0090.pdf` | STM32F4 reference manual (tracked binary) | — | Data |
| `scripts/clear_research_targets.py`, `patch_dist_remove_bluepill.py` | One-off maintenance | — | Manual tools |
| `data/` (gitignored) | `penv/` (PlatformIO venv), `workspaces/<id>/`, `users/<uid>/` (RAG), board caches | — | Runtime state |
| `vendor/` | Vendored OpenOCD (fetched by `fetch-tools.mjs`) | — | Conditional |
| `pyproject.toml` + `uv.lock` | **Authoritative** Python deps | — | Active |
| `requirements.txt` | Stale subset (RAG deps commented out, `ddgs` missing) | — | Drifted |
| `package.json` / `package-lock.json` | npm `httpx` package — no JS in backend uses it | — | **Junk** |
| `renesas_boards.json` | Single-line board data | — | Data |
| `README.md` | Empty | — | — |

## frontend/

| Path | Responsibility | Status |
|---|---|---|
| `index.html`, `src/main.ts` | Boot: Monaco workers, `await initializeAuth()`, `mount(App)` | Active |
| `src/App.svelte` (652 lines) | Shell: auth screen, nav rail, chat/editor/configurator/knowledge views, modals | Active |
| `src/store.ts` (2,634) | Single `workspaceStore` writable + `actions` object (~100 actions) — almost all app logic | Active |
| `src/api.ts` (1,385) | Typed-ish HTTP/SSE client for every backend route; Supabase direct for conversations | Active |
| `src/auth.ts` | Supabase client, OAuth, token refresh, `authenticatedFetch` | Active |
| `src/lib/research.ts` (U) | Research-mode state machine (moved from `ResearchPanel.svelte`) | Active |
| `src/lib/workflow.ts`, `markdown.ts`, `views.ts` (U) | Workflow gates, markdown renderer, view types | Active |
| `src/gitGraph.ts` | Git log graph layout | Active (store) |
| `src/components/chat/*` (U) | `ChatWorkspace`, `MessageView`, cards (Build, Flash, Files, Components, ResearchStage), `WorkflowSidebar` | Active |
| `src/components/editor/*` (U) | `EditorWorkspace`, `CodeEditor` (Monaco), `FileTree`, `BottomPanel`, `DebugPanel`, `CopilotPane` | Active |
| `src/components/shell/*` (U), `hardware/TargetSettings.svelte` (U) | Nav rail, board picker, projects page, account menu, target settings | Active |
| `src/components/EmbeddedConfigurator.svelte` + `.css` | Pinout/peripheral configurator → `/api/generate-hal` | Active |
| `RagUploadPanel`, `AdminPanel`, `Onboarding`, `ReadmeModal`, `ProjectLimitModal`, `ActionModeLimitModal` | Panels/modals | Active |
| `ResearchPanel.svelte` (2,457), `LibraryManager.svelte` (1,255), `Loader.svelte` | **Not mounted anywhere** after the chat-first refactor | **Orphaned** |
| `src/assets/react.svg` | Empty file from a React template | Junk |
| `src/App.css` (4,929), `src/styles/hc.css` (U) | Global styles (old + new design system) | Active |
| `legacy/App.legacy.svelte.txt` (U) | Previous IDE-layout App kept as text | Reference only |
| `vite.config.ts` | Dev server 127.0.0.1:32016, proxy `/api` → 62018 | Active |

## tests/ (414 tests, all passing at audit)

Contract/characterisation tests for agent parsing & tools (`test_agent_contract.py`, 774 lines), LLM provider config, research flow, board selection/catalog/detection, STM32/ESP/Arduino support, pin design/setup, build diagnostics, source safety, RAG contract, component discovery/resolution/image proxy, datasheet verification, free-tier checkpoint, git manager, workspace-dir safety. **No frontend tests exist. No CI job runs the tests** (the only workflow is release packaging).
