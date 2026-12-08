# 02 — Technology stack (versions from lockfiles)

*Audit date 2026-12-07. Python versions from `backend/uv.lock`; JS versions from `frontend/package-lock.json`. "Declared" = manifest range.*

## Languages & runtimes

| Technology | Version | Purpose | Where | Why (as far as the code shows) |
|---|---|---|---|---|
| Python | ==3.12.* (`uv.lock` `requires-python`) | Backend | `backend/` | FastAPI ecosystem, PlatformIO is Python, LlamaIndex |
| TypeScript | 5.8.3 | Frontend typing | `frontend/src/*.ts` | — |
| Svelte | 5.56.3 | UI framework (runes-era compiler) | `frontend/src/**/*.svelte` | README: "premium, modern"; small runtime |
| Node.js | 22 in CI (local v22.12.0) | Build tooling, launch scripts | `scripts/*.mjs`, Vite | — |
| SQL (PostgreSQL 17 dialect) | Supabase `major_version = 17` | Schema, RLS, triggers | `supabase/migrations`, `db/migrations.py` | Hosted Postgres + Auth in one service |
| C / C++ | — | **Generated** firmware | user projects | Target language of the product |

## Backend libraries

| Library | Locked | Purpose | Used in |
|---|---|---|---|
| FastAPI | 0.136.1 | HTTP routing, DI (`Depends`), validation | `main.py`, `api/routers/*` |
| Starlette | 1.0.1 | ASGI core under FastAPI; `StreamingResponse` for SSE, `StaticFiles` | routers, `main.py` |
| Uvicorn [standard] | 0.47.0 | ASGI server | `scripts/dev.mjs`, `main.py __main__` |
| Pydantic | 2.13.4 | Schemas, `Device` model | `schemas/`, `boards/device.py` |
| SQLModel | 0.0.38 | ORM models over SQLAlchemy | `db/models.py` |
| SQLAlchemy | 2.0.49 | Engine, `text()` raw SQL | `db/session.py`, admin/free-tier |
| psycopg (binary) | 3.3.4 | Postgres driver | `DATABASE_URL` |
| httpx | 0.28.1 | Async/sync HTTP: Supabase auth check, LLM gateway, Gemini, image proxy, web fetch | `core/security.py`, `llm/core.py`, … |
| python-dotenv | 1.2.2 | Loads `backend/.env` (override=True) | `core/config.py` |
| python-multipart | 0.0.29 | File upload parsing | `rag.py` upload |
| llama-index-core | 0.14.22 | RAG indexing/query | `rag/service.py` |
| llama-index-readers-file | 0.6.0 | `PDFReader` | `rag/service.py` |
| llama-index-vector-stores-chroma | 0.5.5 | Chroma adapter | `rag/service.py` |
| llama-index-embeddings-fastembed | 0.6.0 | Local ONNX embeddings | `rag/service.py` |
| chromadb | 1.5.9 | Local persistent vector DB (SQLite-backed) | `data/users/<uid>/chroma` |
| fastembed | 0.8.0 (onnxruntime 1.26.0) | CPU embeddings | `rag/service.py` |
| pypdf | 6.12.2 (transitive) | Datasheet text extraction | `services/integration_verification.py` |
| ddgs | 9.14.4 | DuckDuckGo search fallback | `rag/web_search.py` |
| pytest | 9.0.3 (dev) | Tests | `tests/` |
| tkinter (stdlib) | — | Native folder picker **on the server machine** | `/api/pick-folder` |

## Frontend libraries

| Library | Locked | Purpose |
|---|---|---|
| Vite | 7.3.5 | Dev server + bundler; Monaco workers via `?worker` |
| @sveltejs/vite-plugin-svelte | 6.2.4 | Svelte compilation in Vite |
| svelte-check | 4.6.0 | Type/diagnostic gate (`npm run build` runs it first) |
| @supabase/supabase-js | 2.110.8 | OAuth (PKCE), session refresh, direct `conversations` table access under RLS |
| monaco-editor | 0.52.2 | Code editor (VS Code's editor) |
| xterm / xterm-addon-fit | 5.3.0 / 0.8.0 | Terminal widget (deprecated package names; successor is `@xterm/xterm`) |
| lucide-svelte | 0.475.0 | Icons |
| @gitgraph/js | 1.4.0 | Git graph rendering (archived upstream project) |
| Google Fonts (Inter, JetBrains Mono, Outfit) | CDN | Loaded from `fonts.googleapis.com` in `index.html` |

## Embedded toolchain (invoked as subprocesses)

| Tool | How obtained | Used for | Code |
|---|---|---|---|
| PlatformIO Core (`pio`) | `$PIO_BIN` → `backend/data/penv` → `~/.platformio/penv`; else **auto-`pip install platformio`** into `data/penv` | Build (`pio run`), upload (`-t upload`), board metadata, library install | `services/hardware.py: ensure_platformio` |
| GCC toolchains (arm-none-eabi, avr-gcc, xtensa) | Downloaded by PlatformIO per platform | Compile/link | indirect |
| OpenOCD | `$OPENOCD_BIN` → `backend/vendor/openocd/<os>/` → `~/.platformio/packages/tool-openocd` → `PATH` | Chip probe (IDCODE read), GDB server for debug | `hardware.py: openocd_bin`, `debug.py` |
| arm-none-eabi-gdb | `_find_gdb()` | GDB/MI debugging | `services/debug.py` |
| esptool / avrdude | via PlatformIO packages | ESP chip probe, AVR probe | `hardware.py: _esptool_chip_probe`, `_avrdude_board_probe` |
| git | system `PATH` | Project history, agent auto-commits | `agent/git_manager.py` |

## External services

| Service | Protocol | Purpose | Config var (name only) |
|---|---|---|---|
| Supabase Auth | HTTPS `GET /auth/v1/user` | Validate bearer tokens server-side | `SUPABASE_URL`, `SUPABASE_ANON_KEY` |
| Supabase Postgres | Postgres wire protocol (psycopg) | All relational data | `DATABASE_URL` |
| HardcoreAI Cloud proxy (private, Vercel) | HTTPS POST `/api/llm` (SSE response), `/api/search` | Paid LLMs, paid web search, server quotas | `HARDCOREAI_PROXY_URL` |
| Google Gemini (OpenAI-compatible endpoint) | HTTPS | Optional direct dev path when `GEMINI_API_KEY` set | `GEMINI_*`, `HARDCOREAI_LLM` |
| llama.cpp server / Ollama | HTTP OpenAI-compatible `/v1/chat/completions` | Local models | `LLAMACPP_URL/MODEL`, `OLLAMA_URL/MODEL` |
| DuckDuckGo (ddgs) | HTTPS scraping | Free search fallback | — |
| PlatformIO registry | HTTPS | Library search/installs, platforms | — |
| GitHub Releases / Actions | — | Distribution | — |

## Protocols you must understand (taught in later modules)

HTTP/1.1 request–response · **Server-Sent Events** (agent, research, build, debug streams) · OAuth 2.0 + PKCE · JWT bearer tokens · Postgres RLS · GDB Remote Serial Protocol (GDB↔OpenOCD over TCP :3333) · **GDB/MI** (backend↔GDB over pipes) · SWD/JTAG (OpenOCD↔ST-Link↔MCU) · UART bootloader protocols (STK500 for AVR, ESP ROM loader) · USB VID/PID enumeration.
