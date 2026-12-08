# 17 — Architecture decisions (reconstructed)

*Audit date 2026-12-07. "Documented reason" quotes only what the code/docs say. Where no reason is written down, it says **Unknown** — never invent history.*

| # | Decision | Documented reason | Benefits | Drawbacks | Alternatives | Recommendation |
|---|---|---|---|---|---|---|
| D1 | **Local backend per user** that owns toolchains + USB | `api.ts`: hardware calls "need a process with real USB/serial access" | Real flashing/debugging; no cloud build farm cost; user code stays local | Each install is a server to secure; heavy install; DB/quota logic on untrusted machines | Thin local "hardware agent" + hosted API; WebUSB/WebSerial in browser | Split: hosted multi-tenant API for data/AI, minimal signed local agent for USB/toolchain only |
| D2 | FastAPI + Python | Unknown (tests README: ported **from Go**) | PlatformIO, LlamaIndex, pypdf are Python; async I/O for SSE | GIL + sync calls on event loop; packaging Python for desktops | Go/Rust local agent; Node | Keep Python for AI/research; fix blocking calls |
| D3 | Svelte 5 + Vite SPA served by the backend | README "premium, modern" | Small bundle, simple single-origin deploy | Small hiring pool vs React; no router | React/Next, Tauri shell | Keep; add router + split store |
| D4 | Supabase (Auth + Postgres + RLS) | checklist: OAuth+RLS | Managed auth, RLS, quick start | Privileged `DATABASE_URL` in backend undermines RLS | Own auth; Firebase | Keep Supabase, remove privileged creds from clients |
| D5 | **THINK/CALL text protocol** instead of JSON tool calls | parser.py: small local models emit it more reliably, fewer tokens | Works with 1-bit/7B local models | Custom parser to maintain; weaker than native function calling on frontier models | Native tool calling (exists behind `GEMINI_NATIVE_TOOLS`) | Native tools for cloud, text protocol for local |
| D6 | Private cloud proxy owns models/keys/quotas | README + checklist | Keys never shipped; server-side model routing | Single point of failure; invisible from this repo | Direct provider keys | Correct choice; also move *all* quota enforcement there |
| D7 | Agent edits are **proposals** the user approves | agent.py comments | Human control; diffable | `/solve` path contradicts it; auto-apply weakens it | — | Delete `/solve` or make it propose |
| D8 | Deterministic pin design before LLM codegen | pin_setup.py docstring ("agent only has to…") | Fewer hallucinated pins; testable | Rules must cover each family | Let LLM choose pins | Keep; extend coverage |
| D9 | PlatformIO as universal build layer | vendor/README: app-managed, auto-provisioned | One CLI for AVR/ESP/STM32/SAMD | Big downloads; executes project scripts; version drift (unpinned `pip install -U platformio`) | Per-family toolchains, CMake | Keep, but pin versions and sandbox |
| D10 | Git as local history for agent changes | git_manager.py docstring | Undo, diff, VS Code-like | Requires git installed; commits on every run | DB versioning | Keep, guard paths |
| D11 | Local RAG (Chroma + fastembed) | web_search.py: replaced SearXNG/Docker | Offline, private | Per-user, not per-project; heavy deps | Cloud vector DB | Fine for desktop; scope per project |
| D12 | Research state as JSON file in the project folder | Unknown | Travels with the project | Not in DB, not multi-device, raceable | DB table | Move to DB (or both) |

## Questions you must be able to answer from this page
Why the local backend exists; why the text tool protocol; why proposals; why the proxy; what you would change first (D1/S1).
