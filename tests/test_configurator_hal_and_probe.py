import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from api.routers.hal_codegen import generate_hal_files  # noqa: E402
from services import hardware  # noqa: E402
from services.hal_params import HALConfigError  # noqa: E402


def _p(pid, mode="", **params):
    return {"id": pid, "mode": mode, "params": params}


def test_peripheral_params_reach_the_generated_code():
    files = generate_hal_files("nucleo_f446re", [
        _p("usart2", "Asynchronous", BaudRate="9600", Parity="Even", StopBits="2"),
        _p("spi1", "Full-Duplex Slave", Prescaler="32", CPOL="High", CPHA="2 Edge"),
        _p("i2c1", "I2C", SpeedMode="Fast (400 kHz)"),
        _p("tim2", "Up Counter", Prescaler="83", CounterPeriod="4999"),
    ])
    uart = files["src/hal/uart2_init.c"]
    assert "BaudRate     = 9600;" in uart and "UART_PARITY_EVEN" in uart and "UART_STOPBITS_2" in uart
    spi = files["src/hal/spi1_init.c"]
    assert all(x in spi for x in ("SPI_MODE_SLAVE", "SPI_BAUDRATEPRESCALER_32", "SPI_POLARITY_HIGH", "SPI_PHASE_2EDGE"))
    assert "ClockSpeed      = 400000;" in files["src/hal/i2c1_init.c"]
    tim = files["src/hal/tim2_init.c"]
    assert "Prescaler         = 83;" in tim and "Period            = 4999;" in tim
    assert "HAL_TIM_Base_Init(&htim2);" in tim and "PWM" not in tim.split("Period")[1]


def test_defaults_are_unchanged_without_params():
    files = generate_hal_files("nucleo_f446re", [_p("usart2"), _p("tim1", "PWM Generation", Prescaler="auto")])
    assert "BaudRate     = 115200;" in files["src/hal/uart2_init.c"]
    tim = files["src/hal/tim1_init.c"]
    assert "/ 1000000UL) - 1;" in tim and "HAL_TIM_PWM_ConfigChannel(&htim1" in tim and "oc.Pulse      = 500;" in tim


@pytest.mark.parametrize("params", [
    {"BaudRate": "fast"}, {"BaudRate": "5"}, {"Parity": "Mark"},
])
def test_bad_uart_params_are_rejected(params):
    with pytest.raises(HALConfigError):
        generate_hal_files("nucleo_f446re", [_p("usart2", **params)])


def test_spi_prescaler_must_be_power_of_two():
    with pytest.raises(HALConfigError, match="power of two"):
        generate_hal_files("nucleo_f446re", [_p("spi1", Prescaler="12")])


def test_pin_editor_pins_drive_msp_and_user_gpio():
    pins = [
        {"pin": "PA9", "signal": "USART1_TX", "mode": "Alternate Function"},
        {"pin": "PA10", "signal": "USART1_RX", "mode": "Alternate Function"},
        {"pin": "PB0", "signal": "GPIO_Output", "mode": "Output Push Pull", "label": "Pump relay", "speed": "Very High"},
        {"pin": "PC0", "signal": "GPIO_Input", "mode": "Input Floating", "pull": "Pull-up", "label": "Pin 8"},
    ]
    files = generate_hal_files("nucleo_f446re", [_p("usart1")], pins=pins)
    msp = files["src/hal/msp_init.c"]
    assert "GPIO_PIN_9 | GPIO_PIN_10" in msp and "GPIO_AF7_USART1" in msp
    user = files["src/hal/user_pins.c"]
    assert "GPIO_MODE_OUTPUT_PP" in user and "GPIO_SPEED_FREQ_VERY_HIGH" in user
    assert "GPIO_MODE_INPUT" in user and "GPIO_PULLUP" in user
    header = files["src/hal/user_pins.h"]
    assert "#define PUMP_RELAY_PIN  GPIO_PIN_0" in header and "#define USER_PC0_PORT GPIOC" in header
    main = files["src/hal/main_init.c"]
    assert "MX_User_Pins_Init();" in main and '#include "hal/user_pins.h"' in main


def test_f1_has_no_very_high_gpio_speed():
    files = generate_hal_files("bluepill_f103c8", [_p("gpio")], pins=[
        {"pin": "PB12", "signal": "GPIO_Output", "mode": "Output Push Pull", "speed": "Very High", "label": "LED"},
    ])
    assert "GPIO_SPEED_FREQ_HIGH" in files["src/hal/user_pins.c"]
    assert "VERY_HIGH" not in files["src/hal/user_pins.c"]


def test_no_user_pins_means_no_user_pins_file():
    files = generate_hal_files("nucleo_f446re", [_p("gpio")], pins=[])
    assert "src/hal/user_pins.c" not in files
    assert "MX_User_Pins_Init" not in files["src/hal/main_init.c"]


