# 16 — File-by-file reference & coverage checklist

*Audit date 2026-12-07. This file is the **no-file-skipped checklist**. Each file gets: one-line purpose now (see [01](01-complete-repository-map.md)), and a full deep dive (identity, structure, internal working per function, dependencies, significance, CTO questions) when its module is taught. Tick boxes move as we go.*

Legend: ☐ not yet taught · ◐ summary only · ☑ deep dive done (link)

## Backend — core & data
- ◐ `backend/main.py` — app wiring
- ◐ `backend/core/config.py` — env + DATABASE_URL gate
- ◐ `backend/core/security.py` — auth, ContextVars, admin
- ◐ `backend/db/session.py` — engine, RLS session
- ◐ `backend/db/models.py` — tables
- ◐ `backend/db/migrations.py` — startup DDL
- ◐ `backend/db/usage.py` — usage persistence
- ◐ `backend/schemas/__init__.py` — Pydantic schemas

## Backend — AI
- ◐ `backend/llm/core.py` · ◐ `backend/llm/__init__.py`
- ◐ `backend/agent/parser.py` · ◐ `solver.py` · ◐ `tools.py` · ☐ `editmatch.py` · ◐ `board_context.py` · ◐ `git_manager.py` · ☐ `__init__.py`
- ◐ `backend/rag/service.py` · ◐ `rag/web_search.py`

## Backend — routers (18 mounted + 4 non-router modules)
- ◐ agent · ◐ projects · ◐ files · ◐ research · ◐ hardware · ◐ debug · ◐ boards · ◐ components · ◐ libraries · ☐ library_search · ◐ git · ◐ rag · ◐ hal_generate · ◐ search · ◐ workbench · ◐ health · ◐ admin · ◐ profile
- ☐ `hal_codegen.py` (4,306 lines — split into sections: family tables, clock trees, per-peripheral templates, `generate_hal_files`) · ☐ `arduino_codegen.py` · ☐ `espidf_codegen.py` · ◐ `board_context.py` (shim)

## Backend — services
- ◐ hardware · ◐ debug · ◐ research · ◐ integration_verification · ◐ component_discovery · ☐ component_resolution · ◐ board_selection · ☐ board_profiles · ◐ pin_design · ◐ pin_setup · ◐ build_diagnostics · ◐ free_tier · ◐ source_safety · ☐ library_service · ☐ projects · ☐ workbench · ☐ catalogue · ◐ firmware · ☐ workspace_search

## Backend — boards
- ◐ registry · ◐ device · ☐ pio_importer · ☐ detector · ☐ usb_ids · ☐ family_map · ☐ stm32_part · ☐ stm32_metadata · ☐ pinout · ☐ catalog (+ `catalog/priority.json`) · ☐ device_manager

## Backend — misc
- ☐ `scripts/clear_research_targets.py` · ☐ `scripts/patch_dist_remove_bluepill.py` · ◐ `pyproject.toml` / `uv.lock` / `requirements.txt` · ◐ `vendor/README.md`

## Frontend
- ◐ `index.html` · ◐ `main.ts` · ◐ `auth.ts` · ◐ `api.ts` · ◐ `store.ts` · ◐ `App.svelte` · ☐ `gitGraph.ts` · ☐ `lib/research.ts` · ☐ `lib/workflow.ts` · ☐ `lib/markdown.ts` · ◐ `lib/views.ts`
- chat: ☐ ChatWorkspace · ☐ MessageView · ☐ BuildCard · ☐ FlashCard · ☐ FilesCard · ☐ ComponentsCard · ☐ ResearchStageCard · ☐ WorkflowSidebar
- editor: ☐ EditorWorkspace · ☐ CodeEditor · ☐ FileTree · ☐ BottomPanel · ☐ DebugPanel · ☐ CopilotPane
- shell/hardware: ☐ NavRail · ☐ BoardPicker · ☐ ProjectsPage · ☐ AccountMenu · ☐ TargetSettings
- panels: ☐ EmbeddedConfigurator (+css) · ☐ RagUploadPanel · ☐ AdminPanel · ☐ Onboarding · ☐ ReadmeModal · ☐ ProjectLimitModal · ☐ ActionModeLimitModal
- orphaned (teach only as "why it's dead"): ResearchPanel · LibraryManager · Loader
- styles: ☐ App.css · ☐ styles/hc.css
- config: ◐ vite.config.ts · ☐ svelte.config.js · ☐ tsconfig*.json · ◐ package.json

## Infra / DB / tests
- ◐ `scripts/dev.mjs` · ◐ `build.mjs` · ☐ `run-build.mjs` · ◐ `release.mjs` · ☐ `fetch-tools.mjs`
- ◐ `.github/workflows/release.yml`
- ◐ `supabase/migrations/*` (15) · ☐ `supabase/config.toml`
- ◐ `tests/*` (25 files, 414 tests) — deep dive per subsystem module

## Generated / excluded from teaching (relevance noted)
`node_modules/`, `frontend/dist/`, `backend/.venv/`, `backend/data/` (runtime state — **is** taught as a concept), `.uv-cache/`, `.pytest_cache/`, `backend/rag/corpus/rm0090.pdf` (binary reference manual), `uv.lock`/`package-lock.json` (read for versions only).
