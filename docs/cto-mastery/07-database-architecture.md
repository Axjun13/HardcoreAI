# 07 — Database architecture

*Audit date 2026-12-07.*

## Engine & connection [VERIFIED]
- Hosted **Supabase Postgres 17** (`supabase/config.toml`), reached from each backend via `DATABASE_URL` with **psycopg 3**, `create_engine(..., pool_pre_ping=True)` (default QueuePool: 5 + 10 overflow).
- `db_session(user_id)` ([db/session.py](../../backend/db/session.py)): opens a `Session`; if `user_id` given, runs `SET LOCAL ROLE authenticated` and `set_config('request.jwt.claim.sub', uid, true)` so Supabase's `auth.uid()` resolves inside RLS policies. `SET LOCAL` lasts for the current transaction.
- Two schema mechanisms exist **in parallel**: `supabase/migrations/*.sql` (15 files, Supabase CLI) **and** `db/migrations.py` `lifespan` DDL executed on **every backend start**. They overlap (RLS, `conversations`, `ai_usage`, `user_profiles`, `product_events`, project-limit trigger).

## Tables
```mermaid
erDiagram
  AUTH_USERS ||--o{ PROJECTS : owns
  PROJECTS ||--o{ CODE_FILES : has
  PROJECTS ||--o{ PROJECT_COMPONENTS : places
  PROJECTS ||--|| CONVERSATIONS : "chat history"
  COMPONENTS ||--o{ PINS : has
  COMPONENTS ||--o{ PROJECT_COMPONENTS : "instance of"
  PROJECT_COMPONENTS ||--o{ PROJECT_CONNECTIONS : "from/to"
  AUTH_USERS ||--o{ AI_USAGE : incurs
  AUTH_USERS ||--|| USER_PROFILES : has
  AUTH_USERS ||--o{ PRODUCT_EVENTS : emits
```
| Table | Purpose | Key columns | RLS |
|---|---|---|---|
| `projects` | Project metadata | `id bigint`, `user_id uuid → auth.users ON DELETE CASCADE`, `name`, `board_id`, `path` (absolute local path!), `viewport jsonb`, `version_number` | owner only |
| `code_files` | **Source of truth for file contents** | `project_id`, `path`, `language`, `content text` | via project owner |
| `components`, `pins` | Shared component catalogue (seeded + LLM-discovered + verified) | JSON columns: `library_ids`, `buy_links`, `aliases`, `protocols`, `verification_sources` | public read |
| `project_components`, `project_connections` | Legacy wiring canvas ("workbench") | x/y/rotation, pin labels | via owner |
| `conversations` | Chat history JSON per project (unique `project_id`) | `history jsonb` | via owner (written from the browser) |
| `ai_usage` | Token accounting | `user_id`, `project_id`, `provider`, `model`, `request_type`, token counts; indexes `(user_id, created_at desc)`, `(created_at desc)` | insert/select own |
| `user_profiles` | Onboarding + entitlements | `premium_unlocked`, `project_limit_unlocked`, willingness fields | own |
| `product_events` | Funnel analytics | `event_type`, `metadata jsonb`; index `(user_id, event_type, created_at desc)` | enabled |

## Enforcement mechanisms
- **Free project limit**: Python check in `create_project` *and* a `BEFORE INSERT` trigger `enforce_free_project_limit()` (defence in depth).
- **Daily Action-mode budget** (500k tokens): `action_allowance` takes `pg_advisory_xact_lock(hashtextextended(user:action-quota))`, sums today's `ai_usage`, compares with request estimate. Note: the lock is released when that short transaction ends, **before** the LLM call and before `record_usage` inserts — so concurrent requests can still overshoot (check-then-act). [VERIFIED reasoning from code]

## Important facts to defend / fix
1. **Who connects as what?** `DATABASE_URL` is a full Postgres credential. Sessions opened without `user_id` (GitManager, `workspace_dir`, free-tier, admin, catalogue image) run as that role; if it is the `postgres` owner, **RLS is bypassed** for them. Whether end-user installs ship with such a credential is **[UNKNOWN]** — the docs say distributed apps need only Supabase URL/anon key + proxy URL, but `core/config.py` refuses to start without `DATABASE_URL`. This contradiction must be resolved (see 13, 17).
2. **Startup DDL on every boot** from every client install is unusual: schema changes are made by whichever backend boots first, with the credentials it has, racing other instances.
3. No transactions span DB + disk; e.g. `upsert_file` commits the row, then syncs to disk — a crash between leaves them divergent.
4. No soft deletes, no backups/PITR config in repo ([UNKNOWN] whether Supabase plan provides PITR).
5. `code_files.content` stores whole files as text; no blob storage; no size limits beyond request size.
