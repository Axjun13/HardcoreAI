"""Deterministic pin design: no reused pins, crossed UARTs, safe pins only."""

from collections import defaultdict

from boards.registry import registry
from services.pin_design import (
    BOARD_MAPS,
    check_design,
    classify_pin,
    design_pin_assignments,
    parse_voltage_range,
)


def _part(cid, name, protocols, pins, voltage=None):
    return {"component_id": cid, "name": name, "protocols": protocols,
            "pins": [{"name": pin} for pin in pins], "operating_voltage": voltage}


PARTS = [
    _part("bme280", "BME280", ["I2C"], ["VCC", "GND", "SDA", "SCL"], "1.71 V to 3.6 V"),
    _part("adxl355", "ADXL355", ["SPI"], ["VDD", "GND", "SCLK", "MOSI", "MISO", "CS", "INT1"], "2.25 V to 3.6 V"),
    _part("max31865", "MAX31865", ["SPI"], ["VIN", "GND", "CLK", "SDI", "SDO", "CS", "DRDY"], "3.0 V to 3.6 V"),
    _part("gps", "NEO-6M", ["UART"], ["VCC", "GND", "TX", "RX"], "2.7 V to 3.6 V"),
    _part("rs485", "MAX3485", ["UART"], ["VCC", "GND", "RO", "DI", "DE", "RE"], "3.0 V to 3.6 V"),
    _part("led", "Status LED", ["GPIO"], ["Anode", "Cathode"]),
]
BOARDS = ["esp32dev", "uno", "megaatmega2560", "bluepill_f103c8", "nucleo_f446re", "disco_f407vg", "black_f407vg"]


def _board(board_id):
    return registry.get(board_id).model_dump()


def test_every_curated_board_resolves_all_pins_without_reuse():
    for board_id in BOARDS:
        board = _board(board_id)
        assignments = design_pin_assignments(board, PARTS)
        assert all(item["board_pin"] != "UNRESOLVED" for item in assignments), board_id
        owners = defaultdict(set)
        for item in assignments:
            if item["signal"] not in {"POWER", "GROUND", "I2C_SDA", "I2C_SCL", "SPI_SCK", "SPI_MISO", "SPI_MOSI"}:
                owners[item["board_pin"]].add((item["component"], item["component_pin"]))
        reused = {pin: uses for pin, uses in owners.items() if len(uses) > 1}
        assert not reused, (board_id, reused)
        errors = [i for i in check_design(board, PARTS, assignments) if i["severity"] == "error"]
        assert not errors, (board_id, errors)


def test_reserved_pins_are_never_handed_out():
    for board_id in BOARDS:
        board = _board(board_id)
        reserved = set(BOARD_MAPS[board_id]["reserved"])
        used = {item["board_pin"] for item in design_pin_assignments(board, PARTS)}
        assert not (used & reserved), (board_id, used & reserved)


def test_uart_lines_are_crossed_and_each_device_gets_its_own_uart():
    assignments = design_pin_assignments(_board("esp32dev"), PARTS)
    pin = {(a["component"], a["component_pin"]): a for a in assignments}

    assert pin[("NEO-6M", "TX")]["board_pin"] == "GPIO16"   # part TX -> MCU RX (UART2 RX)
    assert pin[("NEO-6M", "RX")]["board_pin"] == "GPIO17"
    assert pin[("MAX3485", "RO")]["signal"] == "UART_RX"     # receiver output feeds MCU RX
    assert pin[("MAX3485", "DI")]["signal"] == "UART_TX"
    assert pin[("NEO-6M", "TX")]["bus"] != pin[("MAX3485", "RO")]["bus"]


def test_spi_aliases_and_chip_selects():
    assert classify_pin({"name": "SCLK"}, ["SPI"]) == ("spi", "SCK")
    assert classify_pin({"name": "SDI"}, ["SPI"]) == ("spi", "MOSI")
    assert classify_pin({"name": "SDO"}, ["SPI"]) == ("spi", "MISO")
    assert classify_pin({"name": "SDI"}, ["I2C"]) == ("i2c", "SDA")
    assert classify_pin({"name": "CSB"}, ["SPI"]) == ("gpio", "CS")
    assert classify_pin({"name": "Cathode"}, ["GPIO"]) == ("ground", "")

    assignments = design_pin_assignments(_board("disco_f407vg"), PARTS)
    chip_selects = {a["board_pin"] for a in assignments if a["component_pin"] == "CS"}
    assert len(chip_selects) == 2  # one CS per SPI device on the shared bus
    # SPI1 (PA5-PA7) belongs to the Discovery's onboard accelerometer.
    assert {a["board_pin"] for a in assignments if a["signal"].startswith("SPI")} == {"PB13", "PB14", "PB15"}


