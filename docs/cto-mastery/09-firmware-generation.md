# 09 — Firmware generation pipeline

*Audit date 2026-12-07. Depth: initial.*

HardcoreAI produces firmware through **three distinct generators**. Knowing which one ran is the first debugging question.

| Generator | Deterministic? | Entry | Output |
|---|---|---|---|
| 1. Template codegen | Yes | `POST /api/generate-hal` ([hal_generate.py](../../backend/api/routers/hal_generate.py)) and agent tool `generate_hal` | STM32: HAL init files (`hal_codegen.generate_hal_files`, families F1/F4/F7/L4/G4/G0/… in `SUPPORTED_FAMILIES`); Arduino: `src/main.cpp`; ESP-IDF: `src/main.c` |
| 2. Pin header | Yes | `solver._stage_pin_header` → `services/pin_setup.render_pin_header` | `include/board_pins.h` (`PIN_HEADER_PATH`) from research `pin_assignments` (staged as a proposal before the model runs) |
| 3. LLM agent | No | `/agent/stream` | Any file via `write_file`/`file_edit`/… |
| (legacy) netlist generator | Yes | `/api/projects/{id}/generate` → `services/firmware.generate_firmware` | `main.c` from workbench wires; not called by current UI |

## End-to-end lifecycle
```mermaid
flowchart TD
  idea[Research: idea] --> parts[Selected components] --> board[select_board_for_plan]
  board --> verify[verify_component_online: datasheet facts]
  verify --> pins[design_pin_assignments + check_design]
  pins --> handoff[condensed_state / summary]
  handoff --> agent[run_agent_phase prompt: board context + framework guard + component context + pins]
  agent --> pinsh[stage pins.h proposal]
  agent --> files[write_file / generate_hal proposals]
  files --> approve{User Allow?}
  approve -- yes --> put[PUT /files → code_files row → sync_db_to_disk]
  put --> ini[ensure_platformio_ini: template per arch]
  ini --> build["pio run -d workspace"]
  build --> diag[build_diagnostics.parse_build_output → summary to agent]
  diag -- errors --> agent
  build -- ok --> fw[".pio/build/<env>/firmware.{elf,bin,hex}"]
```

## Project configuration
`services/hardware.platformio_ini_for_board` picks a template by `Device.arch`: STM32 (`stm32cube` framework, `upload_protocol`/`debug_tool` stlink), AVR (arduino), ESP (arduino or espidf), SAMD, generic Arduino. `persist_platformio_content` keeps the DB row, the root file on disk, and `projects.board_id` aligned when the user edits `platformio.ini`. `sync_disk_to_db` also lets an externally edited `platformio.ini` change the project board.

## Validation that exists
Framework/board mismatch refusals, C-likeness check, truncation guard, build error parsing (`Diagnostic` with file/line/severity; signature set for loop detection), memory size parsing from PlatformIO output (RAM/Flash %).

## Validation that does NOT exist [VERIFIED absent]
No static analysis (cppcheck/clang-tidy/MISRA), no unit tests for firmware, no simulation/HIL, no review of `platformio.ini` keys the agent sets, no sandbox around `pio run`.
