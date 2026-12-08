# 19 — Learning progress tracker

**Read this file at the start of every session and continue from "Next up".**

- Audit completed: 2026-12-07 (revision `900b81d` + uncommitted working tree; 414 tests passing)
- Training started: 2026-12-07
- **Mode: QUIZZES SKIPPED** (user's choice, 2026-12-07). Teach straight through; give answer keys instead of waiting; mark modules EXPLAINED only. User can ask to be tested on any module later.
- Next up: Module 1, lesson 2 (REST design + status codes in practice) — after M1 L1 (HTTP anatomy)

## Session log
| Date | Module / lesson | Outcome |
|---|---|---|
| 2026-12-07 | M0 L1 — the mental model: three machines, four homes for state | Explained; check questions asked |
| 2026-12-07 | M0 L1 — graded Q0.1–Q0.4 | 0 fully correct, 2 partial, 2 incorrect/blank. Follow-up Q0.5 asked. Lesson NOT yet passed |
| 2026-12-07 | M0 L1 → L2 | User skipped Q0.5 and asked to move on. L1 stays EXPLAINED (not UNDERSTOOD); Q0.5 returns in the Module 0 checkpoint. **Correction to L1:** `build/stream` calls `_sync_workspace` (DB → disk) before compiling, so a failed sync on save is usually repaired at build time — the stale-build risk is smaller than L1 stated |
| 2026-12-07 | M0 L2 — navigating the codebase (Build button trace) | Explained; exercise E0.1 + Q0.6–Q0.7 asked |
| 2026-12-07 | M0 L2 → L3 | User skipped E0.1, Q0.6, Q0.7. L2 stays EXPLAINED; all three move to the Module 0 checkpoint |
| 2026-12-07 | M0 L3 — the subsystem map and honest product claims | Explained; Q0.8–Q0.9 asked. Next: Module 0 checkpoint (Q0.5–Q0.9, E0.1) |
| 2026-12-07 | M0 checkpoint | User chose "skip quizzes". Answer key given for Q0.5–Q0.9 and E0.1. Module 0 → EXPLAINED |
| 2026-12-07 | M1 L1 — anatomy of an HTTP request/response (traced on the Flash call) | Explained |

Status values: NOT STARTED · CURRENTLY LEARNING · EXPLAINED · UNDERSTOOD · TESTED · MASTERED (only when you can explain unaided and pass Level 4–5 questions).

## Roadmap (24 modules)

| # | Module | Covers | Docs | Status |
|---|---|---|---|---|
| 0 | Orientation | What HardcoreAI is/isn't, the map, how to read code | 00, 01, 03 | EXPLAINED |
| 1 | HTTP, REST, SSE fundamentals | Request lifecycle, status codes, streaming | 05, 06 | CURRENTLY LEARNING |
| 2 | Python async & FastAPI internals | Event loop, coroutines, threadpool, DI, lifespan | 05 | NOT STARTED |
| 3 | Auth: OAuth/PKCE, JWT, Supabase, ContextVars | `auth.ts`, `security.py` | 13 | NOT STARTED |
| 4 | Postgres, SQLAlchemy/SQLModel, RLS, migrations | `db/*`, `supabase/migrations` | 07 | NOT STARTED |
| 5 | Projects & the three sources of truth | `projects.py`, `files.py`, `git_manager.py` | 03, 15 | NOT STARTED |
| 6 | Frontend I: Svelte 5, Vite, boot, stores | `main.ts`, `store.ts`, `App.svelte` | 04 | NOT STARTED |
| 7 | Frontend II: chat/editor components, Monaco, SSE client | `components/*`, `api.ts` | 04 | NOT STARTED |
| 8 | LLM fundamentals & the provider layer | tokens, sampling, cost; `llm/core.py` | 08 | NOT STARTED |
| 9 | The agent loop | `parser.py`, THINK/CALL, compaction, gates | 08 | NOT STARTED |
| 10 | Agent tools & output validation | `tools.py`, `editmatch.py`, `source_safety.py` | 08 | NOT STARTED |
| 11 | Research mode I: stage machine & state | `research.py` router/service | 08 | NOT STARTED |
| 12 | Research mode II: discovery, verification, board selection | `component_discovery`, `integration_verification`, `board_selection` | 08, 09 | NOT STARTED |
| 13 | Pin design & pin header | `pin_design.py`, `pin_setup.py` | 09 | NOT STARTED |
| 14 | Embedded fundamentals | MCU, memory map, GPIO/UART/SPI/I2C/ADC/PWM/timers/IRQs | 10, 20 | NOT STARTED |
| 15 | Compilation toolchain | compile, link, ELF, map files, PlatformIO | 09, 10 | NOT STARTED |
| 16 | Template codegen | `hal_codegen.py`, arduino/espidf | 09 | NOT STARTED |
| 17 | Board registry & detection | `boards/*`, detection pipeline | 10 | NOT STARTED |
| 18 | Flashing protocols | ST-Link/SWD, STK500, ESP ROM loader | 10 | NOT STARTED |
| 19 | Debugging: OpenOCD, GDB RSP, GDB/MI | `debug.py` | 11 | NOT STARTED |
| 20 | RAG | LlamaIndex, Chroma, embeddings | 08 | NOT STARTED |
| 21 | Security deep dive | findings S1–S14, threat modelling | 13 | NOT STARTED |
| 22 | Performance, scalability, reliability | P1–P9, redesign exercises | 14 | NOT STARTED |
| 23 | Infra, CI/CD, release | scripts, workflow, packaging | 12 | NOT STARTED |
| 24 | CTO capstone | decisions, roadmap defence, mock board/investor grilling | 17, 18 | NOT STARTED |

## Incorrect answers
| Q | Answer given | Problem | Correct core |
|---|---|---|---|
| Q0.1 | "PlatformIO — can't compile and flash otherwise" | Half right. Compiling does NOT need the user's machine (api.ts says build can run in the cloud); flash, debug and device detection do | USB/serial access to the physical board |
| Q0.2 | "Sold as an exe, so internet drop doesn't matter" | Wrong. Packaging doesn't remove cloud dependencies | Startup runs `SELECT 1` against Supabase in `lifespan` → backend fails to start; login, per-request token check and cloud AI also need internet |
| Q0.3 | "4 places, compiler reads locals" | Count right, places not named | `code_files` row, disk folder, git history, browser buffer (+ research JSON on disk); compiler reads the disk folder |
| Q0.4 | "idk" | Not attempted | For: never lose a save the DB accepted. Against: silent DB/disk divergence → build uses stale code |

## Knowledge gaps / needs revision
- **Packaging vs dependencies:** "it's an exe" ≠ "it works offline". Must reason from the code paths (startup, auth, AI) not from the distribution format.
- **Build vs flash:** distinguish compiling (pure CPU, can run anywhere) from flashing/debugging (needs USB to the board).
- **Answer precision:** name the actual things (files, functions, tables), not just a count.
- **Trade-off reasoning:** practise giving one argument for and one against any design decision.

## Practical challenges completed
(none yet)

## Open questions for the founder (cannot be answered from the repo)
1. Do distributed builds ship with a `DATABASE_URL`? If yes, with which Postgres role? (Security S1)
2. What does the private proxy enforce (quota, model routing, rate limits, logging)?
3. Is the intended production topology local-only, or hosted UI + local hardware agent?
4. Why was the Go backend replaced by Python?
5. Is the uncommitted chat-first UI the version to train on (assumed yes)?
