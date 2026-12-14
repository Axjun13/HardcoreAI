"""Pin rules for more chip families (the config check's "pins in code").

``config_checks`` covers STM32 (HAL), ESP32 and the Arduino AVR boards. This
module adds families whose rules hold for every board built on the chip:

* ESP8266: GPIO0-16 + A0, flash pins 6-11, one ADC input, no interrupt on
  GPIO16, boot-strapping GPIO0/2/15, Serial on GPIO1/3; NodeMCU/Wemos
  D-names (D1 = GPIO5) are translated first.
* RP2040: GPIO0-29, ADC only on GPIO26-29; the Pico's internal pins.
* Classic ATtiny: I/O count read from the part's avr-libc header, RESET pin,
  PWM pins on the 8-pin parts.
* tinyAVR 0/1/2-series and megaAVR-0: I/O count from the package code,
  the UPDI pin.
* SAMD21/SAMD51: port pins (PA17, PORT_PB08) against the package (E/G/J/N/P),
  USB and SWD pins.
* nRF52: P0.xx/P1.xx pins per chip, the NFC and reset pins.
"""

from __future__ import annotations

import re
from typing import Any

FAMILIES = {"ESP8266", "RP2040", "AVR-Tiny", "megaAVR-0", "SAMD21", "SAMD51", "NRF52"}

# NodeMCU / Wemos D1 numbering on ESP8266
_ESP8266_D = {"D0": 16, "D1": 5, "D2": 4, "D3": 0, "D4": 2, "D5": 14, "D6": 12, "D7": 13, "D8": 15,
              "D9": 3, "D10": 1, "RX": 3, "TX": 1}


def _issue(severity: str, code: str, message: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message}


def _is_output(op: str, mode: str) -> bool:
    return op in {"digitalWrite", "analogWrite"} or (op == "pinMode" and mode.startswith("OUTPUT"))


def _uses_serial(code: str) -> bool:
    return re.search(r"\bSerial\s*\.\s*begin\s*\(", code) is not None


def issues(code: str, profile: Any, mcu: str, board_id: str = "") -> list[dict[str, str]]:
    """Pin problems in *code* for the board's family ([] for other families)."""
    from services.config_checks import arduino_pins_in_code

    key = getattr(profile, "key", "")
    if key not in FAMILIES:
        return []
    pins = arduino_pins_in_code(code)
    found: list[dict[str, str]] = []
    if key == "ESP8266":
        found = _esp8266(pins, code)
    elif key == "RP2040":
        found = _rp2040(pins, board_id)
    elif key == "AVR-Tiny":
        found = _tiny(pins, mcu)
    elif key == "megaAVR-0":
        found = _mega0(pins, mcu, board_id)
    elif key in ("SAMD21", "SAMD51"):
        found = _samd(code, mcu, key)
    elif key == "NRF52":
        found = _nrf52(code, mcu)
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for item in found:
        unique.setdefault((item["code"], item["message"]), item)
    return list(unique.values())


# -- ESP8266 -------------------------------------------------------------------------------------

