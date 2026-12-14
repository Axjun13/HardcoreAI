# 12 — Infrastructure & deployment

*Audit date 2026-12-07.*

## Run modes [VERIFIED]
| Mode | Command | Ports |
|---|---|---|
| Dev | `node scripts/dev.mjs` → `uv run uvicorn main:app --reload --host 127.0.0.1 --port 62018` (falls back to venv python) + `npm run dev` | Vite 32016 (proxy `/api` → 62018), API 62018 |
| Single app | `node scripts/build.mjs` (svelte-check + vite build + Python compile check) then `run-build.mjs` | 62018 serves SPA + API |
| Release | `node scripts/release.mjs` → `release/*.tar.gz` (backend source + `frontend/dist` + `backend/vendor` if present); **credential scan** fails the build on JWT-like/provider-key-like strings; excludes env files | Package README says `uvicorn --host 0.0.0.0 --port 62018` |
| Toolchain fetch | `node scripts/fetch-tools.mjs` downloads OpenOCD into `backend/vendor/openocd/<os>` | — |

Note: the top-level README still says the backend runs on **32018**; the code default everywhere is **62018**. `main.py` comments mention 62017. Treat 62018 as correct.

## CI/CD
Only [.github/workflows/release.yml](../../.github/workflows/release.yml): on tag `v*` or manual dispatch → Node 22 + Python 3.12 → `npm ci` → `release.mjs` → `softprops/action-gh-release@v2`. **No test job, no lint, no dependency audit, no signing, no SBOM.** Actions are pinned by major tag, not SHA.

## Cloud components
| Component | Hosted where | In repo? |
|---|---|---|
| Supabase (Auth + Postgres 17) | Supabase cloud | Schema yes; project config `supabase/config.toml` for local CLI |
| HardcoreAI AI gateway (`/api/llm`, `/api/search`) | Render (`hardcoreai.onrender.com`, this repo's backend; was the private Vercel proxy until 2026-12-14) | Yes — `backend/api/routers/llm_gateway.py` |
| Frontend hosting split (Vercel) + backend (Render) | Mentioned in `main.py`/`api.ts` comments as a possibility | No config present |

## Not present
Dockerfile, docker-compose, IaC, Kubernetes, monitoring/alerting, log aggregation, error tracking (Sentry etc.), backup scripts, staging environment config, code signing, auto-update.
