# 13 — Security audit

*Audit date 2026-12-07. Static review only: nothing was exploited, no destructive test was run. **Confirmed** = the vulnerable code path is visible in the source. **Potential** = depends on deployment facts not in this repo.*

## Threat model in one paragraph
The backend runs on the user's machine with the user's OS privileges, executes toolchains, writes to user folders and talks to USB. Its trust boundary is therefore *the loopback interface plus anything that can reach the port*. When bound to `127.0.0.1` (dev default) only local processes and **any web page the user visits** (via the browser) can reach it; when bound to `0.0.0.0` (the release README's instruction) the LAN can.

## Findings

| # | Severity | Finding | Evidence | Status |
|---|---|---|---|---|
| S1 | **Critical (potential)** | **Privileged DB credential on client machines.** The backend refuses to start without `DATABASE_URL` ([core/config.py](../../backend/core/config.py)); many code paths open sessions without RLS (`free_tier`, `admin`, `GitManager`, `workspace_dir`, component discovery upserts). If end-user installs carry a Supabase `postgres` connection string, any user can read/modify **all** users' data, grant themselves premium, and bypass quotas. `cloud-integration-checklist.md` claims distributed apps need only URL/anon key/proxy URL — contradicting `config.py`. | config.py, free_tier.py, admin.py | Must verify how releases are configured |
| S2 | High | **Client-side quota & entitlement enforcement.** `action_allowance`, `is_premium`, free project limit (Python side) run in the user's own backend; a user can edit them. Real protection must live in the proxy and in DB triggers/RLS. (The project-limit trigger helps only if the client's DB role can't drop it.) | free_tier.py, llm/core.py | Confirmed design issue |
| S3 | High | **Unauthenticated routes** that touch the filesystem/toolchain: `POST /api/projects/{id}/search` (reads project files by id), `GET/POST/DELETE /api/projects/{id}/libraries*` (install accepts arbitrary `git_url` → fetched and built by PlatformIO), `POST /api/boards/refresh*`, `/boards/custom`, `/boards/stm32-data/import?source_dir=` (reads any directory). | search.py, libraries.py, boards.py | Confirmed |
| S4 | High | **Path traversal on write.** `GitManager.sync_db_to_disk` writes `workspace_dir / path` with no containment check; `PUT /files/{file_path:path}` stores arbitrary paths (e.g. `../../x`), then syncs to disk. Read paths (`disk-file`) are checked; write paths are not. | git_manager.py L168–209, files.py | Confirmed code path; exploitability depends on URL normalisation of `..` segments — validate with a test |
| S5 | High | **Build-time code execution from AI output.** The agent can set any `platformio.ini` key (`set_project_config`) and write any file; PlatformIO executes `extra_scripts` (Python) and fetches `lib_deps` from git during `pio run`. With "Auto-apply" + session auto-approve for builds, a prompt-injected datasheet/web page could lead to arbitrary code on the user's machine without a per-action human review. No sandbox around builds. | tools.py `set_project_config`, `build`; hardware.py | Confirmed chain; needs PoC to rate |
| S6 | Medium | **Destructive disk sync.** `sync_db_to_disk` deletes every file on disk not present in the DB (except a small ignore list). `sync_disk_to_db` skips non-UTF-8 files, so binary assets in a real project folder (and `.pio/` build outputs — `.pio` is not in the ignore list) can be deleted when the agent or a file save triggers a sync. | git_manager.py | Confirmed logic; validate on a throwaway folder |
| S7 | Medium | **IDOR on research state.** `POST /research/advance` can `save_research_state` (stage reset) before `get_project_or_404`; `/verify/stream` reads state before the ownership check. | research.py L1261–1341 | Confirmed |
| S8 | Medium | **SSRF** in `RAGService.ingest_url` / `scrape-url` (no private-IP check, follows redirects) — contrast with the guarded image proxy in components.py. Reachable by authenticated users and by the agent tool `search_and_ingest_web`. | rag/service.py | Confirmed |
| S9 | Medium | **Cross-site requests to localhost.** CORS regex allows any `http://localhost:*` origin with credentials; there is no CSRF token. Bearer auth mitigates authenticated routes, but the unauthenticated routes in S3 can be triggered by any local web page / dev server. | main.py | Confirmed config |
| S10 | Medium | `pick-folder` opens a GUI dialog on the server machine — harmless locally, wrong for any hosted deployment. | projects.py | Confirmed |
| S11 | Low | `GitManager._run_git` falls back to `shell=True` with naive quoting if `git` isn't found. Args come from server code (commit messages include `problem[:60]` — user text). Probably unreachable (if git is missing the retry also fails) but it's a shell-injection pattern. | git_manager.py L60–70 | Confirmed pattern |
| S12 | Low | Token verification calls Supabase on **every** request (availability + latency coupling; no caching, no rate limit). `TEST_TOKEN` bypass exists but requires `ALLOW_TEST_TOKEN`. | security.py | Confirmed |
| S13 | Low | Shared component catalogue is written from LLM output with a privileged session (`upsert_discovered_components` uses `db_session()`), so one user's prompt can pollute everyone's catalogue. | research.py L445 | Confirmed |
| S14 | Info | Good controls present: secret redaction before cloud LLM; flash always human-gated; model can't self-confirm; release credential scan; image proxy SSRF guard; disk-file traversal check; SPA static traversal check; admin allow-list. | | |

## Missing controls
Rate limiting, request size limits on JSON bodies, audit log of agent actions, dependency vulnerability scanning (`pip-audit`, `npm audit`) in CI, signed releases, CSP headers, structured security logging.

## First fixes I would make [RECOMMENDATION]
1. Resolve S1: distributed backend must have **no** privileged DB credential; move DB access behind the cloud (or use per-user JWT + PostgREST/RLS only).
2. Add `Depends(get_current_user_id)` + ownership to every route in S3; refuse non-loopback binding by default.
3. Containment check in `sync_db_to_disk` and on `PUT /files` (reject `..`, absolute, drive-letter paths).
4. Allow-list `platformio.ini` keys the agent may set; never auto-approve builds after config changes; run builds in a sandbox/container where possible.
5. Make `sync_db_to_disk` non-destructive for real user folders.
