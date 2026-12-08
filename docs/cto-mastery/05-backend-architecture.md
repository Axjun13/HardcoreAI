# 05 — Backend architecture

*Audit date 2026-12-07.*

## Layering (intended vs actual)

```mermaid
flowchart TD
  main[main.py] --> routers[api/routers/*]
  routers --> services[services/*]
  routers --> agent[agent/*]
  routers --> db[db/*]
  agent --> services
  agent --> llm[llm/core.py]
  services --> llm
  services --> boards[boards/*]
  services --> db
  llm --> db
  llm --> security[core/security.py]
  agent -. "imports codegen from" .-> routers
  services -. "workspace_dir uses raw engine (no RLS)" .-> db
```
Intended: routers → services → db. **Actual violations [VERIFIED]:** `agent/tools.py` and `agent/board_context.py` import from `api.routers.hal_codegen/arduino_codegen/espidf_codegen` (library code living in the router package); `api/routers/search.py` imports a private helper `_resolve_work_dir` from `api/routers/files.py`; `llm/core.py` imports `services.free_tier` and `db.usage` (the LLM client knows about billing). Circularity is avoided with **function-local imports** everywhere (e.g. `from .tools import Toolbox` at the bottom of `parser.py`).

## Startup [VERIFIED]
1. `import core.config` → `load_dotenv(backend/.env, override=True)` → **raises if `DATABASE_URL` unset** (so even `/api/health` needs a DB).
2. Router modules import → `boards.registry` builds the registry singleton; `services.hardware` computes `DEFAULT_BOARD` at import.
3. `FastAPI(lifespan=db.migrations.lifespan)` → on startup runs `SELECT 1` and ~20 idempotent DDL statements (type fixes, FKs, RLS enable, tables `conversations`, `ai_usage`, `user_profiles`, `product_events`, the free-project-limit trigger, policies).
4. CORS: explicit `FRONTEND_ORIGINS` + regex `http://(localhost|127.0.0.1)(:port)?`, credentials allowed.
5. 18 routers mounted; `/assets` static; catch-all `GET /{path}` serves `frontend/dist` with a traversal check (`is_relative_to`).

## Request lifecycle (authenticated JSON route)
`uvicorn` → Starlette CORS middleware → route match → **dependency** `get_current_user_id(authorization: Header)` → `get_current_user` → `httpx GET {SUPABASE_URL}/auth/v1/user` (new client per request, no caching) → sets `ContextVar`s (`_access_token`, `_user_id`) → handler → `with db_session(user_id)` → `SET LOCAL ROLE authenticated; set_config('request.jwt.claim.sub', uid, true)` → queries → Pydantic `response_model` serialisation.

### Sync vs async — the most important runtime fact
- `def` handlers run in Starlette's **threadpool** (default 40 threads) — DB and subprocess calls there are fine.
- `async def` handlers run **on the single event loop**. In `async` handlers, `run_phase` calls **synchronous** tools (`build` → `subprocess.run` up to 600 s, `flash` up to 180 s, library installs, RAG queries) and `llm.complete` calls **synchronous** DB code (`action_allowance`, `record_usage`). While those run, **every other request on the server stalls**. Build streaming and some research steps correctly use `asyncio.to_thread`. [VERIFIED]

## Auth & authorization model
- Authentication: Supabase access token validated by calling Supabase (no local JWT verification, no JWT secret shipped).
- Authorization: (a) `get_project_or_404(session, project_id, user_id)` ownership check, (b) Postgres RLS via `SET LOCAL ROLE authenticated`.
- Admin: `ADMIN_EMAILS` env allow-list compared to the token's email.
- **Several routes have no auth dependency** — see [13-security-audit](13-security-audit.md).
- `GitManager`, `services.hardware.workspace_dir`, `free_tier.*`, `admin.*`, `get_component_image` open sessions **without** a user id → they run as the connection's own role (the `DATABASE_URL` user), i.e. **RLS does not apply** to them. [VERIFIED]

## Error handling conventions
- Routers convert exceptions into `HTTPException` (400/404/409/422/500/502).
- LLM failures → `LLMError` → HTTP 502 or an SSE `{"type":"error","fatal":true}` frame.
- Tools never raise into the loop; errors become `"ERROR: …"` strings fed back to the model.
- Logging is mostly `print(...)`; a few modules use `logging`. No structured logs, request IDs, metrics or error reporting service.

## Background work
No task queue. Long work happens inline in the request (agent, build, verification) or in `asyncio.create_task` tied to the SSE response; `debug.py` uses a daemon thread per session. Process restart loses all in-flight runs and debug sessions.

## Subsystem index
| Subsystem | Entry | Doc |
|---|---|---|
| Auth/security | `core/security.py` | 13 |
| Persistence | `db/*`, `supabase/migrations` | 07 |
| AI agent | `api/routers/agent.py` → `agent/solver.py` → `agent/parser.py` | 08 |
| Research | `api/routers/research.py` | 08, 09 |
| Codegen | `hal_generate.py` → `hal_codegen.py` etc. | 09 |
| Build/flash/detect | `api/routers/hardware.py` → `services/hardware.py` | 10 |
| Debug | `api/routers/debug.py` → `services/debug.py` | 11 |
| RAG | `api/routers/rag.py` → `rag/service.py` | 08 |
| Boards | `api/routers/boards.py` → `boards/registry.py` | 10 |
| Free tier / admin | `services/free_tier.py`, `api/routers/admin.py`, `profile.py` | 07, 13 |
