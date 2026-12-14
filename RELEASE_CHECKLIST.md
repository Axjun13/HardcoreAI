# Release checklist — HardcoreAI for Windows

## Build

```powershell
cd frontend; npm run build            # low-memory PC: $env:NODE_OPTIONS="--max-old-space-size=1800"
cd ..; backend\.venv\Scripts\python.exe packaging\windows\build_release.py
# -> ..\hardcoreai-build\HardcoreAI-Setup-<VERSION>.exe
```

- The version comes from `VERSION` (now `1.0.0`). The backend reports it at `/api/health`.
- Nothing is downloaded during the build. The Python runtime is the standalone CPython that `backend\.venv` is built on, and the packages are the venv's.
- Only `SUPABASE_URL`, `SUPABASE_ANON_KEY` and `HARDCOREAI_PROXY_URL` are copied from `backend/.env`. Keys containing SERVICE / SECRET / PASSWORD / API_KEY / DATABASE_URL are refused even if listed.
- The build uses only Windows' own `csc.exe` (.NET Framework 4). No Inno Setup or PyInstaller is needed.

## What the installer does

- It installs per user, with no admin rights, to `%LOCALAPPDATA%\Programs\HardcoreAI`.
- It adds a Start-menu shortcut, an optional desktop shortcut, and an entry in Apps & features.
- User data goes to `%LOCALAPPDATA%\HardcoreAI`: the database, projects, PlatformIO toolchains, the window profile, `logs\` and `launcher.ini`.
- An upgrade replaces only the app's files; user data is untouched. The uninstaller keeps user data unless the user asks to delete it.
- Command line: `Setup.exe /S /D=<folder> /NOLAUNCH`, `Uninstall.exe /S [/PURGE]`.

## Done for 1.0.0 (evidence in TEST_REPORT.md)

- [x] Backend tests pass. The frontend type check and production build pass.
- [x] Release scanned for private keys: none found in the staged files or the frontend bundle.
- [x] Silent install, first start from an empty data folder, restart persistence, upgrade in place, uninstall.
- [x] Process cleanup when the window closes and when the launcher is killed.
- [x] The installed app refuses the development test token.

## Before publishing (needs a person)

- [ ] **Supabase:** add `http://127.0.0.1:62180/` to the allowed redirect URLs, then sign in with Google and with GitHub in the installed app (OPEN-01).
- [ ] **Proxy:** confirm the cloud proxy accepts requests from the desktop app. Run one agent request and one research search signed in (`docs/cloud-integration-checklist.md`, steps 4–6).
- [ ] **Code signing:** sign `HardcoreAI.exe`, `Uninstall.exe` and the setup exe. Unsigned builds trigger SmartScreen (OPEN-03).
- [ ] **Graphical wizard:** run the setup without `/S` once. Check the folder choice, the desktop-shortcut box and "Start when finished" (OPEN-13).
- [ ] **First build on a clean PC:** create a project, pick the Arduino Uno and Build. This downloads PlatformIO and the AVR toolchain (OPEN-14).
- [ ] **Hardware smoke test:** flash and use the serial monitor on one AVR board and one STM32 board with an ST-Link, then record the results in `backend/data/board_hardware_validation.json` (OPEN-07).
- [ ] **Version:** bump `VERSION`; release notes from `BUG_TRACKER.md`.
