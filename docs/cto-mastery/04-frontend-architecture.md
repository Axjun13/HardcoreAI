# 04 — Frontend architecture

*Audit date 2026-12-07. Depth: initial. Line-level walk-throughs come in Module F.*

## Boot sequence [VERIFIED]
1. [index.html](../../frontend/index.html) loads Google Fonts and `/src/main.ts`.
2. [main.ts](../../frontend/src/main.ts) sets `self.MonacoEnvironment.getWorker` (Vite `?worker` imports), imports `App.css` + `styles/hc.css`, **top-level `await initializeAuth()`**, then `mount(App, {target: #root})` (Svelte 5 API).
3. [auth.ts](../../frontend/src/auth.ts) creates the Supabase client only if `VITE_SUPABASE_URL`/`ANON_KEY` exist (`authConfigured`), restores the session into the `authState` store, and exposes `authenticatedFetch` which attaches a fresh access token (refreshing if needed).

## No router
There is no URL router. Navigation is **state**: `RailView = "workspace" | "configurator" | "knowledge"` and `WorkspaceMode = "chat" | "editor"` ([lib/views.ts](../../frontend/src/lib/views.ts)), held in `App.svelte`.

## Component tree (mounted components only)
```mermaid
flowchart TD
  App[App.svelte] --> NavRail[shell/NavRail] --> AccountMenu[shell/AccountMenu]
  App --> BoardPicker[shell/BoardPicker]
  App --> ProjectsPage[shell/ProjectsPage]
  App --> Chat[chat/ChatWorkspace]
  Chat --> MV[MessageView] & CC[ComponentsCard] & FC[FilesCard] & BC[BuildCard] & FlC[FlashCard] & RSC[ResearchStageCard] & WS[WorkflowSidebar]
  App --> Ed[editor/EditorWorkspace]
  Ed --> FT[FileTree] & CE["CodeEditor (Monaco)"] & BP[BottomPanel] & DP[DebugPanel] & CP[CopilotPane]
  App --> TS[hardware/TargetSettings]
  App --> EC[EmbeddedConfigurator]
  App --> RUP[RagUploadPanel]
  App --> AP[AdminPanel] & ON[Onboarding] & RM[ReadmeModal] & PLM[ProjectLimitModal] & ALM[ActionModeLimitModal]
```
**Orphaned (not mounted):** `ResearchPanel.svelte`, `LibraryManager.svelte`, `Loader.svelte`. `lib/research.ts` says its logic "used to live in ResearchPanel.svelte". [VERIFIED by search]

## State management
- **One big writable store** `workspaceStore` ([store.ts](../../frontend/src/store.ts) line ~520) holding project, files, open tabs, diff tabs, git, build/flash state, device status, serial logs, AI messages, debug state, library manager state, etc.
- **`actions` object** (line ~645) with ~100 functions mutating the store and calling `api`. Examples: `loadProject`, `sendAiMessage` (≈400 lines, 1846–2235), `approveProposal`, `runBuild`, `runFlash`, `pollDeviceStatus` (5 s polling), `startDebugging`, `handleDebugEvent`.
- Separate stores: `authState` (auth.ts), `research` (lib/research.ts).
- Persistence: `activeProjectId`, open files, active file in `localStorage`; chat history to Supabase `conversations`.

## API layer
[api.ts](../../frontend/src/api.ts): `BACKEND_URL = VITE_BACKEND_URL || (DEV ? http://127.0.0.1:62018 : window.location.origin)`. A second base, `HARDWARE_URL` (localStorage `hardcoreai.hardwareAgentUrl`), is used for flash/debug/device calls so a hosted UI could talk to a local "hardware agent". Streams are read with `response.body.getReader()` and parsed as SSE frames.

## Canonical interaction trace — "Send a chat message in Action mode"
USER types + Enter → `ChatWorkspace` calls `actions.sendAiMessage` → store appends user message + placeholder assistant message → `api.streamAgent(...)` POSTs `/api/projects/{id}/agent/stream` → each SSE event (`think`/`call`/`result`/`proposal`/`context`/`question`/`done`) mutates `aiMessages[i].steps` → Svelte re-renders `MessageView` → on `done`, proposals render as diff cards; **Allow** → `approveProposal` → `api.upsertFile` (PUT) → backend writes DB + disk → `refreshProjectFiles`; conversation saved to Supabase.

## Styling
Global CSS: legacy `App.css` (4,929 lines) + new `styles/hc.css` design system + component-scoped `<style>`. No CSS framework.

## Build
`npm run build` = `svelte-check && vite build` → `frontend/dist`, which FastAPI serves (`/assets` static mount + catch-all `index.html`).

## Known frontend gaps
No tests; no router (no deep links); a 2.6k-line store is a god object; orphaned components ship in the repo; `xterm` and `@gitgraph/js` packages are deprecated/archived upstream.
