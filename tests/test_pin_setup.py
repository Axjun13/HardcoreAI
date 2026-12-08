import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services.pin_setup import hal_peripherals, render_pin_header  # noqa: E402


def _a(component, pin, board_pin, signal, protocol, bus="", status="resolved"):
    return {"component": component, "component_pin": pin, "board_pin": board_pin, "signal": signal,
            "protocol": protocol, "bus": bus, "status": status}


ESP32 = [
    _a("BME280", "VCC", "3V3", "POWER", "POWER"),
    _a("BME280", "GND", "GND", "GROUND", "GROUND"),
    _a("BME280", "SDA", "GPIO21", "I2C_SDA", "I2C", "I2C0"),
    _a("BME280", "SCL", "GPIO22", "I2C_SCL", "I2C", "I2C0"),
    _a("NEO-6M GPS", "TX", "GPIO16", "UART_RX", "UART", "UART2"),
    _a("NEO-6M GPS", "RX", "GPIO17", "UART_TX", "UART", "UART2"),
    _a("Relay", "IN", "GPIO4", "GPIO", "GPIO"),
    _a("Fan", "PWM", "UNRESOLVED", "GPIO", "GPIO", status="unresolved"),
]


def test_esp32_arduino_header_has_pins_bus_setup_and_serial_hint():
    text = render_pin_header(board_id="esp32dev", framework="arduino", arch="xtensa", assignments=ESP32)
    assert "#define PIN_BME280_SDA 21" in text
    assert "#define PIN_RELAY_IN 4" in text
    assert "Wire.begin(PIN_BME280_SDA, PIN_BME280_SCL);" in text
    assert "#include <Wire.h>" in text and "SPI.h" not in text
    assert "Serial2.begin(<baud>, SERIAL_8N1, PIN_NEO_6M_GPS_MCU_RX, PIN_NEO_6M_GPS_MCU_TX);" in text
    assert "UNRESOLVED" not in text and "3V3" not in text


def test_avr_software_serial_and_plain_wire_begin():
    rows = [
        _a("GPS", "TX", "D3", "UART_RX", "UART", "SoftwareSerial"),
        _a("GPS", "RX", "D2", "UART_TX", "UART", "SoftwareSerial"),
        _a("OLED", "SDA", "A4", "I2C_SDA", "I2C", "I2C"),
        _a("OLED", "SCL", "A5", "I2C_SCL", "I2C", "I2C"),
    ]
    text = render_pin_header(board_id="uno", framework="arduino", arch="avr", assignments=rows)
    assert "#include <SoftwareSerial.h>" in text
    assert "#define PIN_OLED_SDA A4" in text
    assert "  Wire.begin();" in text
    assert "SoftwareSerial port(PIN_GPS_MCU_RX, PIN_GPS_MCU_TX)" in text
    assert "#define PIN_GPS_MCU_RX 3" in text  # the GPS TX line lands on the MCU RX pin


def test_stm32_hal_header_uses_port_and_pin_macros():
    rows = [
        _a("MPU6050", "SDA", "PB7", "I2C_SDA", "I2C", "I2C1"),
        _a("MPU6050", "SCL", "PB6", "I2C_SCL", "I2C", "I2C1"),
        _a("Display", "CS", "PB12", "GPIO", "GPIO", status="provisional"),
        _a("Modem", "TX", "PA3", "UART_RX", "UART", "USART2"),
        _a("Modem", "RX", "PA2", "UART_TX", "UART", "USART2"),
    ]
    text = render_pin_header(board_id="nucleo_f446re", framework="hal", arch="arm", assignments=rows)
    assert "#define MPU6050_SDA_GPIO_Port GPIOB" in text
    assert "#define MPU6050_SDA_Pin GPIO_PIN_7" in text
    assert "provisional" in text
    assert hal_peripherals(rows) == ["rcc", "gpio", "i2c1", "usart2"]
    assert 'generate_hal("nucleo_f446re", "rcc, gpio, i2c1, usart2")' in text


def test_espidf_uses_gpio_num():
    text = render_pin_header(board_id="esp32dev", framework="espidf", arch="xtensa", assignments=ESP32)
    assert "#define PIN_RELAY_IN GPIO_NUM_4" in text


def test_nothing_usable_returns_none():
    rows = [_a("X", "VCC", "5V", "POWER", "POWER"), _a("X", "OUT", "UNRESOLVED", "GPIO", "GPIO")]
    assert render_pin_header(board_id="uno", framework="arduino", arch="avr", assignments=rows) is None


def test_duplicate_names_get_unique_macros():
    rows = [_a("LED", "IN", "D5", "GPIO", "GPIO"), _a("LED", "IN", "D6", "GPIO", "GPIO")]
    text = render_pin_header(board_id="uno", framework="arduino", arch="avr", assignments=rows)
    assert "#define PIN_LED_IN 5" in text and "#define PIN_LED_IN_2 6" in text


def test_agent_stages_header_as_proposal():
    import asyncio
    from agent.solver import _stage_pin_header
    from agent.tools import CodingToolbox
    from boards.registry import registry

    device = registry.get("esp32dev")
    tb = CodingToolbox(project_name="t", problem="p", catalogue={"by_slug": {}, "by_id": {}},
                       workbench={"placed_components": [], "wires": []}, files={}, user_id=None, project_id=None)
    events = []

    async def on_event(ev):
        events.append(ev)

    note = asyncio.run(_stage_pin_header(tb, device, {"pin_assignments": ESP32}, on_event))
    assert "board_pins.h" in note
    assert "include/board_pins.h" in tb.files
    assert [e["path"] for e in events if e["type"] == "proposal"] == ["include/board_pins.h"]
    # Running again with the same map stages nothing new.
    events.clear()
    asyncio.run(_stage_pin_header(tb, device, {"pin_assignments": ESP32}, on_event))
    assert not events
    assert asyncio.run(_stage_pin_header(tb, device, {}, on_event)) == ""
