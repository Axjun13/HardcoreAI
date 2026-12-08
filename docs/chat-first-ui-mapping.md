# Chat-first UI — feature mapping

The frontend was restructured from the IDE layout into the chat-first layout in the mockups.
**No backend file, endpoint, schema or migration was changed.** The only non-UI change is a
frontend-only `lastBuild` / `lastFlash` record in `store.ts`, filled from the real build-stream
`done` event and flash response so the chat cards can show real results.

The previous `App.svelte` is preserved verbatim at `frontend/legacy/App.legacy.svelte.txt`.

## Where every existing feature now lives

| Feature | Backend (unchanged) | Store / API used | New location |
|---|---|---|---|
| Sign-in (Google/GitHub), switch user, sign out | Supabase auth | `auth.ts` | Auth screen; avatar menu (rail, bottom) |
| Onboarding, Getting started, project/Action-mode limit modals | `/api/profile/*`, research willingness | `api.getOnboarding`, `getActionModeAllowance` | Unchanged modals; Getting started in avatar menu |
| Admin panel | `/api/admin/*` | `AdminPanel.svelte` | Avatar menu → Admin panel |
| Create project | `POST /api/projects` | `api.createProject` | Project menu → New project returns to the empty chat; the first message creates the project |
| Import folder | `POST /api/pick-folder` + create | `api.pickFolder` | Project menu → Import folder |
| Open / rename / delete project | `GET/PATCH/DELETE /api/projects/{id}` | `loadProject`, `api.renameProject`, `api.deleteProject` (now via the backend instead of direct Supabase writes) | Project menu (top bar) |
| Agent chat (Copilot) + streaming steps, plans, choices, file proposals | `POST /api/projects/{id}/agent/stream` | `sendAiMessage`, `cancelAiMessage`, `approveProposal`, `rejectProposal`, `approveAllProposals`, `openDiffProposal` | Chat workspace (main) and Editor → Copilot pane (same conversation) |
| Auto-approve agent changes | agent `auto_approve` flag | `toggleAutoApproveAgent` | Composer → "Auto-apply" toggle |
| @file tagging | — | `fileContents` | Chat composer |
| Document upload / RAG library | `/api/projects/{id}/rag/*` | `uploadDocument`, `fetchRagDocuments`, `RagUploadPanel` | Composer "Datasheets"/"Schematic"; Gate 1 card; rail → Document library |
| Gate 1 — Inputs | RAG document list | `ragDocuments` (+ `needs_upload` from research) | Inputs card + right column "Gate 1 of 3" |
| Research Mode (ideation → idea confirmation → part selection → datasheet verification → final review) | `/api/projects/{id}/research/*` (ideate/stream, advance, verify/stream, willingness-response) | `lib/research.ts` (logic moved from `ResearchPanel.svelte`) | **The chat itself.** Until the plan is approved the composer talks to the Research agent; stage controls appear as cards in the thread (`ResearchStageCard`). No separate Research tab. |
| Gate 2 — Retrieval (parts, sources, conflicts) | research `component_verifications` | `api.getResearchState` | Components card + right column "Gate 2 of 3" |
| Research → firmware handoff | `POST …/research/advance` (final_review confirm → `act_mode`) | `advanceResearch()` + the existing Act-mode prompt | "Confirm all N parts" — the same chat then continues with the firmware agent |
| Generated files | agent `code` / `proposal` steps | `aiMessages[].steps` | Files card; Editor badge count; right column "On the board" |
| Build / Build & Check | `POST …/build/stream` | `runBuild(false/true)` | Right column actions; Editor top bar "Build/Rebuild"; Build card |
| Build results (errors, warnings, time, Flash/RAM) | PlatformIO output | parsed from the streamed log | Build card; Editor → Build / Problems tabs |
| Flash (with confirmation, "don't ask again this session") | `POST …/flash` (gated on detected device) | `runFlash` | Flash card (inline, replaces modal); right column "Gate 3 of 3" |
| Debug (GDB) | `/api/debug/*` | `startDebugging`, step/continue/stop, breakpoints | Editor top bar "Debug"; Explorer → DEBUG tab; gutter breakpoints |
| Board catalogue, filters, selection | `/api/boards*` | `setSelectedBoard(id, true)` | Top-bar board picker |
| Board detection | `/api/device/detect` | `detectBoard` | Board picker + Configurator → Target |
| Device status polling | `/api/device/status` | `pollDeviceStatus` (5 s) | Board chip dot, Editor status bar, sidebar |
| Custom board, catalogue refresh, STM32 metadata import, probe, toolchain | `/api/boards*` | same actions | Rail → Configurator → Target panel |
| Embedded Configurator (pinout, clock, GPIO, RCC, NVIC, DMA, timers, …) and HAL generation | `/api/hal*`, codegen routers | `EmbeddedConfigurator.svelte` | Rail → Configurator (full view) |
| File explorer, create/delete file/folder, hidden files | `/api/projects/{id}/files*` | `createFile`, `createFolder`, `deleteFile`, `deleteFolder` | Editor → Explorer |
| Code editor (Monaco), proposal diff tabs, markdown preview | file upsert | `updateFileContent` | Editor → center |
| Serial log, baud rate, registers | store only | `serialLogs`, `baudRate`, `registers`, `debugRegisters` | Editor → bottom panel |

## Intentionally removed from the UI (out of scope per brief)

Git source-control panel and workspace search (Git Sync / IDE search), the screenshot button and
the old welcome screen. Their store actions and backend routes are untouched.

## Known gaps (not faked)

- **Serial monitor has no backend data source.** There is no serial-port reader endpoint; the
  panel shows whatever reaches `serialLogs` (currently only flash/system lines). The old UI's
  "send to MCU" box only wrote a local log line, so it was removed rather than kept misleading.
  A serial bridge endpoint is needed for live device output and Plot.
- **"Datasheet pages read" / "Registers extracted"** from the mockups are not tracked by the
  backend, so Gate 2 shows the metrics that exist: parts selected, verified, pins mapped,
  missing datasheets, conflicts.
- **Flash rollback** is not implemented by the backend; the Flash card says so.
- RAG ingestion accepts `.pdf`/`.txt` only (`ALLOWED_EXTENSIONS`), so KiCad files must be exported
  to PDF to count as a schematic/BOM. Documents are classified as schematic/BOM by file name.
- Projects that already had a firmware-agent conversation and no Research history keep talking
  to the agent in chat (so existing projects open as they were). Research "multiple idea
  contexts" are not exposed; the chat uses the project's active context.

## Verification status

- `svelte-check`: 0 errors. `vite build`: passes.
- Sign-in screen rendered in the running dev server with no console errors.
- Signed-in flows (chat, research handoff, build, flash, debug, editor) were **not** exercised
  end-to-end here: they need a signed-in account, and flash/debug/detect need physical hardware.