def _esp8266(pins: list[tuple[int | str, str, str]], code: str) -> list[dict[str, str]]:
    out = []
    serial = _uses_serial(code)
    for pin, op, mode in pins:
        label = str(pin)
        if isinstance(pin, str):
            if pin == "A0":
                if op != "analogRead":
                    out.append(_issue("warning", "adc_pin_digital",
                                      "A0 is the ESP8266's analog input (TOUT); it cannot be used as a digital pin."))
                continue
            if pin not in _ESP8266_D:
                if re.fullmatch(r"A\d+", pin):
                    out.append(_issue("error", "pin_not_on_chip", f"{pin} does not exist: the ESP8266 has one analog "
                                                                  "input, A0."))
                continue
            label, pin = f"{pin} (GPIO{_ESP8266_D[pin]})", _ESP8266_D[pin]
        else:
            label = f"GPIO{pin}"
        if pin == 17:  # A0's number in the core
            continue
        if pin > 16:
            out.append(_issue("error", "pin_not_on_chip", f"{label} does not exist on the ESP8266 (GPIO0-16 and A0)."))
            continue
        if 6 <= pin <= 11:
            out.append(_issue("error", "flash_pin", f"{label} is wired to the module's SPI flash on ESP8266: using "
                                                    "it crashes the chip."))
            continue
        if op == "analogRead":
            out.append(_issue("error", "no_adc", f"analogRead({label}): the ESP8266 has one ADC input, A0; "
                                                 "GPIO pins cannot read analog values."))
        if op == "attachInterrupt" and pin == 16:
            out.append(_issue("error", "no_interrupt", "GPIO16 (D0) has no interrupt on the ESP8266; "
                                                       "attachInterrupt does not work there."))
        if pin in (0, 2, 15) and (_is_output(op, mode) or mode == "INPUT_PULLUP"):
            level = "LOW" if pin == 15 else "HIGH"
            out.append(_issue("warning", "strapping_pin", f"{label} is a boot-strapping pin on the ESP8266: it must "
                                                          f"be {level} at reset, so a load that pulls it the other "
                                                          "way stops the chip booting."))
        if serial and pin in (1, 3) and op in {"pinMode", "digitalWrite"}:
            out.append(_issue("warning", "serial_pin", f"{label} is Serial's {'TX' if pin == 1 else 'RX'} line; "
                                                       "using it as GPIO breaks serial output."))
    return out


# -- RP2040 ----------------------------------------------------------------------------------------

def _rp2040(pins: list[tuple[int | str, str, str]], board_id: str) -> list[dict[str, str]]:
    out = []
    arduino_numbering = board_id.startswith("nanorp2040")  # Nano RP2040 Connect uses D0-D21
    internal = {23: "the SMPS power-save control", 24: "VBUS sense", 29: "the VSYS/3 voltage divider (ADC3)"} \
        if board_id in ("pico", "rpipico") else {}
    for pin, op, _mode in pins:
        if isinstance(pin, str):
            if op == "analogRead" and re.fullmatch(r"A\d+", pin) and int(pin[1:]) > 3 and not arduino_numbering:
                out.append(_issue("error", "no_adc", f"analogRead({pin}): the RP2040 has four ADC inputs, A0-A3 "
                                                     "(GPIO26-29)."))
            continue
        if arduino_numbering:
            continue
        if pin > 29:
            out.append(_issue("error", "pin_not_on_chip", f"GPIO{pin} does not exist on the RP2040 (GPIO0-29)."))
            continue
        if op == "analogRead" and not 26 <= pin <= 29:
            out.append(_issue("error", "no_adc", f"analogRead({pin}): only GPIO26-29 (A0-A3) have the ADC on "
                                                 "the RP2040."))
        if pin in internal:
            out.append(_issue("warning", "board_internal_pin", f"GPIO{pin} is not on the Pico's header: it is "
                                                               f"{internal[pin]}."))
    return out


# -- AVR: classic ATtiny, tinyAVR 0/1/2, megaAVR-0 --------------------------------------------------

_TINY_RESET = {"ATTINY25": 5, "ATTINY45": 5, "ATTINY85": 5, "ATTINY24": 11, "ATTINY44": 11, "ATTINY84": 11,
               "ATTINY13": 5}
_TINY_PWM = {"ATTINY25": {0, 1, 4}, "ATTINY45": {0, 1, 4}, "ATTINY85": {0, 1, 4}, "ATTINY13": {0, 1}}
_NEW_TINY = re.compile(r"^ATTINY(\d{1,2})([012])([2467])$")
_UPDI_PINS = {"2": (6, 5), "4": (12, 11), "6": (18, 17), "7": (22, 21)}  # package code -> (I/O count, UPDI pin)


