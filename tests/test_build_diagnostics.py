"""Build output becomes a short, structured diagnosis with known fixes."""

from types import SimpleNamespace

from agent.tools import Toolbox
from services.build_diagnostics import parse_build_output, summarize_build

LOG = """
Compiling .pio/build/disco_f407vg/src/main.o
src/main.c:3:10: fatal error: Adafruit_BME280.h: No such file or directory
src/main.c:12:5: error: 'GPIO_PIN_5' undeclared (first use in this function)
src/main.c:12:5: error: 'GPIO_PIN_5' undeclared (first use in this function)
src/sensors.c:40:9: warning: unused variable 'x' [-Wunused-variable]
src/main.c:20:3: warning: implicit declaration of function 'bme_read' [-Wimplicit-function-declaration]
/usr/bin/ld: main.c:(.text.main+0x1c): undefined reference to `HAL_SPI_Init'
/usr/bin/ld: main.c:(.text.main+0x2c): undefined reference to `sensor_poll'
RAM:   [=         ]  10.2% (used 2088 bytes from 20480 bytes)
Flash: [==========]  96.3% (used 63120 bytes from 65536 bytes)
*** [.pio/build/disco_f407vg/firmware.elf] Error 1
"""


def test_errors_are_deduplicated_with_known_fixes():
    diagnosis = parse_build_output(LOG)
    messages = [e.message for e in diagnosis.errors]

    assert messages.count("'GPIO_PIN_5' undeclared (first use in this function)") == 1
    fixes = {e.message: e.fix for e in diagnosis.errors}
    assert "adafruit/Adafruit BME280 Library" in fixes["Adafruit_BME280.h: No such file or directory"]
    assert "stm32f4xx_hal.h" in fixes["'GPIO_PIN_5' undeclared (first use in this function)"]
    assert "HAL_SPI_MODULE_ENABLED" in fixes["undefined reference to HAL_SPI_Init"]
    assert "never defined" in fixes["undefined reference to sensor_poll"]
    assert diagnosis.size["Flash"]["percent"] == 96.3
    assert len(diagnosis.warnings) == 2


def test_summary_shows_code_context_and_size_warning():
    files = {"src/main.c": {"content": "\n".join(f"line {n}" for n in range(1, 30))}}
    summary = summarize_build(success=False, output=LOG, files=files)

    assert "> 12 | line 12" in summary.replace("   ", " ").replace("  ", " ")
    assert "Flash: 96.3%" in summary and "nearly full" in summary
    assert "Likely fix:" in summary
    assert len(summary) < len(LOG) * 3


def test_flash_overflow_is_an_error():
    log = "region `FLASH' overflowed by 1234 bytes\ncollect2: error: ld returned 1 exit status"
    diagnosis = parse_build_output(log)

    assert any("FLASH overflowed by 1234 bytes" in e.message for e in diagnosis.errors)


def _toolbox():
    return Toolbox(project_name="p", problem="", catalogue={}, workbench={"components": [], "wires": []}, files={})


def _result(success, output):
    return SimpleNamespace(success=success, output=output, returncode=0 if success else 1, duration_s=1.0, firmware_path=None)


def test_same_errors_after_a_fix_stop_the_build_loop():
    toolbox = _toolbox()
    first = toolbox._build_report(_result(False, LOG))
    second = toolbox._build_report(_result(False, LOG))

    assert "STOP:" not in first
    assert "STOP: the same errors came back" in second


def test_three_different_failures_in_a_row_stop_the_build_loop():
    toolbox = _toolbox()
    reports = [
        toolbox._build_report(_result(False, f"src/main.c:{n}:1: error: problem {n}"))
        for n in (1, 2, 3)
    ]

    assert "STOP:" not in reports[1]
    assert "failed 3 times in a row" in reports[2]
    ok = toolbox._build_report(_result(True, "RAM: [=] 1.0% (used 10 bytes from 1000 bytes)"))
    assert "STOP" not in ok and toolbox._failed_builds == 0
