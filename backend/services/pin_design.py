"""Deterministic pin design and design-rule checks.

The firmware agent codes against the pin map produced here, so a wrong map
means wrong firmware. Everything in this module is plain code — no model
calls — so the same parts on the same board always give the same answer:

* every board pin is used by at most one signal (shared I2C/SPI buses excepted),
* UART lines are crossed (part TX -> MCU RX),
* each UART device gets its own UART instance,
* debug, USB, oscillator, flash and boot-strapping pins are never handed out,
* a part is powered from the rail that matches its operating voltage.

``check_design`` then reports anything that still needs a human: unresolved
pins, conflicts, reserved pins, logic-level mismatches and I2C address clashes.
"""

from __future__ import annotations

import re
from typing import Any

# ── Board maps ──────────────────────────────────────────────────────────────
# Each map lists bus instances in the order they should be used, a pool of
# general-purpose pins that are safe to hand out, and reserved pins with the
# reason they must not be used. "notes" flag pins that work but share
# something on the board (an LED, an onboard chip).

_ARDUINO_328 = {
    "logic_v": 5.0,
    "i2c": [{"name": "I2C", "SDA": "A4", "SCL": "A5"}],
    "spi": [{"name": "SPI", "SCK": "D13", "MISO": "D12", "MOSI": "D11"}],
    # The only hardware UART (D0/D1) is the USB link used for upload and the
    # Serial Monitor, so serial parts get SoftwareSerial on free pins instead.
    "uart": [],
    "gpio": ["D2", "D3", "D4", "D5", "D6", "D7", "D8", "D9", "D10", "A0", "A1", "A2", "A3"],
    "analog": ["A0", "A1", "A2", "A3"],
    "reserved": {
        "D0": "USB serial RX (upload and Serial Monitor)",
        "D1": "USB serial TX (upload and Serial Monitor)",
    },
    "notes": {"D13": "also drives the onboard LED"},
}

