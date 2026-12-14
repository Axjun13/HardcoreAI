# HardcoreAI application-side cloud integration

The AI gateway the desktop app uses is this repository's own backend deployed
on Render (`https://hardcoreai.onrender.com`), which serves `/api/llm` and
`/api/search` (`backend/api/routers/llm_gateway.py`). It replaced the private
Vercel proxy (`hardcoreai-proxy-server.vercel.app`) on 2026-12-14. The
`proxy_server/` directory, if present, is reference material only.

## Render deployment (AI gateway)

Environment variables on the Render service:

| Variable | Needed | What it does |
|---|---|---|
| `PYTHON_VERSION` | yes | `3.12.13`; the RAG packages do not install on newer Python |
| `GEMINI_API_KEY` | yes | the provider key; stays on the server, never in the desktop app |
| `GEMINI_MODEL` | no | model for every request (default `gemini-2.5-flash`) |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | yes | verify each caller's sign-in |
| `BRAVE_SEARCH_API_KEY` | no | paid web search; without it `/api/search` uses DuckDuckGo |
| `GATEWAY_RATE_PER_MINUTE` | no | per-user requests per minute (default 40) |
| `HARDCOREAI_GATEWAY` | no | `0` turns the gateway off |

The gateway only accepts signed-in users, caps request size, limits each user
per minute, applies the daily Action Mode allowance to agent requests, and
never forwards to another gateway. Error replies name a request id and say
whether a retry can help; the provider's raw message is only in Render's logs.
On Render's free plan the service sleeps when idle, so the first request after
a quiet period waits for it to start (up to about a minute).

After deploying, check from a terminal (expect 401 without a sign-in):

    curl -i -X POST https://hardcoreai.onrender.com/api/llm -H "Content-Type: application/json" -d "{}"

The desktop app reads `HARDCOREAI_PROXY_URL` to use a different gateway.

## Implemented in this application repository

- Supabase OAuth with PKCE, persisted sessions, automatic refresh, sign-out,
  expiry recovery, and authentication-error UI.
- Every frontend-to-backend request now uses the current Supabase access token;
  the frontend contains no `TEST_TOKEN` call sites.
- Project listing/rename/delete and conversation persistence use the browser
  Supabase client directly under RLS. Project creation stays local-backend
  coordinated because it also creates workspace files and initializes Git.
- The backend validates the live access token using public Supabase
  configuration only.
- Paid LLM aliases route through `HARDCOREAI_PROXY_URL` (default: the Render
  gateway); only llama.cpp and Ollama contact a provider directly. A refusal
  from the gateway (bad server key, unknown model, used-up quota) is not
  retried; outages and overload are.
- Paid web search routes through the authenticated `/api/search` gateway.
- One UUID is created per local agent run and reused for all of that run's
  gateway calls.
- Cloud agent context excludes environment files, credentials, keys,
  certificates, build/cache output, and `.git`. Credential-looking assignments
  in otherwise safe source files are redacted.
- The agent UI reports the number of included, excluded, and redacted files.
- Local limits cap agent steps, invalid/timed-out retries, each LLM wait, and
  total run duration in addition to gateway quotas.
- Application RLS covers projects, project components/connections, code files,
  and conversations. The public component catalogue is select-only for `anon`
  and `authenticated`.
- Release packaging excludes env files and fails its credential scan before
  creating an archive.

## Deployment checks requiring project access

1. Apply `supabase/migrations/20260723010000_complete_application_rls.sql` to
   the application Supabase project.
2. Enable the chosen OAuth provider and allow the packaged callback URL. Set
   `VITE_SUPABASE_REDIRECT_URL` to that exact stable callback.
3. Set `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, `SUPABASE_URL`,
   `SUPABASE_ANON_KEY`, and `HARDCOREAI_PROXY_URL`. These are the only cloud
   values the distributed app needs.
4. Deploy this backend to Render with the variables above, then run the curl
   check (the desktop backend calls the gateway server-to-server, so no CORS
   origin needs adding).
5. Sign in as a real user and run one agent request tied to an owned project.
   Confirm streaming and usage recording in Render's logs.
6. Run one Research search and confirm the same agent-run UUID is used by
   subsequent paid searches within that agent run.
7. Build the release in an isolated output directory and inspect/sign the
   resulting archive before publishing it.
