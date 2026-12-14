# Test report — v1.0.0 (2026-12-14)

Everything below was run on the development PC (Windows 11, 16 GB RAM). Nothing was run on hardware. Nothing listed as "not run" was run.

## Automated tests

| Suite | Result |
|---|---|
| Backend + integration (`pytest tests`) | **1,896 passed, 2 skipped, 0 failed** (re-run 2026-12-14 after the Render gateway, logo, document-status and palette changes) |
| Frontend type check (`svelte-check --threshold error`) | 0 errors, 3 warnings (accessibility, OPEN-10) |
| Frontend production build (`vite build`) | passes, but only with the Node heap capped at 1.8 GB on this PC (OPEN-08) |

New regression tests from this audit:
- `test_debug_session.py` includes a real AVR simulator session: breakpoint hits, a variable read, step over, call stack.
- `test_safe_paths.py`
- `test_packaged_security.py`
- `test_local_database.py` gained file-path cases.
- `test_board_compatibility.py` checks project generation against `platformio.ini` for every board that is not unsupported.

## Boards (`backend/scripts/validate_boards.py`)

- **Static checks** cover all 1,252 boards: 177 full, 901 partial, 136 experimental, 38 unsupported. Every non-full status carries a reason (`BOARD_COMPATIBILITY_MATRIX.md`).
- **Representative compiles** (PlatformIO, real toolchains):
  - Passed: uno, megaatmega2560, leonardo, nanoatmega328, bluepill_f103c8.
  - Those 5 cover 126 AVR boards and 51 STM32F1 boards.
  - Skipped: 10 toolchain variants not installed on this PC (OPEN-06).
- **Hardware validation:** 0 boards.

## UI run (browser, isolated test backend)

These steps were clicked through and worked:
- Onboarding, then create and open a project.
- Board picker: badges and filter; select the Arduino Uno.
- Edit, Rebuild (success and failure), the Problems tab, error squiggles.
- **Debug on the Uno in the AVR simulator:**
  - The session starts halted in `main()`.
  - A gutter breakpoint on `loop()` line 11 is hit after Continue.
  - Call stack shows `loop` → `main`.
  - Step over lands on line 12, with the current-line highlight and the breakpoint glyph.
  - Stop leaves no avr-gdb processes.

## Clean-install test (the built `HardcoreAI-Setup-1.0.0.exe`, 243 MB)

**Setup:** a test folder on E:, user data in an empty folder (`HARDCOREAI_USER_DIR`), and PATH reduced to the Windows system folders (no Python, Node or git).

| Check | Result |
|---|---|
| Silent install | exit 0, 123 s; files, shortcuts and the Apps & features entry created |
| First start from an empty data folder | healthy in 13.6 s; seed data copied, database created, Edge app window opened |
| Installed UI | sign-in page renders |
| Development test token | refused (401) |
| Close the app window | launcher, backend and window processes all gone |
| Kill the launcher (crash) | backend gone within 3 s |
| Installed runtime over HTTP: create project, 1,252 boards with statuses, Uno "full", save file and conversation | all 200 |
| Path traversal on file save | 400 |
| Serial port list / flash with no board | 200 / `no_device` |
| Restart: projects, conversation, saved file | all kept |
| Runtime modules: `tkinter` 8.6, OpenSSL 3.5.6, `venv`, `ensurepip` | present |
| Upgrade in place (`/S` again) | exit 0, same folder, 34/34 user-data files kept |
| Silent uninstall | exit 0; app folder, registry entry, shortcuts and the temporary uninstaller copy removed; user data kept |

**Note on the Python runtime:** the approved python.org 3.12.10 embeddable was downloaded and its signature verified. It was **not shipped**, because it cannot create the virtual environment that first-run PlatformIO setup needs (BUG-028). The release ships the standalone CPython 3.12.13 already on this PC, the one the backend venv is built on.

## Not run

- Sign-in in the installed app (OPEN-01).
- The graphical setup wizard (OPEN-13).
- First-run toolchain download and build in the installed app (OPEN-14).
- Live AI chat, agent and research runs: these use the paid cloud model.
- Hardware flashing, serial and debugging.
- Library install.
- Folder import.
- Git panel.