BOARD_MAPS: dict[str, dict[str, Any]] = {
    "esp32dev": {
        "logic_v": 3.3,
        "i2c": [{"name": "I2C0", "SDA": "GPIO21", "SCL": "GPIO22"}],
        "spi": [{"name": "VSPI", "SCK": "GPIO18", "MISO": "GPIO19", "MOSI": "GPIO23"}],
        "uart": [
            {"name": "UART2", "TX": "GPIO17", "RX": "GPIO16"},
            {"name": "UART1 (remapped)", "TX": "GPIO26", "RX": "GPIO27"},
        ],
        "gpio": ["GPIO4", "GPIO5", "GPIO13", "GPIO14", "GPIO25", "GPIO32", "GPIO33", "GPIO15"],
        # ADC1 only: ADC2 stops working while Wi-Fi is on. 34-39 are input-only,
        # which is fine for an analog sensor output.
        "analog": ["GPIO34", "GPIO35", "GPIO36", "GPIO39", "GPIO32", "GPIO33"],
        "reserved": {
            "GPIO1": "UART0 TX (USB serial console)",
            "GPIO3": "UART0 RX (USB serial console)",
            "GPIO0": "boot strapping pin",
            "GPIO2": "boot strapping pin",
            "GPIO12": "flash-voltage strapping pin",
            **{f"GPIO{n}": "connected to the onboard SPI flash" for n in range(6, 12)},
            **{f"GPIO{n}": "input-only pin" for n in (34, 35, 36, 39)},
        },
        "notes": {"GPIO5": "boot strapping pin; safe as an output after boot", "GPIO15": "boot strapping pin; safe as an output after boot"},
    },
    "uno": _ARDUINO_328,
    "nanoatmega328": _ARDUINO_328,
    "megaatmega2560": {
        "logic_v": 5.0,
        "i2c": [{"name": "I2C", "SDA": "D20", "SCL": "D21"}],
        "spi": [{"name": "SPI", "SCK": "D52", "MISO": "D50", "MOSI": "D51"}],
        "uart": [
            {"name": "Serial1", "TX": "D18", "RX": "D19"},
            {"name": "Serial2", "TX": "D16", "RX": "D17"},
            {"name": "Serial3", "TX": "D14", "RX": "D15"},
        ],
        "gpio": [f"D{n}" for n in [*range(2, 13), *range(22, 50)]] + ["A0", "A1", "A2", "A3"],
        "reserved": {"D0": "USB serial RX", "D1": "USB serial TX"},
        "notes": {"D13": "also drives the onboard LED"},
    },
    "leonardo": {
        "logic_v": 5.0,
        "i2c": [{"name": "I2C", "SDA": "D2", "SCL": "D3"}],
        "spi": [{"name": "SPI (ICSP header)", "SCK": "SCK", "MISO": "MISO", "MOSI": "MOSI"}],
        "uart": [{"name": "Serial1", "TX": "D1", "RX": "D0"}],
        "gpio": ["D4", "D5", "D6", "D7", "D8", "D9", "D10", "D11", "D12", "A0", "A1", "A2", "A3"],
        "reserved": {},
        "notes": {"D13": "also drives the onboard LED"},
    },
    "micro": {
        "logic_v": 5.0,
        "i2c": [{"name": "I2C", "SDA": "D2", "SCL": "D3"}],
        "spi": [{"name": "SPI", "SCK": "SCK", "MISO": "MISO", "MOSI": "MOSI"}],
        "uart": [{"name": "Serial1", "TX": "D1", "RX": "D0"}],
        "gpio": ["D4", "D5", "D6", "D7", "D8", "D9", "D10", "D11", "D12", "A0", "A1", "A2", "A3"],
        "reserved": {},
        "notes": {},
    },
    "bluepill_f103c8": {
        "logic_v": 3.3,
        "i2c": [{"name": "I2C1", "SDA": "PB7", "SCL": "PB6"}],
        "spi": [{"name": "SPI1", "SCK": "PA5", "MISO": "PA6", "MOSI": "PA7"}],
        "uart": [
            {"name": "USART1", "TX": "PA9", "RX": "PA10"},
            {"name": "USART2", "TX": "PA2", "RX": "PA3"},
            {"name": "USART3", "TX": "PB10", "RX": "PB11"},
        ],
        "gpio": ["PB0", "PB1", "PB12", "PB13", "PB14", "PB15", "PA0", "PA1", "PA4", "PA8", "PB5", "PB8", "PB9"],
        "reserved": {
            "PA11": "USB D-", "PA12": "USB D+", "PA13": "SWD debug (SWDIO)", "PA14": "SWD debug (SWCLK)",
            "PC14": "32 kHz crystal", "PC15": "32 kHz crystal", "PB2": "BOOT1",
        },
        "notes": {"PC13": "drives the onboard LED"},
    },
    "nucleo_f446re": {
        "logic_v": 3.3,
        "i2c": [{"name": "I2C1", "SDA": "PB9", "SCL": "PB8"}],
        "spi": [{"name": "SPI1", "SCK": "PA5", "MISO": "PA6", "MOSI": "PA7"}],
        "uart": [
            {"name": "USART1", "TX": "PA9", "RX": "PA10"},
            {"name": "USART6", "TX": "PC6", "RX": "PC7"},
        ],
        "gpio": ["PA8", "PB10", "PB4", "PB5", "PA0", "PA1", "PA4", "PB0", "PC1", "PC0", "PC8", "PC9", "PB13", "PB14", "PB15"],
        "reserved": {
            "PA2": "USART2 TX, used by the ST-Link virtual COM port",
            "PA3": "USART2 RX, used by the ST-Link virtual COM port",
            "PA13": "SWD debug (SWDIO)", "PA14": "SWD debug (SWCLK)",
            "PC14": "32 kHz crystal", "PC15": "32 kHz crystal", "PH0": "HSE oscillator", "PH1": "HSE oscillator",
        },
        "notes": {"PA5": "also drives the onboard LED LD2", "PC13": "onboard user button B1"},
    },
    "disco_f407vg": {
        "logic_v": 3.3,
        # I2C1 is shared with the onboard CS43L22 audio codec (address 0x4A).
        "i2c": [{"name": "I2C1", "SDA": "PB9", "SCL": "PB6", "onboard_addresses": ["0x4A"]}],
        # SPI1 (PA5-PA7) is wired to the onboard LIS3DSH accelerometer.
        "spi": [{"name": "SPI2", "SCK": "PB13", "MISO": "PB14", "MOSI": "PB15"}],
        "uart": [
            {"name": "USART2", "TX": "PA2", "RX": "PA3"},
            {"name": "USART3", "TX": "PD8", "RX": "PD9"},
        ],
        "gpio": ["PE7", "PE8", "PE9", "PE10", "PE11", "PE12", "PE13", "PE14", "PE15", "PD0", "PD1", "PD2", "PD3", "PD6", "PD7", "PB11", "PB12", "PA1"],
        "reserved": {
            "PA13": "SWD debug (SWDIO)", "PA14": "SWD debug (SWCLK)",
            "PA9": "USB OTG VBUS sense", "PA10": "USB OTG ID", "PA11": "USB OTG D-", "PA12": "USB OTG D+",
            "PA5": "SPI1 to the onboard LIS3DSH accelerometer", "PA6": "SPI1 to the onboard LIS3DSH accelerometer",
            "PA7": "SPI1 to the onboard LIS3DSH accelerometer", "PE3": "onboard LIS3DSH chip select",
            "PD4": "onboard audio codec reset", "PC7": "I2S3 MCLK to the audio codec", "PC10": "I2S3 SCK to the audio codec",
            "PC12": "I2S3 SD to the audio codec", "PA4": "I2S3 WS to the audio codec", "PH0": "HSE oscillator", "PH1": "HSE oscillator",
        },
        "notes": {
            "PD12": "onboard green LED", "PD13": "onboard orange LED", "PD14": "onboard red LED", "PD15": "onboard blue LED",
            "PA0": "onboard user button",
        },
    },
    "black_f407vg": {
        "logic_v": 3.3,
        "i2c": [{"name": "I2C1", "SDA": "PB7", "SCL": "PB6"}],
        # SPI1 on PB3-PB5 goes to the onboard W25Q16 flash.
        "spi": [{"name": "SPI2", "SCK": "PB13", "MISO": "PB14", "MOSI": "PB15"}],
        "uart": [
            {"name": "USART1", "TX": "PA9", "RX": "PA10"},
            {"name": "USART2", "TX": "PA2", "RX": "PA3"},
        ],
        "gpio": ["PE7", "PE8", "PE9", "PE10", "PE11", "PE12", "PE13", "PE14", "PE15", "PD0", "PD1", "PD2", "PD3", "PD4", "PD5", "PD6", "PD7", "PB10", "PB11", "PB12"],
        "reserved": {
            "PA13": "SWD debug (SWDIO)", "PA14": "SWD debug (SWCLK)", "PA11": "USB D-", "PA12": "USB D+",
            "PB3": "SPI1 to the onboard flash", "PB4": "SPI1 to the onboard flash", "PB5": "SPI1 to the onboard flash",
            "PB0": "onboard flash chip select", "PH0": "HSE oscillator", "PH1": "HSE oscillator",
        },
        "notes": {"PA6": "onboard LED D2", "PA7": "onboard LED D3", "PE3": "onboard key K1", "PE4": "onboard key K0"},
    },
}
BOARD_MAPS["black_f407ve"] = BOARD_MAPS["black_f407vg"]

