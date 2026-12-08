# 03 — High-level architecture

*Audit date 2026-12-07. Every box below exists in code; links point at it.*

## 3.1 The one-sentence architecture

A **local "fat backend"** (FastAPI on `127.0.0.1:62018`) that serves the SPA, owns the filesystem, the toolchains and the USB hardware, talks **directly to a hosted Supabase Postgres** with a privileged connection string, and sends paid AI traffic to a **private cloud proxy**.

## 3.2 System diagram

```mermaid
flowchart LR
  subgraph UserMachine["User's machine"]
    B["Browser / webview<br/>Svelte 5 SPA"]
    subgraph BE["FastAPI backend :62018 (uvicorn, 1 process)"]
      R["Routers api/routers/*"]
      AG["Agent loop agent/*"]
      HW["services/hardware.py"]
      DBG["services/debug.py"]
      RS["Research services"]
      RAG["rag/ (LlamaIndex+Chroma)"]
      GIT["agent/git_manager.py"]
    end
    FS[("Project folder or data/workspaces/&lt;id&gt;<br/>+ .hardcoreai/research_state.json")]
    PIO["PlatformIO (pio) + GCC"]
    OCD["OpenOCD"]
    GDB["arm-none-eabi-gdb (MI2)"]
    PROBE["ST-Link / USB-serial"]
    MCU["Target MCU"]
    LOCALLLM["llama.cpp / Ollama (optional)"]
  end
  subgraph Cloud
    SA["Supabase Auth"]
    PG[("Supabase Postgres + RLS")]
    PX["HardcoreAI Cloud proxy (private repo)"]
    LLMs["Paid LLM providers"]
    WEB["Web / datasheets / DDG"]
  end
  B -- "OAuth PKCE" --> SA
  B -- "REST + SSE, Bearer JWT" --> R
  B -- "supabase-js (conversations only)" --> PG
  R -- "GET /auth/v1/user" --> SA
  R -- "psycopg (DATABASE_URL)" --> PG
  R --> AG --> HW
  R --> RS --> PX
  AG -- "llm.complete" --> PX --> LLMs
  AG -. local .-> LOCALLLM
  RS --> WEB
  HW --> PIO --> FS
  HW --> OCD --> PROBE --> MCU
  DBG --> OCD
  DBG --> GDB -- "RSP tcp :3333" --> OCD
  GIT --> FS
  RAG --> FS
```

## 3.3 Communication patterns (verified)

| From → To | Mechanism | Sync/stream | Where |
|---|---|---|---|
| SPA → backend | `fetch` with `Authorization: Bearer <supabase access token>` via `authenticatedFetch` | JSON req/resp | [frontend/src/auth.ts](../../frontend/src/auth.ts), [api.ts](../../frontend/src/api.ts) |
| SPA → backend (long work) | `POST` returning `text/event-stream`; client reads the body stream and splits `data:` frames | **SSE over POST** (not `EventSource`) | agent/stream, research/ideate/stream, research/verify/stream, build/stream; debug/stream is GET |
| SPA → Supabase | supabase-js under RLS | JSON | only `conversations` (chat history), with `localStorage` fallback |
| Backend → Supabase Auth | `httpx` per request (no cache) | sync per request | [core/security.py](../../backend/core/security.py) |
| Backend → Postgres | SQLAlchemy engine, connection pool, `SET LOCAL ROLE authenticated` for RLS | sync (blocking) | [db/session.py](../../backend/db/session.py) |
| Backend → Cloud proxy | `httpx.AsyncClient.stream("POST", /api/llm)` with the **user's** bearer token; SSE back | async stream | [llm/core.py](../../backend/llm/core.py) |
| Backend → toolchains | `subprocess.run` / `Popen` (no shell), line-streamed for builds | blocking, some on threads | [services/hardware.py](../../backend/services/hardware.py) |
| Backend → GDB | stdin/stdout pipes speaking **GDB/MI2**; reader thread → `queue.Queue` → `asyncio.Queue` | async bridge | [services/debug.py](../../backend/services/debug.py) |
| GDB → OpenOCD | GDB Remote Serial Protocol over TCP `:3333` | — | `target extended-remote :3333` |