def test_probe_names_and_upload_overrides(tmp_path):
    assert hardware.normalize_probe("J-Link") == "J-Link"
    assert hardware.normalize_probe("cmsis-dap") == "CMSIS-DAP"
    assert hardware.normalize_probe("ST-Link V2") == "ST-Link V2"
    assert hardware.normalize_probe("stlink") == "ST-Link V2"
    assert hardware.normalize_probe("") is None and hardware.normalize_probe("usbasp") is None

    (tmp_path / "platformio.ini").write_text("[env:x]\nplatform = ststm32\nboard = nucleo_f446re\n", encoding="utf-8")
    # PlatformIO 6 has no `pio run -O`: the probe goes into a copied config (-c).
    args = hardware.probe_override_args(tmp_path, "J-Link")
    assert args[0] == "-c"
    overrides = Path(args[1]).read_text(encoding="utf-8")
    assert "upload_protocol = jlink" in overrides and "debug_tool = jlink" in overrides
    assert hardware.probe_override_args(tmp_path, None) == []
    (tmp_path / "platformio.ini").write_text("[env:x]\nplatform = atmelavr\nboard = uno\n", encoding="utf-8")
    assert hardware.probe_override_args(tmp_path, "J-Link") == []


def test_detect_device_uses_chosen_probe_interface(monkeypatch):
    seen = {}

    class R:
        returncode = 0
        stdout = ""
        stderr = "Info : J-Link V11 compiled\nInfo : VTarget = 3.300 V\nInfo : target voltage 3.3"

    def fake_run(cmd, **_):
        seen["cmd"] = cmd
        return R()

    monkeypatch.setattr(hardware.subprocess, "run", fake_run)
    monkeypatch.setattr(hardware, "openocd_bin", lambda: "openocd")
    status = hardware.detect_device("nucleo_f446re", probe="J-Link")
    assert "interface/jlink.cfg" in seen["cmd"]
    assert status.connected and status.probe == "J-Link"


def test_flash_endpoint_passes_probe(monkeypatch):
    from fastapi.testclient import TestClient

    from api.routers import hardware as hw_router
    from core.security import get_current_user_id
    from main import app

    got = {}
    monkeypatch.setattr(hw_router, "_sync_workspace", lambda *a, **k: None)

    def fake_flash(project_id, session=None, probe=None):
        got["probe"] = probe
        return hardware.FlashResult(flashed=False, reason="no_device", output="x")

    monkeypatch.setattr(hw_router.hardware, "flash_project", fake_flash)
    monkeypatch.setattr(hw_router, "db_session", lambda *_: _NullCtx())
    app.dependency_overrides[get_current_user_id] = lambda: "user"
    try:
        client = TestClient(app)
        assert client.post("/api/projects/p1/flash", json={"probe": "J-Link"}).status_code == 200
        assert got["probe"] == "J-Link"
        assert client.post("/api/projects/p1/flash").status_code == 200
        assert got["probe"] is None
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


class _NullCtx:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


def test_capabilities_list_only_what_is_generated():
    from api.routers.hal_generate import capabilities_for

    f446 = capabilities_for("nucleo_f446re")
    assert f446["framework"] == "stm32-hal"
    peripherals = f446["peripherals"]
    for pid in ("usart6", "tim9", "dac", "adc2", "sys", "systick"):
        assert pid in peripherals
    for pid in ("freertos", "fatfs", "lwip", "usb", "sdio", "comp"):
        assert pid not in peripherals
    assert peripherals["usart2"]["params"] == ["BaudRate", "WordLength", "StopBits", "Parity"]
    # The Blue Pill's F103C8 has no DAC, TIM5 or USART6.
    blue = capabilities_for("bluepill_f103c8")["peripherals"]
    assert "dac" not in blue and "tim5" not in blue and "usart6" not in blue and "tim4" in blue
    uno = capabilities_for("uno")
    assert uno["framework"] == "arduino" and uno["pins"] is False
    assert uno["peripherals"]["usart1"]["params"] == ["BaudRate"]