# Generic STM32 fallback for boards without signal metadata.  These are the
# usual default alternate functions on F1/F4 parts, so they are provisional.
_STM32_FALLBACK = {
    "logic_v": 3.3,
    "i2c": [{"name": "I2C1", "SDA": "PB7", "SCL": "PB6"}],
    "spi": [{"name": "SPI1", "SCK": "PA5", "MISO": "PA6", "MOSI": "PA7"}],
    "uart": [{"name": "USART1", "TX": "PA9", "RX": "PA10"}, {"name": "USART2", "TX": "PA2", "RX": "PA3"}],
    "gpio": ["PB0", "PB1", "PB12", "PB13", "PB14", "PB15", "PA0", "PA1", "PA4", "PA8", "PB8", "PB9"],
    "reserved": {"PA13": "SWD debug (SWDIO)", "PA14": "SWD debug (SWCLK)", "PA11": "USB D-", "PA12": "USB D+",
                 "PC14": "32 kHz crystal", "PC15": "32 kHz crystal"},
    "notes": {},
}

_FIVE_VOLT_ARCHES = {"avr"}

# ── Pin classification ─────────────────────────────────────────────────────

_POWER = {"VCC", "VIN", "VDD", "VDDIO", "3V3", "3.3V", "5V", "V+", "VBAT", "VS", "+", "VDD_IO", "VCC_IN"}
_GROUND = {"GND", "VSS", "GROUND", "-", "CATHODE", "AGND", "DGND", "PGND"}
_NC = {"NC", "N/C", "DNC"}
_SPI_SCK = {"SCK", "SCLK", "SPC", "CLK", "SPI_CLK", "SPICLK"}
_SPI_MOSI = {"MOSI", "SDI", "DIN", "COPI", "SI", "SDA/SDI", "SDI/SDA"}
_SPI_MISO = {"MISO", "SDO", "DOUT", "CIPO", "SO"}
_SPI_CS = {"CS", "CSB", "NCS", "SS", "NSS", "CSN", "~CS", "/CS"}
_UART_DEVICE_TX = {"TX", "TXD", "TXO", "TX0", "RO"}   # the part transmits -> MCU RX
_UART_DEVICE_RX = {"RX", "RXD", "RXI", "RX0", "DI"}   # the part receives  -> MCU TX


