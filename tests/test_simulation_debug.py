"""Phase 4: Renode simulation, serial assertions, read-only debugger tools."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import debug_probe as dp
from services import simulation as sim
from services.serial_expect import check_output, parse_expectations

# -- serial assertions --------------------------------------------------------------------------


def test_serial_expectations():
    out = "boot ok\nhello 0\nhello 1\nhello 2\n"
    result = check_output(out, "boot ok\n/hello \\d+/ x3\n!HardFault")
    assert result["passed"] and len(result["met"]) == 3
    result = check_output(out, "boot ok | hello 9 | !hello 1 | /hello/ x5")
    assert not result["passed"]
    assert result["unmet"] == ["hello 9", "!hello 1", "/hello/ x5 (seen 3)"]
    with pytest.raises(ValueError):
        parse_expectations("/[unclosed/")


# -- simulator ----------------------------------------------------------------------------------


def test_platforms_and_script(tmp_path, monkeypatch):
    assert sim.platform_for("STM32F103C8Tx") and sim.platform_for("stm32f103rb")
    assert sim.platform_for("ATmega328P") is None
    monkeypatch.setenv("RENODE_BIN", "")
    monkeypatch.setenv("RENODE_DIR", str(tmp_path / "none"))
    monkeypatch.setattr(sim.shutil, "which", lambda name: None)
    assert "not installed" in sim.availability("STM32F103C8Tx")
    assert "no simulator model" in sim.availability("ESP32-S2")
    assert "not installed" in sim.availability("ESP32")  # Espressif QEMU missing here
    assert sim._run_for(1) == "00:00:01" and sim._run_for(0.25) == "00:00:00.250000"
    assert sim._run_for(99) == "00:00:10"
    script = sim.build_script(tmp_path / "fw.elf", "STM32F103C8Tx", tmp_path, 0.5)
    assert "stm32f1_rcc.repl" in script and "usart1 CreateFileBackend" in script
    assert 'emulation RunFor "00:00:00.500000"' in script and script.rstrip().endswith("quit")
    gdb = sim.build_script(tmp_path / "fw.elf", "STM32F103C8Tx", tmp_path, 0.5, gdb_port=4444)
    assert "machine StartGdbServer 4444 false" in gdb and "RunFor" not in gdb


def _fake_renode(tmp_path, monkeypatch, log: str, uart: str = ""):
    exe = tmp_path / "renode.exe"
    exe.write_text("")
    monkeypatch.setenv("RENODE_BIN", str(exe))
    monkeypatch.setenv("SIM_WORK_DIR", str(tmp_path / "work"))
    seen = {}

    def fake_run(cmd, **kwargs):
        script = Path(cmd[-1])
        seen["script"] = script.read_text()
        seen["env"] = kwargs["env"]
        if uart:
            (script.parent / "usart1.txt").write_text(uart)
        return SimpleNamespace(stdout=log, stderr="", returncode=0)

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    elf = tmp_path / "fw.elf"
    elf.write_text("elf")
    return elf, seen


def test_run_firmware_reports_output_and_unmodelled(tmp_path, monkeypatch):
    log = ("[WARNING] sysbus: ReadDoubleWord from an unimplemented register ADC1:SR (0x40012400)\n"
           "[WARNING] sysbus: ReadDoubleWord from an unimplemented register ADC1:SR (0x40012400)\n"
           "@@PC\nHAL_Delay\n@@END\n")
    elf, seen = _fake_renode(tmp_path, monkeypatch, log, uart="hello 0\nhello 1\n")
    result = sim.run_firmware(elf, "STM32F103C8Tx", 1.0)
    assert result.status == "passed" and result.pc_symbol == "HAL_Delay" and not result.fault
    assert result.uart == {"usart1": "hello 0\nhello 1\n"}
    assert result.unmodelled == ["ADC1:SR (2 accesses)"]
    # Renode's temp files go to the work folder, not the system TEMP.
    assert seen["env"]["TEMP"].startswith(str(tmp_path / "work"))
    assert not list((tmp_path / "work").iterdir())  # cleaned up
    assert "does not model" in sim.render_result(result)


def test_run_firmware_detects_fault_and_errors(tmp_path, monkeypatch):
    elf, _ = _fake_renode(tmp_path, monkeypatch, "@@PC\nHardFault_Handler\n@@END\n")
    result = sim.run_firmware(elf, "STM32F103C8Tx", 1.0)
    assert result.status == "failed" and result.fault
    elf, _ = _fake_renode(tmp_path, monkeypatch, "There was an error executing command 'sysbus LoadELF'")
    assert sim.run_firmware(elf, "STM32F103C8Tx").status == "error"
    assert sim.run_firmware(tmp_path / "missing.elf", "STM32F103C8Tx").status == "error"
    assert sim.run_firmware(elf, "ESP32-S2").status == "unsupported"


# -- debugger -------------------------------------------------------------------------------------


def test_only_read_only_expressions_are_allowed():
    for ok in ["huart1.Init.BaudRate", "buf[2]", "*(uint32_t *)0x20000000", "sizeof(buf)", "a == b", "p->x"]:
        assert dp.check_expression(ok) == ok
    for bad in ["x = 1", "x >>= 1", "x |= 2", "x++", "--y", "HAL_Delay(5)", "call foo()", "set var x=1", "$pc = 0", "a; b"]:
        with pytest.raises(dp.DebugError):
            dp.check_expression(bad)
    assert dp.read_commands("0x20000000:4", "") == ("0x20000000:4", ["x/4xw 0x20000000"])
    assert dp.read_commands("0x20000000:999", "")[1] == [f"x/{dp.MAX_WORDS}xw 0x20000000"]
    assert dp.read_commands("huart1.Init", "")[1] == ["print huart1.Init"]


def test_svd_register_reads():
    from boards.svd import find_svd

    if find_svd("STM32F103C8Tx") is None:
        pytest.skip("PlatformIO ststm32 SVD files not installed")
    assert dp.read_commands("USART1->BRR", "STM32F103C8Tx") == ("USART1->BRR @0x40013808", ["x/1xw 0x40013808"])
    with pytest.raises(dp.DebugError):
        dp.read_commands("USART1->NOPE", "STM32F103C8Tx")


GDB_OUTPUT = """Breakpoint 1 at 0x8000aca
@@STOP
WWDG_IRQHandler in section .text
Line 112 of "startup.s" starts at address 0x8001600
@@REGS
r0             0x65	101
sp             0x20004f88	0x20004f88
pc             0x8001600	0x8001600 <WWDG_IRQHandler>
xpsr           0x61000003	1627389955
@@BT
#0  0x08001600 in WWDG_IRQHandler ()
#1  <signal handler called>
#2  0x08000cd6 in main () at src/main.c:32
@@LOCALS
No symbol table info available.
@@READ USART1->BRR @0x40013808
0x40013808:	0x00000271
@@FAULT
$1 = 0x3
0xe000ed28:	0x00010000	0x40000000	0x00000000	0x00000000
0x20004f88:	0x00000065	0x20000000	0xb9200050	0x20000001
0x20004f98:	0x20004edb	0x080001f9	0x08000cd6	0x61000000
main + 274 in section .text
Line 32 of "src/main.c" starts at address 0x8000cd6 <main+274> and ends at 0x8000cd8 <main+276>.
@@END
"""


def test_parse_gdb_output_and_decode_fault():
    reads = [("USART1->BRR @0x40013808", ["x/1xw 0x40013808"])]
    result = dp.parse_output(GDB_OUTPUT, reads)
    assert result.status == "ok" and result.stopped_at.startswith("WWDG_IRQHandler")
    assert result.registers["pc"] == "0x8001600"
    assert result.backtrace[-1].endswith("src/main.c:32")
    assert result.reads["USART1->BRR @0x40013808"].endswith("0x00000271")
    fault = result.fault
    assert fault["exception"] == "HardFault"
    assert "UNDEFINSTR: undefined instruction" in fault["causes"]
    assert any(c.startswith("FORCED") for c in fault["causes"])
    assert fault["stacked"]["pc"] == "0x08000CD6" and fault["faulting_line"] == "src/main.c:32"
    text = dp.render(result, "simulation")
    assert "FAULT: HardFault at main + 274" in text and "(src/main.c:32)" in text
    assert dp.parse_output("Connection refused", []).status == "error"


def test_gdb_commands_shape():
    head, fault, tail = dp.gdb_commands(1234, stop_at="HAL_UART_Init", reads=[("x", ["print x"])])
    assert "target remote localhost:1234" in head
    assert head.index("break HAL_UART_Init") < head.index("monitor start") < head.index("continue")
    assert "echo @@STOP\\n" in head and "print x" in head and fault.startswith("if ($xpsr")
    assert tail[-1] == "kill"
    head, _, tail = dp.gdb_commands(1, stop_at="main", hardware=True)
    assert "hbreak main" in head and "monitor start" not in head and tail[-1] == "detach"
    head, _, _ = dp.gdb_commands(1, hardware=True)
    assert "monitor halt" in head


def test_find_gdb_prefers_plain_build(tmp_path, monkeypatch):
    import services.debug as debug
    import services.hardware as hardware

    bin_dir = tmp_path / "toolchain" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("arm-none-eabi-gdb-py.exe", "arm-none-eabi-gdb.exe"):
        (bin_dir / name).write_text("")
    monkeypatch.setattr(hardware, "platformio_packages_dir", lambda: tmp_path)
    monkeypatch.setattr(debug.os, "access", lambda path, mode: True)
    assert Path(debug._find_gdb()).name == "arm-none-eabi-gdb.exe"


# -- agent tools ------------------------------------------------------------------------------------


def _toolbox(monkeypatch):
    from agent.tools import CodingToolbox
    from boards.registry import registry

    tb = CodingToolbox(project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []},
                       files={"src/main.c": {"language": "c", "content": "int main(void){for(;;);}"}},
                       project_id="31", target_board_id="bluepill_f103c8")
    tb.device = registry.get("bluepill_f103c8")
    builds = []

    def fake_build():
        builds.append(1)
        tb._built_signature = tb.source_signature()
        tb._firmware_path = "fw.elf"
        tb.ledger.record("compiled", "passed", "ok")
        return "Build SUCCESS"

    monkeypatch.setattr(tb, "_run_build_and_checks", fake_build)
    monkeypatch.setattr(sim, "availability", lambda mcu: "")
    return tb, builds


def test_simulate_tool_records_the_level(monkeypatch):
    tb, builds = _toolbox(monkeypatch)
    monkeypatch.setattr(sim, "run_firmware", lambda elf, mcu, seconds, **kw: sim.SimResult(
        "passed", "Ran 1 s.", uart={"usart1": "hello 0\nhello 1\n"}, pc_symbol="HAL_Delay"))
    text = tb.simulate(1.0, "hello 0\n!Error")
    assert builds == [1] and "Expected output: ALL MET" in text
    assert tb.ledger.status("simulated") == "passed"
    assert "runs in simulation" in tb.ledger.summary()
    tb.simulate(1.0, "goodbye")
    assert builds == [1] and tb.ledger.status("simulated") == "failed"
    # A code change makes the simulation result out of date.
    tb.ledger.invalidate_after_edit()
    assert tb.ledger.status("simulated") == "not_run"


def test_simulate_tool_when_unavailable(monkeypatch):
    tb, builds = _toolbox(monkeypatch)
    monkeypatch.setattr(sim, "availability", lambda mcu: "Renode is not installed.")
    assert "not available" in tb.simulate()
    assert tb.ledger.status("simulated") == "skipped" and builds == []


def test_inspect_on_board_needs_flash_and_approval(monkeypatch):
    from agent.tools import ConfirmActionException

    tb, _ = _toolbox(monkeypatch)
    assert "flash it first" in tb.inspect_firmware(target="board")
    tb._flashed_signature = tb.source_signature()
    tb._firmware_path = "fw.elf"
    with pytest.raises(ConfirmActionException) as exc:
        tb.inspect_firmware(target="board")
    assert exc.value.action == "debug" and "Allow the debugger to connect" in exc.value.question
    calls = []
    monkeypatch.setattr(dp, "inspect_hardware", lambda *a, **k: calls.append(k) or dp.Inspection("ok", stopped_at="main"))
    tb.user_confirmed_action = "debug"
    assert "stopped in main" in tb.inspect_firmware(target="board", read="USART1->BRR, x")
    assert calls[0]["read"] == ["USART1->BRR", "x"]
    # Approval is single-use.
    with pytest.raises(ConfirmActionException):
        tb.inspect_firmware(target="board")


def test_inspect_in_simulation_records_faults(monkeypatch):
    tb, _ = _toolbox(monkeypatch)
    monkeypatch.setattr(dp, "inspect_simulation", lambda *a, **k: dp.Inspection(
        "ok", stopped_at="HardFault_Handler", fault={"exception": "HardFault", "faulting_line": "src/main.c:9"}))
    assert "FAULT: HardFault" in tb.inspect_firmware()
    assert tb.ledger.status("simulated") == "failed"


def test_yes_after_debug_prompt_grants_debug_only():
    import re

    text = "The agent wants to halt the board ... Allow the debugger to connect to the board?"
    assert "allow the debugger to connect" in text.lower()
    assert not re.search("allow the flash to run", text.lower())


# -- live (opt-in: RUN_SIM_TESTS=1, needs Renode + PlatformIO) --------------------------------------


@pytest.mark.skipif(os.getenv("RUN_SIM_TESTS") != "1", reason="set RUN_SIM_TESTS=1 to run Renode end to end")
def test_live_renode_blink_uart():
    from services import hardware

    main = r'''#include "stm32f1xx_hal.h"
UART_HandleTypeDef h;
int main(void) {
  HAL_Init();
  __HAL_RCC_GPIOA_CLK_ENABLE(); __HAL_RCC_USART1_CLK_ENABLE();
  GPIO_InitTypeDef g = {0}; g.Pin = GPIO_PIN_9; g.Mode = GPIO_MODE_AF_PP; g.Speed = GPIO_SPEED_FREQ_HIGH;
  HAL_GPIO_Init(GPIOA, &g);
  h.Instance = USART1; h.Init.BaudRate = 115200; h.Init.WordLength = UART_WORDLENGTH_8B;
  h.Init.StopBits = UART_STOPBITS_1; h.Init.Parity = UART_PARITY_NONE; h.Init.Mode = UART_MODE_TX;
  HAL_UART_Init(&h);
  for (;;) { HAL_UART_Transmit(&h, (uint8_t *)"tick\r\n", 6, 100); HAL_Delay(50); }
}
void SysTick_Handler(void) { HAL_IncTick(); }
'''
    ini = "[env:bluepill_f103c8]\nplatform = ststm32\nboard = bluepill_f103c8\nframework = stm32cube\n"
    ws = hardware.prepare_shadow_workspace("sim-live-test", {"src/main.c": main, "platformio.ini": ini})
    build = hardware.build_project("sim-live-test", board="bluepill_f103c8", workspace=ws)
    assert build.success, build.output[-800:]
    result = sim.run_firmware(build.firmware_path, "STM32F103C8Tx", 0.5)
    assert result.status == "passed" and check_output(result.output, "tick x3")["passed"]
    snap = dp.inspect_simulation(build.firmware_path, "STM32F103C8Tx", stop_at="HAL_UART_Init",
                                 read=["h.Init.BaudRate", "USART1->BRR"])
    assert snap.status == "ok" and "HAL_UART_Init" in snap.stopped_at
    assert "115200" in snap.reads["h.Init.BaudRate"]


# -- tool-call parsing: a quoted argument over several lines ------------------------------------


def _specs():
    from agent.parser import ToolSpec

    noop = lambda *a, **k: None
    return {
        "simulate": ToolSpec("simulate", "", [("seconds", "float"), ("expect", "str")], noop),
        "write_file": ToolSpec("write_file", "", [("path", "str")], noop, wants_body=True),
    }


def test_multiline_quoted_argument_is_one_call():
    from agent.parser import parse_call

    raw = 'THINK: run it\nCALL simulate(2.0, "BOOT ok\n/tick \\d+/ x3\n!HardFault")\n'
    thought, name, kwargs, body = parse_call(raw, _specs())
    assert name == "simulate" and kwargs["seconds"] == 2.0
    assert kwargs["expect"] == "BOOT ok\n/tick \\d+/ x3\n!HardFault"
    assert check_output("BOOT ok\ntick 1\ntick 2\ntick 3\n", kwargs["expect"])["passed"]
    # Arguments on separate lines.
    _t, _n, kwargs, _b = parse_call('CALL simulate(\n  2,\n  "tick x2"\n)', _specs())
    assert kwargs == {"seconds": 2.0, "expect": "tick x2"}


def test_single_line_call_with_code_body_is_unchanged():
    from agent.parser import parse_call

    raw = 'CALL write_file("src/main.c")\n```c\nint main(void) { HAL_Init(); }\n```'
    _t, name, kwargs, body = parse_call(raw, _specs())
    assert name == "write_file" and kwargs == {"path": "src/main.c"}
    assert body.startswith("```c") and "HAL_Init()" in body


def test_numeric_stop_at_means_seconds(monkeypatch):
    tb, _ = _toolbox(monkeypatch)
    seen = {}
    monkeypatch.setattr(dp, "inspect_simulation", lambda elf, mcu, **k: seen.update(k) or dp.Inspection("ok", stopped_at="main"))
    tb.inspect_firmware(stop_at="0")
    assert seen["stop_at"] == "" and seen["after_seconds"] == 0.5
    tb.inspect_firmware(stop_at="2")
    assert seen["stop_at"] == "" and seen["after_seconds"] == 2.0
    tb.inspect_firmware(stop_at="HAL_UART_Init")
    assert seen["stop_at"] == "HAL_UART_Init"


def test_access_to_nothing_is_a_bus_error_but_unmodelled_peripherals_are_not(tmp_path, monkeypatch):
    log = ("[WARNING] sysbus: [cpu: 0x8000DFA] WriteByte to non existing peripheral at 0xFFFFFFFF, value 0xEF.\n"
           "[WARNING] sysbus: [cpu: 0x8000100] ReadDoubleWord from non existing peripheral at 0x40012400.\n"
           "@@PC\nHAL_Delay\n@@END\n")
    elf, _ = _fake_renode(tmp_path, monkeypatch, log, uart="tick 0\n")
    monkeypatch.setattr(sim, "_source_line", lambda elf, pc: "main (src/main.c:48)")
    result = sim.run_firmware(elf, "STM32F103C8Tx", 1.0)
    assert result.status == "failed" and result.fault
    assert result.bus_errors == [{"pc": "0x8000DFA", "access": "write", "address": "0xFFFFFFFF",
                                  "where": "main (src/main.c:48)"}]
    assert "BusFault" in result.detail and "src/main.c:48" in result.detail
    assert result.unmodelled == ["address 0x40012400 (1 access)"]
