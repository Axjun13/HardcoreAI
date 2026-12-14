"""Interactive debug sessions: regressions found in the release audit.

* PlatformIO 6 has no ``pio run -O``: overrides go through a copied config (-c).
* The MI dispatcher used to await the stop snapshot inline and deadlock.
* Stack frames arrive as 'frame={...}' strings and were dropped.
* Boards without on-chip debug (Arduino Uno) debug in the built-in AVR simulator.
"""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from services import debug, hardware


def test_config_override_args_rewrites_every_env(tmp_path):
    (tmp_path / "platformio.ini").write_text(
        "[platformio]\ndefault_envs = a\n\n[env:a]\nplatform = ststm32\nupload_protocol = serial\n\n[env:b]\nboard = x\n",
        encoding="utf-8")
    args = hardware.config_override_args(tmp_path, {"upload_protocol": "jlink", "build_type": "debug"})
    assert args[0] == "-c"
    text = Path(args[1]).read_text(encoding="utf-8")
    assert text.count("upload_protocol = jlink") == 2 and text.count("build_type = debug") == 2
    assert "upload_protocol = serial" not in text
    assert "default_envs = a" in text
    # the user's file is untouched
    assert "upload_protocol = serial" in (tmp_path / "platformio.ini").read_text(encoding="utf-8")
    assert "-O" not in args


def test_probe_override_uses_config_file(tmp_path):
    (tmp_path / "platformio.ini").write_text("[env:x]\nplatform = ststm32\nboard = bluepill_f103c8\n", encoding="utf-8")
    args = hardware.probe_override_args(tmp_path, "J-Link")
    assert args[0] == "-c" and "upload_protocol = jlink" in Path(args[1]).read_text(encoding="utf-8")


def test_breakpoint_location_resolves_editor_paths(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.cpp").write_text("", encoding="utf-8")
    loc = debug._breakpoint_location(str(tmp_path), "/src/main.cpp")
    assert loc == (tmp_path / "src" / "main.cpp").resolve().as_posix()
    assert debug._breakpoint_location(str(tmp_path), r"src\main.cpp") == loc
    assert debug._breakpoint_location(str(tmp_path), r"C:\fw\wiring.c") == "C:/fw/wiring.c"


def test_stack_frames_given_as_strings_are_parsed():
    item = 'frame={level="0",addr="0x356",func="loop",file="src/main.cpp",line="11"}'
    assert debug._parse_mi_tuple(item)["frame"]["func"] == "loop"


def test_stop_event_does_not_block_the_dispatcher():
    """A stop record must not wait for the snapshot inside the dispatcher."""
    async def run():
        s = debug.DebugSession("t", ".")
        s._loop = asyncio.get_running_loop()
        started = asyncio.Event()

        async def slow_snapshot():
            started.set()
            await asyncio.sleep(10)
            return {}

        s._build_snapshot = slow_snapshot
        await asyncio.wait_for(s._dispatch({"type": "exec", "class": "stopped", "token": None, "data": {}}), 1)
        await asyncio.wait_for(started.wait(), 1)
        assert s.halted
    asyncio.run(run())


def _avr_toolchain() -> bool:
    try:
        import core.config  # noqa: F401  (backend/.env: where PlatformIO lives)
        from services.debug_probe import avr_gdb
        from services.simulation import avr_sim_part
        return bool(avr_gdb()) and avr_sim_part("ATmega328P") and bool(hardware.ensure_platformio())
    except Exception:
        return False


@pytest.mark.skipif(not _avr_toolchain(), reason="needs PlatformIO's AVR toolchain (avr-gdb, avr-libc)")
def test_uno_debugs_in_the_avr_simulator(tmp_path):
    proj = tmp_path / "uno"
    (proj / "src").mkdir(parents=True)
    (proj / "platformio.ini").write_text(hardware.platformio_ini_for_board("uno"), encoding="utf-8")
    (proj / "src" / "main.cpp").write_text(
        "#include <Arduino.h>\nvolatile unsigned long ticks = 0;\nvoid setup() {}\n"
        "void loop() {\n    ticks++;\n    delay(10);\n}\n", encoding="utf-8")

    async def run():
        s = debug.DebugSession("t", str(proj))

        async def halted():
            await asyncio.sleep(0.3)
            for _ in range(80):
                if s.halted:
                    return
                await asyncio.sleep(0.25)

        snap = await s.start(board="uno")
        assert snap["error"] is None, snap["error"]
        try:
            assert s.simulated
            await halted()
            # the editor sends project-root paths with a leading slash
            await s.set_breakpoint("/src/main.cpp", 5)
            with pytest.raises(RuntimeError):
                await s.set_breakpoint("/src/missing.cpp", 3)
            for _ in range(2):
                await s.continue_exec()
                await halted()
                assert s.stopped_line == 5 and s.stopped_reason == "breakpoint-hit"
            snap = await s.snapshot()
            assert snap["call_stack"] and snap["call_stack"][0]["function"] == "loop"
            assert [r["name"] for r in snap["registers"]][-3:] == ["sreg", "sp", "pc"]
            value = await s._cmd("-data-evaluate-expression ticks")
            assert value["data"]["value"] == "1"
            await s.step_over()
            await halted()
            assert s.stopped_line == 6
        finally:
            await s.stop()

    asyncio.run(run())
    shutil.rmtree(proj / ".pio", ignore_errors=True)