def _tokens(pin: dict[str, Any]) -> set[str]:
    text = f"{pin.get('label') or ''} {pin.get('name') or ''}".upper()
    return set(re.findall(r"[A-Z0-9+~/._-]+", text))


def classify_pin(pin: dict[str, Any], protocols: list[str]) -> tuple[str, str]:
    """Return (kind, role) for one part pin.

    kind is power, ground, nc, i2c, spi, uart or gpio. The part's protocols
    disambiguate shared names: SDA/SDI is MOSI on an SPI-only part, SDI is
    SDA on an I2C-only part, and RO/DI are UART lines only on UART parts.
    """
    tokens = _tokens(pin)
    role_text = str(pin.get("role") or "").upper()
    upper_protocols = {str(p).upper() for p in protocols or []}
    has_i2c, has_spi = "I2C" in upper_protocols, "SPI" in upper_protocols
    has_uart = bool(upper_protocols & {"UART", "USART", "RS485", "RS-485", "SERIAL", "MODBUS"})
    if tokens & _NC:
        return "nc", ""
    if tokens & _GROUND or "GROUND" in role_text:
        return "ground", ""
    if tokens & _POWER or role_text.startswith("POWER"):
        return "power", ""
    if "ANODE" in tokens:
        return "gpio", "ANODE"
    if tokens & {"AOUT", "AO", "ANALOG", "A_OUT"} or "ANALOG" in role_text:
        return "analog", ""
    if has_spi and not has_i2c:
        if tokens & (_SPI_SCK | {"SCL"}):
            return "spi", "SCK"
        if tokens & (_SPI_MOSI | {"SDA"}):
            return "spi", "MOSI"
        if tokens & _SPI_MISO:
            return "spi", "MISO"
    if has_i2c and not has_spi:
        if tokens & {"SDA", "SDI"}:
            return "i2c", "SDA"
        if tokens & {"SCL", "SCK", "SCLK"}:
            return "i2c", "SCL"
    if "SDA" in tokens:
        return "i2c", "SDA"
    if "SCL" in tokens:
        return "i2c", "SCL"
    if tokens & {"MOSI", "COPI"}:
        return "spi", "MOSI"
    if tokens & {"MISO", "CIPO"}:
        return "spi", "MISO"
    if tokens & {"SCK", "SCLK"} and has_spi:
        return "spi", "SCK"
    if tokens & _SPI_CS and (has_spi or tokens & {"CS", "CSB", "NCS", "NSS"}):
        return "gpio", "CS"
    uart_names = _UART_DEVICE_TX | _UART_DEVICE_RX
    if tokens & uart_names and (has_uart or tokens & {"TX", "RX", "TXD", "RXD"}):
        return "uart", "DEVICE_TX" if tokens & _UART_DEVICE_TX else "DEVICE_RX"
    return "gpio", ""


# ── Voltage handling ───────────────────────────────────────────────────────

def parse_voltage_range(text: Any) -> tuple[float, float] | None:
    """Pull (min, max) volts from text like '1.71 V to 3.6 V' or '5V'."""
    upper = str(text or "").upper()
    values = [float(v) for v in re.findall(r"(\d+(?:\.\d+)?)\s*(?:V\b|VDC|V\s|V$)", upper)]
    # A range with one unit at the end: "3.3-6V", "2.7 to 5.5 V", "3.3~5V".
    for low, high in re.findall(r"(\d+(?:\.\d+)?)\s*(?:-|–|~|TO)\s*(\d+(?:\.\d+)?)\s*V", upper):
        values += [float(low), float(high)]
    values = [v for v in values if 0.9 <= v <= 40]
    if not values:
        return None
    return min(values), max(values)


def board_logic_voltage(board: dict[str, Any]) -> float:
    mapping = board_map(board)
    if mapping:
        return float(mapping["logic_v"])
    return 5.0 if str(board.get("arch") or "") in _FIVE_VOLT_ARCHES else 3.3