def _part(mcu: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (mcu or "").upper())


def classic_io_count(mcu: str) -> int | None:
    """Number of I/O pins of a classic AVR, from its avr-libc header (PORTB0-5 -> 6)."""
    try:
        from boards import avr_regs

        header = avr_regs.find_header(mcu)
        if header is None:
            return None
        registers = avr_regs.parse_header(str(header))["registers"]
    except Exception:  # noqa: BLE001
        return None
    count = 0
    for name, reg in registers.items():
        if re.fullmatch(r"PORT[A-L]", name):
            count += sum(1 for bit in reg["bits"] if re.fullmatch(rf"P(?:ORT)?{name[-1]}\d", bit))
    return count or None


def _tiny(pins: list[tuple[int | str, str, str]], mcu: str) -> list[dict[str, str]]:
    part = _part(mcu)
    new = _NEW_TINY.match(part)
    if new:
        count, updi = _UPDI_PINS[new.group(3)]
        return _range_and_updi(pins, mcu, count, updi)
    out = []
    base = next((p for p in _TINY_RESET if part.startswith(p)), None)
    count = classic_io_count(mcu)
    for pin, op, _mode in pins:
        if not isinstance(pin, int):
            continue
        if count and pin >= count:
            out.append(_issue("error", "pin_not_on_chip", f"Pin {pin} does not exist on the {mcu} "
                                                          f"({count} I/O pins: 0-{count - 1})."))
            continue
        if base and pin == _TINY_RESET[base]:
            out.append(_issue("warning", "reset_pin", f"Pin {pin} is the {mcu}'s RESET pin: as I/O it needs the "
                                                      "RSTDISBL fuse, after which the chip can no longer be "
                                                      "programmed over ISP."))
        if base in _TINY_PWM and op == "analogWrite" and pin not in _TINY_PWM[base]:
            out.append(_issue("warning", "no_pwm", f"analogWrite({pin}, ...): pin {pin} has no PWM on the {mcu} "
                                                   f"(PWM pins: {', '.join(map(str, sorted(_TINY_PWM[base])))})."))
    return out


def _mega0(pins: list[tuple[int | str, str, str]], mcu: str, board_id: str) -> list[dict[str, str]]:
    if board_id in ("nano_every", "uno_wifi_rev2"):
        out = []
        for pin, _op, _mode in pins:
            if isinstance(pin, int) and pin > 21:
                out.append(_issue("error", "pin_not_on_board", f"Pin {pin} does not exist on this board "
                                                               "(D0-D21; A0-A7 are 14-21)."))
        return out
    part = _part(mcu)
    count = 41 if part.endswith("9") else 27  # 48-pin x09 / 28-32-pin x08
    return _range_and_updi(pins, mcu, count, None)


def _range_and_updi(pins: list[tuple[int | str, str, str]], mcu: str, count: int,
                    updi: int | None) -> list[dict[str, str]]:
    out = []
    for pin, _op, _mode in pins:
        if not isinstance(pin, int):
            continue
        if pin >= count:
            out.append(_issue("error", "pin_not_on_chip", f"Pin {pin} does not exist on the {mcu} "
                                                          f"({count} I/O pins: 0-{count - 1})."))
        elif updi is not None and pin == updi:
            out.append(_issue("warning", "updi_pin", f"Pin {pin} is the {mcu}'s UPDI programming pin: as I/O it "
                                                     "needs a fuse change, and then only a high-voltage programmer "
                                                     "can reprogram the chip."))
    return out


# -- port-pin names: SAMD, nRF52 ----------------------------------------------------------------------

_SAMD_PIN = re.compile(r"\b(?:PORT_|PIN_)?P([A-D])(\d{2})\b")
_SAMD_PB = {
    "SAMD21G": {2, 3, 8, 9, 10, 11, 22, 23},
    "SAMD21J": set(range(0, 18)) | {22, 23, 30, 31},
    "SAMD51G": {2, 3, 8, 9, 10, 11, 22, 23},
    "SAMD51J": set(range(0, 18)) | {22, 23, 30, 31},
}
_SAMD21E_PA = set(range(0, 12)) | set(range(14, 20)) | set(range(22, 26)) | {27, 28, 30, 31}