def test_logic_level_and_software_serial_on_a_5v_uno():
    board = _board("uno")
    assignments = design_pin_assignments(board, PARTS)
    issues = check_design(board, PARTS, assignments)

    bme_power = next(a for a in assignments if a["component"] == "BME280" and a["signal"] == "POWER")
    assert bme_power["board_pin"] == "3V3"
    assert any(i["code"] == "logic_level" and "BME280" in i["components"] for i in issues)
    assert {a["bus"] for a in assignments if a["component"] == "MAX3485" and a["protocol"] == "UART"} == {"SoftwareSerial"}
    # D0/D1 stay free for USB upload and the Serial Monitor.
    assert not {"D0", "D1"} & {a["board_pin"] for a in assignments}


def test_detects_pin_conflict_reserved_pin_and_i2c_address_clash():
    board = _board("esp32dev")
    parts = [
        {**_part("a", "BME280", ["I2C"], ["SDA", "SCL"], "3.3V"), "configuration_notes": ["I2C address 0x76"]},
        {**_part("b", "BMP280", ["I2C"], ["SDA", "SCL"], "3.3V"), "configuration_notes": ["default address: 0x76"]},
    ]
    assignments = design_pin_assignments(board, parts) + [
        {"component": "LED", "component_pin": "A", "board_pin": "GPIO4", "signal": "GPIO"},
        {"component": "Relay", "component_pin": "IN", "board_pin": "GPIO4", "signal": "GPIO"},
        {"component": "Buzzer", "component_pin": "IN", "board_pin": "GPIO1", "signal": "GPIO"},
    ]
    codes = {i["code"] for i in check_design(board, parts, assignments)}

    assert {"pin_conflict", "reserved_pin", "i2c_address_conflict"} <= codes


def test_stm32_without_metadata_is_provisional_not_unresolved():
    board = {"id": "genericSTM32F401CC", "label": "STM32F401CC", "arch": "arm-stm32", "family": "STM32F4"}
    assignments = design_pin_assignments(board, PARTS[:2])

    assert {a["status"] for a in assignments if a["signal"] not in {"POWER", "GROUND"}} == {"provisional"}


def test_voltage_parsing():
    assert parse_voltage_range("1.71 V to 3.6 V") == (1.71, 3.6)
    assert parse_voltage_range("5V") == (5.0, 5.0)
    assert parse_voltage_range("Unresolved") is None


def test_board_programmer_and_cable_get_no_gpio_pins():
    """The board itself, a programmer and a cable in the parts list are not wired to GPIO."""
    from services.pin_design import check_design, design_pin_assignments, off_board_reason

    board = {"id": "bluepill_f103c8", "name": "STM32 Blue Pill", "mcu": "STM32F103C8T6", "platform": "ststm32"}
    gpio = lambda *names: [{"name": n, "label": n, "role": "gpio"} for n in names]
    parts = [
        {"name": "STM32 Blue Pill", "pins": gpio("B10", "B11", "R", "A9"), "protocols": ["GPIO"]},
        {"name": "USB 2.0 Type-A to Micro-B Cable", "pins": [], "protocols": []},
        {"name": "ST-LINK/V2 In-Circuit Debugger/Programmer", "pins": gpio("TMS_SWDIO", "NRST"), "protocols": ["SWD"]},
        {"name": "Push button", "pins": gpio("OUT"), "protocols": ["GPIO"]},
    ]
    assert [off_board_reason(p, board) for p in parts] == ["board", "tool", "tool", ""]
    assignments = design_pin_assignments(board, parts)
    assert {a["component"] for a in assignments} == {"Push button"}
    issues = check_design(board, parts, assignments)
    assert not [i for i in issues if i["severity"] == "error"]
    assert any(i["code"] == "debug_header" and "ST-LINK" in i["message"] for i in issues)
    assert not any("operating voltage not found" in i["message"] and "Blue Pill" in i["message"] for i in issues)


def test_voltage_range_with_one_unit():
    from services.pin_design import parse_voltage_range

    assert parse_voltage_range("3.3-6V") == (3.3, 6.0)
    assert parse_voltage_range("2.7 to 5.5 V") == (2.7, 5.5)
    assert parse_voltage_range("1.71 V to 3.6 V") == (1.71, 3.6)
    assert parse_voltage_range("5V") == (5.0, 5.0)
