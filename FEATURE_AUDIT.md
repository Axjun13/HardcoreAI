# Feature audit — IDE, v1.0.0

How each user-facing feature was checked for the release (2026-12-13/14).

- **UI** = clicked through in the browser against an isolated test backend (local database, test sign-in)
- **API** = exercised over HTTP, including against the *installed* runtime from the setup exe
- **Tests** = automated tests in `tests/`
- **Not checked** = no evidence either way. It is not counted as working.

No feature was tested on real hardware (see OPEN-07 in `BUG_TRACKER.md`).

| Area | Feature | Status | Evidence / notes |
|---|---|---|---|
| Start | Sign-in (Google / GitHub via Supabase) | Not checked in the installed app | Sign-in page renders; a real sign-in needs a user account (OPEN-01) |
| Start | Onboarding | Works | UI |
| Projects | Create, open, "last opened" marker | Works | UI, API, Tests |
| Projects | Rename, delete | Works | API, Tests (`test_local_database.py`) |
| Projects | Project limit dialog | Works | Tests (403 at the limit) |
| Projects | Import an existing folder | Not checked | — |
| Projects | Backend unreachable | Fixed (BUG-019) | Shows an error with "Try again" instead of an empty list |
| Projects | Reload returns to the Projects page | By design | The last project is offered as "last opened" |
| Boards | Picker with 1,252 boards, support badge, "Any support" filter | Works | UI, API (installed runtime) |
| Boards | Unsupported boards disabled with the reason | Works | UI, Tests |
| Boards | Board detail with compatibility report | Works | API, Tests |
| Editor | File tree, open/edit/save | Works | UI, API |
| Editor | Path safety on save | Fixed (BUG-022) | Tests, API on the installed runtime (400) |
| Editor | Build-error squiggles | Works; stale markers fixed (BUG-016) | UI for the squiggle; fix type-checked only |
| Build | Rebuild (success and failure), Build log, Problems tab | Works | UI (Arduino Uno) |
| Build | Representative compiles | 5 boards OK | `scripts/validate_boards.py --compile`: uno, megaatmega2560, leonardo, nanoatmega328, bluepill_f103c8 |
| Upload | Flash without a board attached | Works (clear message) | API: `reason: no_device` and a plug-in hint |
| Upload | Flash to a real board | Not checked | No hardware |
| Serial | Port list, open a missing port | Works (clear message) | API |
| Serial | Monitor with a real board | Not checked | No hardware |
| Debug | AVR boards without on-chip debug → built-in simulator | Works (new) | UI: start, run to `main`, gutter breakpoint, Continue hits it, Step over, call stack, Stop; no processes left. Tests |
| Debug | Pause | Added (BUG-018) | Button appears while running; the pause command was not exercised live |
| Debug | Hardware probes (ST-Link, J-Link, CMSIS-DAP) | Not hardware-verified | Unit tests; probe config fixed (BUG-029) |
| Simulation | Renode / AVR / QEMU runs | Works | Tests; see `AI_UPGRADE_STATUS.md` |
| AI | Chat, agent runs, research mode | Not checked live in this pass | Contract tests only. Live runs use the paid cloud model, which was not run (see `AI_UPGRADE_STATUS.md`) |
| AI | Agent file writes | Path guard added (BUG-024) | — |
| Libraries | Discover / Installed | Not checked live | Placeholder "Updates" tab removed (BUG-020) |
| Documents | Datasheet upload / RAG search | Tests only | `tests/test_rag_*` |
| Git panel | History, commit | Not checked | Needs git on PATH (OPEN-05) |
| Errors | Error messages | In-app notifications (BUG-021) | Not visually checked |
| Desktop app | Launcher: start, health wait, app window, tray | Works | Clean-install test: healthy in 12.9–13.6 s |
| Desktop app | Cleanup when the window closes | Works | 0 processes left |
| Desktop app | Cleanup when the launcher crashes | Works | Backend gone within 3 s (job object) |
| Desktop app | Data in `%LOCALAPPDATA%\HardcoreAI`, kept on upgrade and uninstall | Works | Clean-install test |
| Installer | Silent install, upgrade in place, uninstall | Works | Clean-install test |
| Installer | Graphical wizard | Not checked | OPEN-13 |

## Disabled or removed because they were not real

- Library Manager "Updates" tab: it was a "coming soon" placeholder (BUG-020).
- Debug on boards with neither on-chip debug nor a simulator: refuses with an explanation of why. That message was already there.
