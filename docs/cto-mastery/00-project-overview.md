# 00 — What HardcoreAI actually is

*Audit date 2026-12-07. Tags: [VERIFIED] / [INFERRED] / [UNKNOWN] / [RECOMMENDATION].*

## One paragraph

HardcoreAI is a **locally-run embedded-firmware workspace**: a Python **FastAPI** backend ([backend/main.py](../../backend/main.py)) that runs on the user's own machine and also serves a **Svelte 5** single-page app ([frontend/src/main.ts](../../frontend/src/main.ts)). The user describes a hardware project in a chat; a **Research agent** turns the idea into a component list, a target board, verified datasheet facts and a pin plan; then a **firmware agent** ("Action mode") writes C/C++ files into a PlatformIO project, which the backend **compiles with PlatformIO**, **flashes** to a connected board (ST-Link/OpenOCD, avrdude, esptool via PlatformIO), and can **debug live** through OpenOCD + GDB/MI. User identity and app data live in a hosted **Supabase** project (Postgres + Auth). Paid LLM and web-search calls go through a **separate private "HardcoreAI Cloud" proxy** that is **not in this repository**. [VERIFIED]

## The product surface (what a user can do)

| Capability | Where it lives |
|---|---|
| Sign in with Google/GitHub (Supabase OAuth, PKCE) | [frontend/src/auth.ts](../../frontend/src/auth.ts) |
| Create/import/rename/delete projects (free tier: 2 projects) | [api/routers/projects.py](../../backend/api/routers/projects.py), [services/free_tier.py](../../backend/services/free_tier.py) |
| Research mode: ideation → idea confirmation → component selection → datasheet verification → final review → hand-off to Action | [api/routers/research.py](../../backend/api/routers/research.py), [services/research.py](../../backend/services/research.py), [services/integration_verification.py](../../backend/services/integration_verification.py) |
| Board selection from curated seed boards plus boards imported from PlatformIO (the registry treats ≥1,000 imported boards as a "full" catalogue) | [boards/registry.py](../../backend/boards/registry.py), [services/board_selection.py](../../backend/services/board_selection.py) |
| Deterministic pin assignment + design-rule checks | [services/pin_design.py](../../backend/services/pin_design.py), [services/pin_setup.py](../../backend/services/pin_setup.py) |
| Firmware agent (THINK/CALL tool loop) with diff proposals the user Allows/Rejects | [agent/](../../backend/agent/), [api/routers/agent.py](../../backend/api/routers/agent.py) |
| Template HAL / Arduino / ESP-IDF code generation | [api/routers/hal_codegen.py](../../backend/api/routers/hal_codegen.py) (4,306 lines), `arduino_codegen.py`, `espidf_codegen.py` |
| Build (streamed), flash, board auto-detect | [services/hardware.py](../../backend/services/hardware.py), [api/routers/hardware.py](../../backend/api/routers/hardware.py) |
| Live debugging (breakpoints, step, registers, locals) | [services/debug.py](../../backend/services/debug.py) |
| Datasheet library (RAG over PDFs/TXT, web scrape) | [rag/service.py](../../backend/rag/service.py) |
| Monaco code editor, file tree, Git history | `frontend/src/components/editor/*`, [agent/git_manager.py](../../backend/agent/git_manager.py) |
| Admin dashboard (usage, users, premium toggles) | [api/routers/admin.py](../../backend/api/routers/admin.py), `AdminPanel.svelte` |

## What it is NOT (important for honest pitching)

- **No simulation / emulation exists.** No QEMU, Renode, Wokwi or similar integration was found. `PUBLIC_EMULATOR_BASE` appears in `.env.example` but nothing in the backend reads it. [VERIFIED by search]
- **No live serial monitor backend.** The UI has a serial panel but no serial-reader endpoint exists ([docs/chat-first-ui-mapping.md](../chat-first-ui-mapping.md) states this too). [VERIFIED]
- **No flash rollback.** [VERIFIED]
- **No multi-tenant cloud backend in this repo.** The backend is designed to run per-user on localhost. `api.ts` contains comments about a split "cloud backend + local hardware agent" deployment, but that is a frontend capability, not something the repo deploys. [VERIFIED/INFERRED]
- **The cloud LLM gateway is private.** Model choice, provider keys, server-side quotas — all [UNKNOWN] from here.

## Size

~168 tracked + ~38 untracked source files. Largest hand-written files: `hal_codegen.py` 4,306 lines, `App.css` 4,929, `store.ts` 2,634, `ResearchPanel.svelte` 2,457 (orphaned), `research.py` router 1,587, `tools.py` 1,358, `hardware.py` 1,176. A legacy 6,712-line `App.legacy.svelte.txt` is kept for reference only.

## History signal

95 commits; first commit 2026-05-30. `tests/README.md` records that the backend was **ported from Go to Python** (Go services deleted) and the test suite started as the port's contract gate. The frontend was restructured from an IDE layout to a **chat-first** layout (uncommitted at audit time). [VERIFIED]