def _power_rail(board_v: float, part: dict[str, Any]) -> tuple[str, str]:
    """Pick the supply rail for a part and say why if it is not the default."""
    rng = parse_voltage_range(part.get("operating_voltage"))
    default = "5V" if board_v >= 4.5 else "3V3"
    if not rng:
        return default, ""
    low, high = rng
    if high <= 3.6 and board_v >= 4.5:
        return "3V3", (f"{part.get('name')} runs at {low:g}–{high:g} V on a 5 V board: power it from 3V3 "
                       "and level-shift its signal lines (5 V logic will damage it).")
    if low >= 4.0 and board_v <= 3.6:
        return "5V", (f"{part.get('name')} needs {low:g}–{high:g} V: power it from 5V/VIN; its outputs may be "
                      "5 V, so level-shift any line it drives into the 3.3 V MCU.")
    return default, ""


# ── Board map lookup ───────────────────────────────────────────────────────

def _metadata_map(board: dict[str, Any]) -> dict[str, Any] | None:
    """Build a map from verified STM32 signal metadata when it is imported."""
    pins = board.get("pin_metadata") or []
    if not pins:
        return None
    signal_pin: dict[str, str] = {}
    for pin in pins:
        for signal in pin.get("signals") or []:
            name = str(signal.get("name") or "").upper()
            signal_pin.setdefault(name, str(pin.get("name") or ""))

    def bus(prefix: str, fields: dict[str, str], count: int) -> list[dict[str, str]]:
        found = []
        for index in range(1, count + 1):
            entry = {"name": f"{prefix}{index}"}
            for field, suffix in fields.items():
                pin_name = signal_pin.get(f"{prefix}{index}_{suffix}")
                if not pin_name:
                    break
                entry[field] = pin_name
            else:
                found.append(entry)
        return found

    uart = bus("USART", {"TX": "TX", "RX": "RX"}, 6) + bus("UART", {"TX": "TX", "RX": "RX"}, 8)
    reserved = {}
    for pin in pins:
        names = " ".join(str(s.get("name") or "") for s in pin.get("signals") or []).upper()
        pin_name = str(pin.get("name") or "")
        if "SWDIO" in names or "SWCLK" in names or "JTMS" in names or "JTCK" in names:
            reserved[pin_name] = "SWD debug"
        elif "OSC" in names:
            reserved[pin_name] = "oscillator"
        elif "USB_OTG_FS_DM" in names or "USB_OTG_FS_DP" in names or "USB_DM" in names or "USB_DP" in names:
            reserved[pin_name] = "USB"
    bus_pins = set()
    for group in (bus("I2C", {"SDA": "SDA", "SCL": "SCL"}, 3), bus("SPI", {"SCK": "SCK", "MISO": "MISO", "MOSI": "MOSI"}, 3), uart):
        for entry in group:
            bus_pins.update(v for k, v in entry.items() if k != "name")
    gpio = [
        str(pin.get("name")) for pin in pins
        if str(pin.get("type") or "").casefold() not in {"power", "reset", "boot"}
        and re.fullmatch(r"P[A-K]\d+", str(pin.get("name") or ""))
        and str(pin.get("name")) not in reserved
        and str(pin.get("name")) not in bus_pins
    ]
    return {
        "logic_v": 3.3,
        "i2c": bus("I2C", {"SDA": "SDA", "SCL": "SCL"}, 3),
        "spi": bus("SPI", {"SCK": "SCK", "MISO": "MISO", "MOSI": "MOSI"}, 3),
        "uart": uart,
        "gpio": gpio,
        "reserved": reserved,
        "notes": {},
        "source": "verified_signal_metadata",
    }


def board_map(board: dict[str, Any]) -> dict[str, Any] | None:
    """Return the pin map for a board and where it came from."""
    board_id = str(board.get("id") or "")
    if board_id in BOARD_MAPS:
        return {**BOARD_MAPS[board_id], "source": "curated_board_map"}
    from_metadata = _metadata_map(board)
    if from_metadata:
        return from_metadata
    if str(board.get("arch") or "") == "arm-stm32" or str(board.get("family") or "").upper().startswith("STM32"):
        return {**_STM32_FALLBACK, "source": "stm32_default_af"}
    return None


# ── Assignment ─────────────────────────────────────────────────────────────

