# Bug tracker — v1.0.0 release audit

Bugs found while auditing for the Windows release (2026-12-13/14). "Verified" says
how the fix was checked; a fix without a test says so. This is not a claim that
no other bugs exist.

## Fixed

| ID | Area | Bug | Fix | Verified |
|---|---|---|---|---|
| BUG-001 | Boards | Board catalogue empty on a fresh data folder: the registry read its cache before the folder was seeded | `core/paths.py` seeds on first import | `tests/test_local_database.py` (≥1,200 boards on an empty data dir); clean install showed 1,252 |
| BUG-002 | Boards | `pio boards` failed: PlatformIO treats any `backend/boards/*.json` as custom board manifests | Validation files moved to `backend/data/` | `scripts/validate_boards.py --compile` runs |
| BUG-003 | Boards | Imported boards without `pio_platform` could not generate a project | `registry._fill_platform` fills it from the import or the arch | `tests/test_board_compatibility.py` |
| BUG-004 | Boards | Arduino-only STM32 boards (Portenta, Opta, Nicla…) got the STM32Cube template | `device.uses_arduino_framework` | `tests/test_board_compatibility.py` |
| BUG-005 | Boards | Renesas (UNO R4) boards got the wrong project template | Arduino template branch covers `arm-renesas` | `tests/test_board_compatibility.py` |
| BUG-006 | Hardware | Device detection crashed (None passed to OpenOCD) for STM32 boards without an OpenOCD target | Serial detection path when there is no target | `tests/test_board_compatibility.py` |
| BUG-007 | Hardware | Mojibake ("â€”") in the generated `platformio.ini` header | Encoding fixed | `tests/test_board_compatibility.py` (ini generation for every board) |
| BUG-008 | Boards | One STM32F1 compile marked every STM32 board "verified" | Verification per toolchain variant (series / AVR core) | `tests/test_board_compatibility.py` |
| BUG-009 | Boards | 38 boards "unsupported" with no reason given | Every non-full status carries a reason | `tests/test_board_compatibility.py` |
| BUG-010 | Frontend | Device status polled a hard-coded `127.0.0.1:62018`; elsewhere the 401 triggered a sign-in refresh loop | Uses the backend URL | e2e UI run |
| BUG-011 | Data | Projects and conversations were read from cloud tables by the browser; nothing persisted locally | Backend endpoints on the local SQLite database | `tests/test_local_database.py`, clean-install API test |
| BUG-012 | Data | Two parallel "create project" requests could pass the free project limit | Per-user lock around count + insert | `tests/test_local_database.py` (limit) |
| BUG-013 | Admin | Admin routes answered on a local install | 404 when the database is local | `tests/test_local_database.py` |
| BUG-014 | Debug | Stray `print("[DEBUG STEP32]…")` in the debug router | Removed | — |
| BUG-015 | Tests | Smoke tests wrote projects into the real `%LOCALAPPDATA%\HardcoreAI\projects` | `HARDCOREAI_PROJECTS_DIR` for tests | test runs leave it untouched |
| BUG-016 | Editor | Build-error squiggles stayed on the old lines after the file was edited | Markers hidden for an edited file until the next build | type check only; **not re-checked in the UI** |
| BUG-017 | Debug UI | Continue/Step errors were swallowed; the panel stayed on "Running" | Error logged, panel returns to halted | type check; failure path not exercised live |
| BUG-018 | Debug UI | No way to pause a running target | Pause button (+ `POST /debug/pause`) | button shown while running (UI); the pause command itself **not exercised live** |
| BUG-019 | Projects | Backend unreachable → "No projects yet", looking like data loss | Error message with "Try again" | type check; **not re-checked in the UI** |
| BUG-020 | Libraries | "Updates — coming soon" placeholder tab | Tab removed | type check |
| BUG-021 | UI | Errors shown with blocking `alert()` boxes (16 places) | In-app notifications (`lib/toast.ts`) | type check, production build; **not visually checked** |
| BUG-022 | **Security** | File save API accepted `../../x`: wrote outside the project folder | `core/safe_paths.py`; API returns 400; disk sync skips unsafe paths | `tests/test_safe_paths.py`, `tests/test_local_database.py`, clean-install API test |
| BUG-023 | **Data loss** | Saving into a git-backed project folder deleted every file the IDE did not know, incl. the user's own files and `.pio` build output | Only git-tracked files are removed; build folders ignored | `tests/test_safe_paths.py` |
| BUG-024 | Agent | File paths proposed by the AI agent were not validated | Unsafe paths skipped and logged | covered through the sync guard; no direct test |
| BUG-025 | Debug | The debug-build config file was imported into the project's files | Written under the data folder; `.pio` ignored by the disk→DB sync | `tests/test_debug_session.py` |
| BUG-026 | **Security** | The installed app would accept the development test token if `ALLOW_TEST_TOKEN` was set | Refused when `HARDCOREAI_PACKAGED=1`; launcher strips the variable | `tests/test_packaged_security.py`; installed app answered 401 |
| BUG-027 | RAG | Embedding model cached in the system temp folder (re-downloads, fails offline) | Cache in the data folder; bundled model seeded | clean install: `data/models` seeded |
| BUG-028 | Packaging | First-run PlatformIO setup needs `python -m venv`, which an embeddable Python lacks | Release ships the full standalone CPython (has `venv`, `ensurepip`, Tk) | installed runtime imports `venv`, `ensurepip`, `tkinter` |
| BUG-029 | Hardware | PlatformIO 6 has no `pio run -O`: probe overrides (J-Link/CMSIS-DAP upload and debug) failed | Overrides via a generated config (`-c`) | `tests/test_debug_session.py`, `tests/test_configurator_hal_and_probe.py` |
| BUG-030 | Packaging | Silent uninstall exited with -1 (the temporary copy killed the original) | Original exits; the copy waits for it | clean-install test: exit 0, everything removed |
| BUG-031 | Debug | GDB/MI dispatcher awaited the stop snapshot inline: every command after a stop timed out | Snapshot built in its own task | `tests/test_debug_session.py` |
| BUG-032 | Debug | Line breakpoints never bound: a normal Build has no line tables | A debug build (`build_type = debug`) before each session | `tests/test_debug_session.py` (real AVR session) |
| BUG-033 | Debug | Call stack always empty (MI frames arrive as strings) | Parsed | `tests/test_debug_session.py`, UI |
| BUG-034 | Debug | Breakpoints set from the editor (`/src/main.cpp`) never hit, yet reported success | Path resolved in the project; GDB errors → HTTP 400 | `tests/test_debug_session.py`, UI |
| BUG-035 | Debug | Boards without on-chip debug (Uno, Nano, Mega…) could not debug at all | Debug runs them in the built-in AVR simulator | `tests/test_debug_session.py`; UI: start, breakpoint hit, step, stop, no processes left |
| BUG-036 | Debug UI | Halt location shown as a full Windows path; a halt in the Arduino core's `main.cpp` opened the user's `main.cpp` | File matched by project-relative path | UI |
| BUG-037 | AI | Every AI request in the installed app failed: the private Vercel proxy's provider refused it ("The LLM provider rejected the request") | The desktop app now uses this repo's own AI gateway on Render (`/api/llm`, `/api/search`); needs the Render deploy | `tests/test_llm_gateway.py` (stubbed provider); live check pending deploy |
| BUG-038 | AI | A refused request was retried 6 times (~25 s) before the error showed | Gateway refusals (bad key, unknown model, quota) are final; only outages retry | `tests/test_llm_gateway.py` |
| BUG-039 | Documents | Uploaded files showed "Processing..." forever next to "Ready"; the list never knew the indexing state | Backend reports indexing / ready (with chunk count) / failed (with reason) / no text; the list refreshes while indexing | `tests/test_rag_document_status.py`; UI: upload → Ready, 3 chunks |
| BUG-040 | Research | When the model was unavailable, "Here's what I'll research" showed the user's messages glued together as a plan | Says the model is unavailable and lists the user's messages separately | `tests/test_idea_confirmation_message.py` |
| BUG-041 | Research | "Free research prompts 9 / 8" | Shows at most 8 / 8 and "All free research prompts are used" (research continues, by design) | UI |
| BUG-042 | Packaging | Uninstall left the app window (Edge, own profile) open; it locked the data folder so `/PURGE` left it behind | The uninstaller finds and closes the window's processes, then retries the delete | install test: 15 window processes → 0, all data removed |
| BUG-043 | UI | No app icon: the page linked a missing `/favicon.svg` (window and taskbar showed a globe) | Company logo as favicon, web manifest, .exe icon, installer header, in-app marks | UI; installed app serves the icons; exe icon checked |