def test_new_peripheral_generators():
    files = generate_hal_files("nucleo_f446re", [
        _p("rcc"), _p("usart6", BaudRate="57600"), _p("tim9", "Up Counter"), _p("adc2"), _p("dac"),
        _p("sys"), _p("systick", TickFreq="100 Hz", Priority="3"),
    ])
    usart6 = files["src/hal/usart6_init.c"]
    assert "huart6.Instance          = USART6;" in usart6 and "= 57600;" in usart6 and "huart1" not in usart6
    assert "HAL_TIM_Base_Init(&htim9);" in files["src/hal/tim9_init.c"]
    assert "__HAL_RCC_ADC2_CLK_ENABLE();" in files["src/hal/adc2_init.c"] and "hadc1" not in files["src/hal/adc2_init.c"]
    dac = files["src/hal/dac_init.c"]
    assert "hdac.Instance = DAC;" in dac and "__HAL_RCC_DAC_CLK_ENABLE();" in dac
    assert "HAL_SetTickFreq(HAL_TICK_FREQ_100HZ);" in files["src/hal/systick_init.c"]
    assert "SysTick_IRQn, 3U" in files["src/hal/systick_init.c"]
    main = files["src/hal/main_init.c"]
    assert main.index("SystemClock_Config();") < main.index("MX_SysTick_Init();")
    assert "MX_USART6_UART_Init();" in main and "MX_DAC_Init();" in main
    assert "__HAL_AFIO_REMAP_SWJ_NOJTAG" in generate_hal_files("bluepill_f103c8", [_p("sys")])["src/hal/sys_init.c"]


def test_i2c_uses_timing_register_on_newer_families():
    l4 = generate_hal_files("nucleo_l476rg", [_p("i2c1", SpeedMode="Fast (400 kHz)")])
    init = l4["src/hal/i2c1_init.c"]
    assert "ClockSpeed" not in init and "DutyCycle" not in init
    assert "hc_i2c_timing(HAL_RCCEx_GetPeriphCLKFreq(RCC_PERIPHCLK_I2C1), 400000U)" in init
    assert '#include "i2c_timing.h"' in init and "static inline uint32_t hc_i2c_timing" in l4["src/hal/i2c_timing.h"]
    f4 = generate_hal_files("nucleo_f446re", [_p("i2c1")])
    assert "ClockSpeed      = 100000;" in f4["src/hal/i2c1_init.c"] and "src/hal/i2c_timing.h" not in f4


def test_i2c_timing_formula_matches_reference_values():
    # Re-implement the C helper's integer maths and check the SCL low/high
    # times it gives meet the I2C spec minimums.
    def timing(fclk, hz):
        fast = hz > 100000
        tclk = 8_000_000 if fast else 4_000_000
        presc = max((fclk + tclk - 1) // tclk - 1, 0)
        presc = min(presc, 15)
        fp = fclk // (presc + 1)
        scll = (fp * (13 if fast else 47) + 9_999_999) // 10_000_000 - 1
        sclh = (fp * (6 if fast else 40) + 9_999_999) // 10_000_000 - 1
        return presc, scll, sclh

    assert timing(8_000_000, 100_000) == (1, 0x12, 0xF)   # 19 x 250 ns = 4.75 us low >= 4.7 us spec
    assert timing(16_000_000, 400_000) == (1, 0x0A, 0x04)
    presc, scll, _ = timing(80_000_000, 100_000)
    assert presc == 15 and (scll + 1) * (presc + 1) / 80e6 >= 4.7e-6


def test_generate_endpoint_rejects_unsupported_peripherals(monkeypatch):
    from fastapi.testclient import TestClient

    from api.routers import hal_generate
    from core.security import get_current_user_id
    from main import app

    class _Project:
        id = "p1"
        path = None

    monkeypatch.setattr(hal_generate, "db_session", lambda *_: _NullCtx())
    monkeypatch.setattr(hal_generate, "get_project_or_404", lambda *a, **k: _Project())
    app.dependency_overrides[get_current_user_id] = lambda: "user"
    try:
        client = TestClient(app)
        res = client.post("/api/generate-hal", json={
            "project_id": "p1", "board": "bluepill_f103c8",
            "peripherals": [{"id": "freertos", "label": "FreeRTOS", "mode": ""}],
        })
        assert res.status_code == 400 and "freertos" in res.json()["detail"]
        caps = client.get("/api/generate-hal/capabilities", params={"board": "nucleo_f446re"}).json()
        assert "usart6" in caps["peripherals"]
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


def test_arduino_sketch_uses_baud_rate():
    from api.routers.arduino_codegen import generate_arduino_files

    sketch = generate_arduino_files("uno", [{"id": "usart1", "params": {"BaudRate": "9600"}}])["src/main.cpp"]
    assert "Serial.begin(9600);" in sketch


def test_agent_flash_uses_chosen_probe(monkeypatch):
    from agent.tools import CodingToolbox

    got = {}
    monkeypatch.setattr(hardware, "flash_project",
                        lambda project_id, probe=None: got.setdefault("probe", probe) and hardware.FlashResult(
                            flashed=True, reason="", output="ok"))
    tb = CodingToolbox(project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []},
                       files={}, project_id="p1", probe="J-Link")
    tb.user_confirmed_action = "flash"
    tb.flash()
    assert got["probe"] == "J-Link"