## 3.4 The four main flows

### A. Open the app
`main.ts` → `initializeAuth()` (restore Supabase session) → `mount(App)` → `actions.loadProjects()` → `GET /api/projects` → `get_current_user_id` → Supabase `/auth/v1/user` → `db_session(user_id)` → `SELECT projects WHERE user_id=…`.

### B. Research mode (idea → verified parts → pin plan)
```mermaid
sequenceDiagram
  participant UI as ChatWorkspace / lib/research.ts
  participant R as research router
  participant S as services/research.py (+ board_selection, component_discovery)
  participant X as Cloud proxy
  participant F as .hardcoreai/research_state.json
  UI->>R: POST /research/ideate/stream {message}
  R->>F: load_research_state
  R->>S: evaluate understanding / stream_research_response
  S->>X: llm.stream(mode="research")
  X-->>UI: SSE text chunks (relayed)
  R->>F: save_research_state (stage: ideation→idea_confirmation→component_selection)
  UI->>R: POST /research/advance {action, expected_stage}
  R->>S: select_board_for_plan, propose_component_candidates
  UI->>R: POST /research/verify/stream
  loop each selected component
    R->>S: verify_component_online (web search + PDF text + LLM)
    R-->>UI: SSE state updates (todos)
  end
  R->>S: design_pin_assignments + check_design
  R->>F: stage = final_review
  UI->>R: POST /research/advance confirm → stage act
```

### C. Action mode (firmware agent)
```mermaid
sequenceDiagram
  participant UI as store.sendAiMessage
  participant A as POST /agent/stream
  participant G as GitManager
  participant L as run_phase loop
  participant T as CodingToolbox
  participant M as llm.complete
  UI->>A: {problem, conversation_history, provider, auto_approve, build_output}
  A->>A: load project, files, device (DB)
  A->>G: sync_db_to_disk + commit "Initial workspace sync"
  A->>L: run_agent_phase (filtered/redacted files, stages pins.h)
  loop until no CALL / question / budget
    L->>M: messages → text (THINK/CALL)
    L->>T: parse_call → tool(**kwargs)
    T-->>L: result string
    L-->>UI: SSE think/call/result/proposal/context
  end
  A-->>UI: SSE done {status, proposals[]}
  UI->>UI: user clicks Allow → PUT /files/{path} → DB + sync to disk
```
Key property: in the **stream** endpoint the agent's edits are **proposals only**; nothing is written until the user approves (or the frontend auto-applies when "Auto-apply" is on). The older `/agent/solve` endpoint **does persist directly** — an inconsistency (see [15](15-technical-debt-and-improvements.md)).

### D. Build → flash → debug
`POST /build/stream` → `asyncio.to_thread(build_project_stream)` → `pio run -d <workspace>` line by line → SSE `line`/`done`. `POST /flash` → `detect_device` (gate) → `pio run -t upload`. `POST /debug/start` → `openocd -f interface -f target -c "gdb_port 3333"` → `gdb --interpreter=mi2 <elf>` → `target extended-remote :3333` → `monitor reset halt`.

## 3.5 Where state lives (critical to understand)

| State | Store | Authority |
|---|---|---|
| Users | Supabase `auth.users` | Supabase |
| Projects, code files, catalogue, usage, profiles, events | Supabase Postgres | **DB** |
| Chat history | Supabase `conversations` (via browser) + `localStorage` fallback | Browser |
| Working files for build | Disk: real project folder (if it has `.git`) or `backend/data/workspaces/<id>` | Disk, **mirrored** from DB by `GitManager` |
| Research state | `<workspace>/.hardcoreai/research_state.json` | **Disk only** |
| RAG documents/vectors | `data/users/<uid>/{documents,chroma}` (relative to CWD) | Disk, per user (not per project) |
| Debug sessions | In-process dict `_sessions` | Process memory |
| Board cache | `backend/data/boards_cache.json`, `boards_custom.json` | Disk |

Three sources of truth for "the project's files" (DB rows, disk folder, git history) kept in step by ad-hoc sync calls is the single most important architectural fact to master.
