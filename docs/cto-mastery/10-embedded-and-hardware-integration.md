# 10 — Embedded & hardware integration

*Audit date 2026-12-07. Depth: initial — protocol-level teaching (SWD, STK500, ESP ROM loader) comes in Module H.*

## Board registry ([boards/registry.py](../../backend/boards/registry.py))
Lookup order: curated `_SEED` (hand-verified: Uno, Nano, Blue Pill, ESP32 dev boards, STM32 Discovery/Nucleo, …) → imported cache `backend/data/boards_cache.json` (from `pio boards --json-output` via `pio_importer.py`; "full catalog" threshold 1,000 boards) → custom boards `boards_custom.json` → `None`. Thread-safe via `threading.Lock`. `Device` ([boards/device.py](../../backend/boards/device.py)) carries: `mcu`, `family`, `core`, `arch` (`arm-stm32 | avr | xtensa | arm-samd | arm-renesas | arduino-generic`), flash/RAM/clock, upload tool parameters (`avrdude_*`, `flash_mode`, `bossac_offset`), `upload_protocol`, `debug_tool`, `supports_live_debug`, `frameworks`, pinout and peripheral counts. STM32 peripheral metadata can be imported from STM32 XML files (`stm32_metadata.py`).

## Detection pipeline ([services/hardware.py](../../backend/services/hardware.py))
| Step | Mechanism |
|---|---|
| ST-Link + STM32 | `probe_connected_chip()`: OpenOCD with candidate target configs, reads the **DBGMCU IDCODE** register at `0xE0042000` (or `0x40015800` for F0/G0/L0) to identify the family |
| Serial ports | `_list_serial_ports()` (PlatformIO device list) |
| ESP chips | `_esptool_chip_probe(port)` |
| AVR boards | `_avrdude_board_probe(port)` (signature read through bootloader) |
| USB IDs | `_usb_vid_pid_candidates()` with `boards/usb_ids.py` tables (genuine vs bridge chips like CH340/CP210x) |
| Workspace hints | `boards/detector.detect_from_workspace` reads `platformio.ini` |
`auto_detect_board` merges candidates; `device_status` is polled by the UI every 5 s (each poll may spawn OpenOCD — see 14).

## Build / flash
- Build: `pio run -d <workspace>` (timeout 600 s). Streaming variant merges stderr into stdout and yields lines.
- Flash: `detect_device(board)` gate → `pio run -d <ws> -t upload` (timeout 180 s). PlatformIO chooses the uploader from `upload_protocol` (stlink→OpenOCD, arduino→avrdude, esptool for ESP32, bossac for SAMD).
- No locking: two concurrent builds of the same project share `.pio/` (race); two flashes to one probe collide.

## Failure behaviour [VERIFIED from code]
| Situation | What happens |
|---|---|
| Board disconnected | `detect_device` → `connected=False` → `FlashResult(reason="no_device")`; agent receives "No device connected — nothing was flashed" |
| Flash fails | `reason="flash_failed"`, return code + output tail |
| PlatformIO missing | auto-provision venv + `pip install platformio`; on failure `returncode 127 "Toolchain unavailable"` |
| Compiler error | `success=False`, full log; agent gets parsed diagnostics; build card shows errors |
| Workspace missing | "Workspace not found — sync project files first." |
| Timeout | rc 124 "Build timed out." / "Flash timed out." |

## Missing capabilities [VERIFIED absent]
Serial monitor backend, simulation/QEMU, flash verification/readback, rollback, multiple probes selection, hardware session isolation/locking.
