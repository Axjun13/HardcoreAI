# 14 — Performance & scalability

*Audit date 2026-12-07.*

## Current scaling model
One uvicorn process per user machine (no `--workers`). Horizontal scale = more users each running their own backend; the shared bottlenecks are **Supabase** and the **cloud proxy**. "100× users" mostly loads those two; "100× work per user" loads the local event loop.

## Bottlenecks [VERIFIED from code]
| # | Bottleneck | Why | Effect |
|---|---|---|---|
| P1 | Blocking calls on the event loop | `run_phase` executes tools synchronously inside `async` handlers (`build` ≤600 s, `flash` ≤180 s, library install, RAG query, git subprocesses); `llm.complete` does sync DB (`action_allowance`, `record_usage`) | Whole server freezes: SSE streams, device polling, other tabs |
| P2 | Auth round-trip per request | `httpx.AsyncClient()` created per request to Supabase `/auth/v1/user` | +RTT on every call; Supabase outage = total outage |
| P3 | Device polling every 5 s | `/api/device/status` → `detect_device` spawns **OpenOCD** for SWD targets (or `pio device list` for serial boards) on every poll | CPU churn; the poll's OpenOCD can contend for the ST-Link with a running flash/debug session |
| P4 | Full-project sync on every save/agent run | `sync_db_to_disk` walks the tree and rewrites; `list_files` does `sync_disk_to_db` | O(files) per request; big projects slow |
| P5 | Startup DDL | ~20 DDL statements on each boot | slow cold start, lock contention on shared DB |
| P6 | Embedding model load | fastembed ONNX lazy singleton | first RAG call slow; memory resident afterwards |
| P7 | Chat history as one JSON blob | `conversations.history` rewritten whole | grows unbounded per project |
| P8 | Quota check race | advisory lock released before the LLM call | concurrent runs overshoot quota |
| P9 | Frontend god-store | every store update notifies all subscribers of a 2.6k-line object | re-render cost as features grow |

## Concurrency hazards
Two builds on one project share `.pio/`; two debug sessions collide on port 3333; one probe can't serve flash + probe-poll simultaneously; research state file written by concurrent requests (atomic replace exists, but last-writer-wins).

## [RECOMMENDATION] quick wins
`asyncio.to_thread` around every tool call and DB call in async paths; cache token→user for ~60 s; per-project `asyncio.Lock` for build/flash/debug; pause device polling during flash/debug; dynamic debug port; incremental file sync; move quotas fully server-side with reservation + settlement.