def _generic_map(board: dict[str, Any]) -> dict[str, Any] | None:
    """Arduino-API boards without a curated map: framework pin names."""
    header = board.get("arduino_pinout") or {}
    if not header:
        return None
    values = header.get("digital") or [*header.get("left", []), *header.get("right", [])]
    gpio = []
    for value in values:
        match = re.search(r"(?:GPIO|D)\d+", str(value), re.I)
        if match:
            gpio.append(match.group(0).upper())
    family = str(board.get("family") or "").upper()
    reserved: dict[str, str] = {}
    if "ESP32" in family:
        reserved = dict(BOARD_MAPS["esp32dev"]["reserved"])
    reserved.update({"D0": "USB serial RX", "D1": "USB serial TX"})
    return {
        "logic_v": 5.0 if str(board.get("arch") or "") in _FIVE_VOLT_ARCHES else 3.3,
        "i2c": [{"name": "Wire", "SDA": "SDA", "SCL": "SCL"}],
        "spi": [{"name": "SPI", "SCK": "SCK", "MISO": "MISO", "MOSI": "MOSI"}],
        "uart": [{"name": "Serial1", "TX": "TX", "RX": "RX"}],
        "gpio": [pin for pin in dict.fromkeys(gpio) if pin not in reserved],
        "reserved": reserved,
        "notes": {},
        "source": "framework_api",
    }


_SOURCE_NOTE = {
    "framework_api": "Framework pin constants compile, but physical header positions require the board variant documentation.",
    "stm32_default_af": "Common STM32 default alternate functions; confirm them against this MCU's datasheet or import STM32 pin metadata.",
}


def _software_serial_ok(board: dict[str, Any]) -> bool:
    return str(board.get("arch") or "") in {"avr", "arduino-generic"} or str(board.get("id") or "") in {
        "uno", "nanoatmega328", "leonardo", "micro", "megaatmega2560"}


# Parts that are in the bill of materials but are not wired to the board's
# GPIO: the board itself (its own pins are not "part pins"), other dev boards,
# programmers/debuggers (they use the dedicated debug header) and cables.
_TOOL_PART = re.compile(
    r"\b(st-?link|j-?link|programmer|debugger|in-circuit|usbasp|avr-?isp|cmsis-?dap|black ?magic probe|"
    r"usb[\w .-]*cable|cable|jumper wires?|breadboard)\b", re.I)
_DEV_BOARD = re.compile(
    r"\b(blue ?pill|black ?pill|nucleo|discovery|arduino (uno|nano|mega|leonardo|micro)|esp32[\w-]*dev(kit)?|"
    r"devkit|dev board|development board|raspberry pi pico)\b", re.I)


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def off_board_reason(part: dict[str, Any], board: dict[str, Any]) -> str:
    """Why *part* gets no GPIO pins ("" when it is a normal peripheral)."""
    name = str(part.get("name") or part.get("component_id") or "")
    board_names = {_norm(board.get(key)) for key in ("id", "name", "display_name", "board_id") if board.get(key)}
    part_keys = {_norm(name), _norm(part.get("component_id"))} - {""}
    if part_keys & board_names or any(b and b in k for b in board_names for k in part_keys if len(b) >= 6):
        return "board"
    if _TOOL_PART.search(name):
        return "tool"
    if _DEV_BOARD.search(name):
        return "board"
    return ""