def _samd(code: str, mcu: str, family: str) -> list[dict[str, str]]:
    part = _part(mcu)
    package = part[len(family)] if len(part) > len(family) else ""  # SAMD21G18A -> G
    usb = re.search(r"\bSerial\s*\.\s*begin\s*\(|\bSerialUSB\b|\bUSBDevice\b|\bKeyboard\b|\bMouse\b", code)
    out = []
    for port, number in sorted({(m.group(1), int(m.group(2))) for m in _SAMD_PIN.finditer(code)}):
        name = f"P{port}{number:02d}"
        if number > 31:
            out.append(_issue("error", "pin_not_on_chip", f"{name} does not exist (ports have pins 00-31)."))
            continue
        exists = True
        if port in ("C", "D"):
            exists = package in ("N", "P")
        elif port == "B":
            if package == "E":
                exists = False
            elif f"{family}{package}" in _SAMD_PB:
                exists = number in _SAMD_PB[f"{family}{package}"]
        elif port == "A" and family == "SAMD21" and package == "E":
            exists = number in _SAMD21E_PA
        if not exists:
            out.append(_issue("error", "pin_not_on_package", f"{name} is not on the {mcu} package "
                                                             f"({package or '?'} pin-count variant)."))
            continue
        if port == "A" and number in (24, 25) and usb:
            out.append(_issue("warning", "usb_pin", f"{name} is native USB D{'-' if number == 24 else '+'}; the "
                                                    "code also uses USB (Serial is USB on SAMD boards), so driving "
                                                    "it breaks the USB connection and uploads."))
        if port == "A" and number in (30, 31):
            out.append(_issue("warning", "swd_pin", f"{name} is SWD{'CLK' if number == 30 else 'IO'}: using it as "
                                                    "GPIO stops the debugger from connecting."))
    return out


_NRF_MAP = re.compile(r"NRF_GPIO_PIN_MAP\s*\(\s*(\d)\s*,\s*(\d{1,2})\s*\)")
_NRF_NAME = re.compile(r"\bP([01])[._](\d{1,2})\b")


def _nrf52(code: str, mcu: str) -> list[dict[str, str]]:
    part = _part(mcu)
    p1 = 16 if part.startswith("NRF52840") else 10 if part.startswith("NRF52833") else 0
    used = {(int(a), int(b)) for a, b in _NRF_MAP.findall(code)} | \
        {(int(a), int(b)) for a, b in _NRF_NAME.findall(code)}
    out = []
    for port, number in sorted(used):
        name = f"P{port}.{number:02d}"
        if port == 0 and number > 31 or port == 1 and number >= p1:
            limit = "no port 1" if not p1 else f"P1.00-P1.{p1 - 1:02d}"
            out.append(_issue("error", "pin_not_on_chip", f"{name} does not exist on the {mcu} (P0.00-P0.31, {limit})."))
            continue
        if port == 0 and number in (9, 10) and "CONFIG_NFCT_PINS_AS_GPIOS" not in code \
                and "NFCPINS" not in code.upper():
            out.append(_issue("warning", "nfc_pin", f"{name} is an NFC antenna pin: it works as GPIO only after "
                                                    "UICR.NFCPINS is cleared (CONFIG_NFCT_PINS_AS_GPIOS)."))
        if port == 0 and number == 18 and "CONFIG_GPIO_AS_PINRESET" in code:
            out.append(_issue("warning", "reset_pin", f"{name} is set up as the pin reset (CONFIG_GPIO_AS_PINRESET); "
                                                      "it cannot also be used as GPIO."))
    return out
