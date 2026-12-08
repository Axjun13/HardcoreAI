import sys
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from api.routers.hal_codegen import generate_hal_files  # noqa: E402
from services.hal_msp import render_msp_init  # noqa: E402


def _p(*ids):
    return [{"id": i, "label": i.upper(), "mode": "", "params": {}} for i in ids]


def test_f4_uart_and_i2c_get_clocks_and_alternate_functions_from_the_pin_map():
    pins = [
        {"bus": "I2C1", "signal": "I2C_SDA", "board_pin": "PB9"},
        {"bus": "I2C1", "signal": "I2C_SCL", "board_pin": "PB8"},
    ]
    files = generate_hal_files("nucleo_f446re", _p("rcc", "gpio", "usart2", "i2c1"), pin_assignments=pins)
    msp = files["src/hal/msp_init.c"]
    assert "void HAL_UART_MspInit(UART_HandleTypeDef *handle)" in msp
    assert "handle->Instance == USART2" in msp
    assert "gpio.Pin = GPIO_PIN_2 | GPIO_PIN_3;" in msp
    assert "gpio.Alternate = GPIO_AF7_USART2;" in msp
    assert "__HAL_RCC_I2C1_CLK_ENABLE();" in msp
    assert "gpio.Pin = GPIO_PIN_8 | GPIO_PIN_9;" in msp  # from the pin map, not the PB6/PB7 default
    assert "GPIO_MODE_AF_OD" in msp and "gpio.Alternate = GPIO_AF4_I2C1;" in msp
    # The old, broken pinmux hook is gone.
    assert "MX_PinMux_Init" not in files["src/hal/main_init.c"]


def test_f1_uses_afio_remap_instead_of_af_numbers():
    pins = [
        {"bus": "I2C1", "signal": "I2C_SDA", "board_pin": "PB9"},
        {"bus": "I2C1", "signal": "I2C_SCL", "board_pin": "PB8"},
    ]
    msp = generate_hal_files("bluepill_f103c8", _p("rcc", "gpio", "usart1", "i2c1"), pin_assignments=pins)["src/hal/msp_init.c"]
    assert "__HAL_AFIO_REMAP_I2C1_ENABLE();" in msp
    assert ".Alternate" not in msp
    assert "GPIO_MODE_INPUT" in msp  # USART1 RX on F1


def test_no_bus_peripherals_means_no_msp_file():
    files = generate_hal_files("nucleo_f446re", _p("rcc", "gpio"))
    assert "src/hal/msp_init.c" not in files


def test_unsupported_family_explains_instead_of_guessing():
    files, notes = render_msp_init(family="STM32G0", hal_header="stm32g0xx_hal.h", mcu="STM32G071",
                                   instances=["USART2"])
    assert files == {}
    assert "not generated for STM32G0" in notes[0]


def test_agent_build_compiles_staged_edits_in_a_shadow_copy(tmp_path, monkeypatch):
    from agent.tools import CodingToolbox
    from services import hardware

    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "main.c").write_text("old", encoding="utf-8")
    (project / "src" / "gone.c").write_text("delete me", encoding="utf-8")
    (project / ".pio").mkdir()
    (project / ".pio" / "big.o").write_text("x", encoding="utf-8")
    monkeypatch.setattr(hardware, "workspace_dir", lambda project_id: project)
    monkeypatch.setattr(hardware, "AGENT_BUILDS_DIR", tmp_path / "shadows")

    seen = {}

    def fake_build(project_id, workspace=None):
        seen["workspace"] = workspace
        seen["files"] = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file())
        seen["main"] = (workspace / "src" / "main.c").read_text(encoding="utf-8")
        return SimpleNamespace(output="", success=True, returncode=0, duration_s=0.1, firmware_path=None)

    monkeypatch.setattr(hardware, "build_project", fake_build)
    tb = CodingToolbox(
        project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []},
        files={"src/main.c": {"language": "c", "content": "old"}, "src/gone.c": {"language": "c", "content": "delete me"}},
        project_id="42", auto_approve=True,
    )
    tb.files["src/main.c"] = {"language": "c", "content": "new"}
    tb.files["include/board_pins.h"] = {"language": "c", "content": "#pragma once"}
    del tb.files["src/gone.c"]

    assert "Build SUCCESS" in tb.build()
    assert seen["workspace"] == tmp_path / "shadows" / "42"
    assert seen["main"] == "new"
    assert seen["files"] == ["include/board_pins.h", "src/main.c"]
    # The user's real project folder is untouched.
    assert (project / "src" / "main.c").read_text(encoding="utf-8") == "old"
    assert (project / "src" / "gone.c").exists()
    assert not (project / "include").exists()


def test_shadow_copy_never_writes_outside_its_folder(tmp_path, monkeypatch):
    from services import hardware

    monkeypatch.setattr(hardware, "workspace_dir", lambda project_id: tmp_path / "missing")
    monkeypatch.setattr(hardware, "AGENT_BUILDS_DIR", tmp_path / "shadows")
    shadow = hardware.prepare_shadow_workspace("7", {"../../escape.c": "bad", "src/ok.c": "good"})
    assert (shadow / "src" / "ok.c").read_text(encoding="utf-8") == "good"
    assert not (tmp_path / "escape.c").exists()
