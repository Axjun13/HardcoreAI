# 11 — Debugging & simulation

*Audit date 2026-12-07.*

## Live debugging ([services/debug.py](../../backend/services/debug.py))
```mermaid
sequenceDiagram
  participant UI
  participant R as debug router
  participant S as DebugSession
  participant O as OpenOCD
  participant G as arm-none-eabi-gdb (MI2)
  participant P as ST-Link
  participant M as MCU (SWD)
  UI->>R: POST /debug/start {board, probe}
  R->>S: get_or_create_session(project_id)
  S->>S: supports_live_debug? find .elf
  S->>O: spawn openocd -f interface/stlink.cfg -f target/<x>.cfg -c "gdb_port 3333"
  O->>P: USB
  P->>M: SWD
  S->>S: sleep 1.5 s, check OpenOCD alive
  S->>G: spawn gdb --interpreter=mi2 firmware.elf
  S->>G: "target extended-remote :3333" (sent via _cmd with MI token N)
  G->>O: GDB RSP over TCP :3333
  S->>G: "monitor reset halt"
  G-->>S: ^done / *stopped (reader thread → queue → asyncio)
  S-->>UI: snapshot (registers, stack, locals)
  UI->>R: GET /debug/stream (SSE) for *stopped/*running events
```
- **Layers:** backend ⇄ GDB via **GDB/MI2** text records (`^done`, `^error`, `*stopped`, `=breakpoint-created`), parsed by `_parse_mi_line/_parse_mi_tuple/_parse_mi_list`. GDB ⇄ OpenOCD via **Remote Serial Protocol** over TCP. OpenOCD ⇄ probe via USB; probe ⇄ MCU via **SWD**.
- Command correlation: incrementing MI token → `asyncio.Future` in `_pending`.
- Concurrency model: one session per project in a module-level dict; reader daemon thread; `run_in_executor` bridge.
- Port **3333 is hard-coded**: two projects debugging at once collide; tcl/telnet ports disabled.
- Only meaningful for SWD/JTAG targets (`supports_live_debug`); AVR boards are refused with an explanation.

## Failure behaviour
OpenOCD missing → error snapshot with install hint; OpenOCD exits early → error snapshot with first 500 chars of its output; no `.elf` → "build first"; GDB command timeout → `_cmd` timeout. Process crash/restart loses the `_sessions` map; orphaned OpenOCD/GDB processes are possible if the backend dies.

## Simulation
**Not implemented.** No QEMU/Renode/Wokwi/emulator code; `PUBLIC_EMULATOR_BASE` env var is unused; git history mentions "emulation scripts" in the first commits but nothing remains. Treat any claim of simulation as false.