def wired_parts(board: dict[str, Any], verifications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [part for part in verifications if not off_board_reason(part, board)]


def design_pin_assignments(board: dict[str, Any], verifications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assign every part pin to a board pin without reusing a pin."""
    verifications = wired_parts(board, verifications)
    mapping = board_map(board) or _generic_map(board)
    source = (mapping or {}).get("source", "unavailable")
    status_ok = "resolved" if source in {"curated_board_map", "verified_signal_metadata"} else "provisional"
    note = _SOURCE_NOTE.get(source, "")
    board_v = board_logic_voltage(board) if mapping else 3.3
    reserved = set((mapping or {}).get("reserved", {}))
    used: dict[str, str] = {}  # board pin -> what claimed it
    assignments: list[dict[str, Any]] = []
    uart_index = 0

    def claim(pin: str, owner: str) -> None:
        used.setdefault(pin, owner)

    def next_gpio(owner: str) -> str:
        for pin in (mapping or {}).get("gpio", []):
            if pin not in used and pin not in reserved:
                claim(pin, owner)
                return pin
        return "UNRESOLVED"

    def next_analog(owner: str) -> str:
        for pin in (mapping or {}).get("analog", []):
            if pin not in used:
                claim(pin, owner)
                return pin
        return next_gpio(owner)

    def add(part, pin, board_pin, signal, protocol, bus="", extra_note=""):
        unresolved = board_pin == "UNRESOLVED"
        assignments.append({
            "component_id": part.get("component_id"),
            "component": part.get("name"),
            "component_pin": pin.get("label") or pin.get("name"),
            "board_pin": board_pin,
            "signal": signal,
            "protocol": protocol,
            "bus": bus,
            "status": "unresolved" if unresolved else ("resolved" if signal in {"POWER", "GROUND"} else status_ok),
            "source": "power_rail" if signal in {"POWER", "GROUND"} else source,
            "note": extra_note or (note if not unresolved and status_ok == "provisional" and signal not in {"POWER", "GROUND"} else ""),
        })

    i2c_bus = ((mapping or {}).get("i2c") or [None])[0]
    spi_bus = ((mapping or {}).get("spi") or [None])[0]
    # Claim bus pins up front so a plain GPIO can never land on one.
    for part in verifications:
        kinds = {classify_pin(pin, part.get("protocols") or [])[0] for pin in part.get("pins") or []}
        if "i2c" in kinds and i2c_bus:
            claim(i2c_bus["SDA"], "I2C"), claim(i2c_bus["SCL"], "I2C")
        if "spi" in kinds and spi_bus:
            for key in ("SCK", "MISO", "MOSI"):
                claim(spi_bus[key], "SPI")

    for part in verifications:
        protocols = part.get("protocols") or []
        pins = part.get("pins") or []
        rail, rail_note = _power_rail(board_v, part)
        owner = str(part.get("name") or part.get("component_id"))
        uart_bus = None
        if any(classify_pin(pin, protocols)[0] == "uart" for pin in pins):
            uarts = (mapping or {}).get("uart") or []
            uart_bus = uarts[uart_index] if uart_index < len(uarts) else None
            uart_index += 1
            if uart_bus:
                claim(uart_bus["TX"], f"{owner} UART"), claim(uart_bus["RX"], f"{owner} UART")
            elif _software_serial_ok(board):
                # Arduino cores can bit-bang a UART on any two free pins.
                tx, rx = next_gpio(f"{owner} SoftwareSerial TX"), next_gpio(f"{owner} SoftwareSerial RX")
                if "UNRESOLVED" not in (tx, rx):
                    uart_bus = {"name": "SoftwareSerial", "TX": tx, "RX": rx}
        for pin in pins:
            kind, role = classify_pin(pin, protocols)
            if kind == "nc":
                continue
            if kind == "power":
                add(part, pin, rail, "POWER", "POWER", extra_note=rail_note)
            elif kind == "ground":
                add(part, pin, "GND", "GROUND", "GROUND")
            elif kind == "i2c":
                add(part, pin, i2c_bus[role] if i2c_bus else "UNRESOLVED", f"I2C_{role}", "I2C", (i2c_bus or {}).get("name", ""))
            elif kind == "spi":
                add(part, pin, spi_bus[role] if spi_bus else "UNRESOLVED", f"SPI_{role}", "SPI", (spi_bus or {}).get("name", ""))
            elif kind == "uart":
                # Cross the lines: the part's TX feeds the MCU's RX.
                mcu_side = "RX" if role == "DEVICE_TX" else "TX"
                soft = (uart_bus or {}).get("name") == "SoftwareSerial"
                add(part, pin, uart_bus[mcu_side] if uart_bus else "UNRESOLVED", f"UART_{mcu_side}", "UART",
                    (uart_bus or {}).get("name", ""),
                    "No hardware UART left: use SoftwareSerial on these pins (fine up to about 38400 baud)." if soft
                    else "" if uart_bus else "No free UART left on this board for this part.")
            elif kind == "analog":
                add(part, pin, next_analog(f"{owner} analog"), "ANALOG", "ANALOG")
            else:
                label = "chip select" if role == "CS" else "GPIO"
                add(part, pin, next_gpio(f"{owner} {label}"), "GPIO", "GPIO")
    return assignments


# ── Design-rule checks ─────────────────────────────────────────────────────

_SHARED_SIGNALS = {"I2C_SDA", "I2C_SCL", "SPI_SCK", "SPI_MISO", "SPI_MOSI", "POWER", "GROUND"}
_I2C_ADDRESS = re.compile(r"(?:i2c\s*)?(?:address|addr)\D{0,12}(0x[0-9a-f]{2})", re.I)


def _i2c_addresses(part: dict[str, Any]) -> set[str]:
    texts = [str(part.get("i2c_address") or "")]
    for key in ("configuration_notes", "warnings"):
        value = part.get(key)
        texts.extend(value if isinstance(value, list) else [str(value or "")])
    found = set()
    for text in texts:
        if re.fullmatch(r"0x[0-9a-fA-F]{2}", text.strip()):
            found.add(text.strip().lower())
        found.update(match.lower() for match in _I2C_ADDRESS.findall(text))
    return found


def check_design(board: dict[str, Any], verifications: list[dict[str, Any]], assignments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return design problems, most serious first.

    Each issue is {severity: error|warning|info, code, message, pins, components}.
    """
    mapping = board_map(board) or _generic_map(board) or {}
    reserved = mapping.get("reserved", {})
    notes = mapping.get("notes", {})
    issues: list[dict[str, Any]] = []

    def issue(severity, code, message, pins=(), components=()):
        issues.append({"severity": severity, "code": code, "message": message,
                       "pins": sorted(set(pins)), "components": sorted(set(c for c in components if c))})

    for part in verifications:
        if off_board_reason(part, board) == "tool" \
                and not re.search(r"cable|wire|breadboard", str(part.get("name") or ""), re.I):
            issue("info", "debug_header",
                  f"{part.get('name')} connects to the board's programming/debug header "
                  "(SWD on STM32, ISP on AVR), not to GPIO pins.", [], [str(part.get("name"))])
    verifications = wired_parts(board, verifications)

    by_pin: dict[str, list[dict[str, Any]]] = {}
    for item in assignments:
        if item.get("board_pin") and item["board_pin"] != "UNRESOLVED" and item.get("signal") not in {"POWER", "GROUND"}:
            by_pin.setdefault(item["board_pin"], []).append(item)
    for pin, items in by_pin.items():
        signals = {item["signal"] for item in items}
        parts = {item["component"] for item in items}
        if len(signals) > 1 or (signals - _SHARED_SIGNALS and len(items) > 1):
            uses = ", ".join(f"{item['component']}.{item['component_pin']} ({item['signal']})" for item in items)
            issue("error", "pin_conflict", f"Board pin {pin} is used more than once: {uses}.", [pin], parts)
        if pin in reserved:
            issue("error", "reserved_pin", f"Board pin {pin} is reserved ({reserved[pin]}).", [pin], parts)
        elif pin in notes:
            issue("info", "shared_pin", f"Board pin {pin}: {notes[pin]}.", [pin], parts)

    for item in assignments:
        if item.get("board_pin") == "UNRESOLVED":
            issue("error", "unresolved_pin",
                  f"{item['component']}.{item['component_pin']} ({item['signal']}) has no board pin. "
                  + (item.get("note") or "Pick a free pin for it before wiring."),
                  [], [item["component"]])
        elif item.get("signal") == "POWER" and item.get("note"):
            issue("warning", "logic_level", item["note"], [item["board_pin"]], [item["component"]])
        elif item.get("bus") == "SoftwareSerial" and item.get("signal") == "UART_TX":
            issue("info", "software_serial", f"{item['component']}: {item['note']}", [item["board_pin"]], [item["component"]])

    i2c_parts = [part for part in verifications if "I2C" in {str(p).upper() for p in part.get("protocols") or []}]
    seen: dict[str, str] = {}
    onboard = {address.lower(): "an onboard chip" for bus in mapping.get("i2c", []) for address in bus.get("onboard_addresses", [])}
    seen.update(onboard)
    for part in i2c_parts:
        for address in _i2c_addresses(part):
            if address in seen:
                issue("error", "i2c_address_conflict",
                      f"{part.get('name')} and {seen[address]} both use I2C address {address} on the same bus. "
                      "Change one address (address pin/jumper) or move one part to another I2C bus.",
                      [], [str(part.get("name")), seen[address]])
            else:
                seen[address] = str(part.get("name"))

    for part in verifications:
        powered = any(classify_pin(pin, part.get("protocols") or [])[0] == "power" for pin in part.get("pins") or [])
        if powered and parse_voltage_range(part.get("operating_voltage")) is None:
            issue("info", "unknown_voltage", f"{part.get('name')}: operating voltage not found; check it before powering up.",
                  [], [str(part.get("name"))])

    if mapping.get("source") in {"stm32_default_af", "framework_api"}:
        issue("info", "provisional_map", _SOURCE_NOTE[mapping["source"]])
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda item: order[item["severity"]])
    return issues


def render_design_checks(issues: list[dict[str, Any]]) -> str:
    if not issues:
        return "## Design checks\n\nNo pin conflicts, reserved pins, logic-level or I2C address problems found.\n"
    icon = {"error": "✗", "warning": "!", "info": "i"}
    lines = ["## Design checks", ""]
    lines += [f"- {icon[item['severity']]} **{item['severity']}** — {item['message']}" for item in issues]
    return "\n".join(lines) + "\n"