## Open (known, not fixed)

| ID | Area | Issue | Notes |
|---|---|---|---|
| OPEN-01 | Sign-in | The installed app signs in at `http://127.0.0.1:62180/`; that redirect URL must be allowed in Supabase | **Resolved 2026-12-14:** the owner signed in to the installed app and used it |
| OPEN-02 | Product | Free-tier limits live in the local database, which the user can edit | Product decision |
| OPEN-03 | Packaging | Installer and exes are not code-signed: Windows SmartScreen warns "unknown publisher" | Needs a code-signing certificate |
| OPEN-04 | Debug | In the AVR simulator, Continue stops after 2 simulated seconds, which takes several real seconds | Documented in the debug log message |
| OPEN-05 | Projects | Without git on PATH (a clean PC) project creation skips the git repository | Error is caught; how the Git panel then behaves **was not checked** |
| OPEN-06 | Boards | Compile verification covers only the AVR (Arduino) and STM32F1 (Cube) toolchains; 10 variants were skipped as not installed | Their boards stay "partial" until compiled |
| OPEN-07 | Hardware | 0 boards validated on real hardware | Hardware testing was declined for this pass |
| OPEN-08 | Build | The frontend production build needs > 2 GB of free commit memory | On a low-memory PC: `NODE_OPTIONS=--max-old-space-size=1800` |
| OPEN-09 | UI | Board-picker search box does not take focus when opened | Minor |
| OPEN-10 | UI | 3 accessibility warnings from svelte-check (form labels) | Minor |
| OPEN-11 | Packaging | The app window needs Microsoft Edge; without it the default browser opens and the app runs from the tray | By design |
| OPEN-12 | Packaging | Fixed port 62180 (change in `%LOCALAPPDATA%\HardcoreAI\launcher.ini`); sign-in redirect is tied to it | See OPEN-01 |
| OPEN-13 | Packaging | The graphical setup wizard was not exercised; tests used silent mode | Manual check in the release checklist |
| OPEN-14 | Packaging | First-run toolchain download + build inside the installed app not exercised | Needs approval to download PlatformIO packages |
| OPEN-15 | Packaging | The installer (243 MB) ships the whole backend venv, incl. test tools and large transitive dependencies (e.g. `kubernetes` via chromadb) | Trimming needs an import audit |
