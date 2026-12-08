"""Turn PlatformIO/GCC output into a short, structured diagnosis.

The agent used to receive the last few thousand characters of the raw build
log. This module extracts what matters — each distinct error with its file and
line, flash/RAM usage, and a known fix for common embedded errors — so the
model fixes the right thing with a fraction of the tokens. Plain code only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_DIAG = re.compile(
    r"^(?P<file>[^\s:][^:\n]*\.(?:c|cc|cpp|cxx|h|hpp|ino|s|S)):(?P<line>\d+):(?:(?P<col>\d+):)?\s*"
    r"(?P<sev>fatal error|error|warning):\s*(?P<msg>.+)$",
    re.MULTILINE,
)
_UNDEFINED = re.compile(r"undefined reference to [`'](?P<sym>[^`']+)'")
_MULTIPLE = re.compile(r"multiple definition of [`'](?P<sym>[^`']+)'")
_SIZE = re.compile(r"^(?P<kind>RAM|Flash):\s*\[[^\]]*\]\s*(?P<pct>[\d.]+)%\s*\(used (?P<used>\d+) bytes from (?P<total>\d+) bytes\)", re.MULTILINE)
_OVERFLOW = re.compile(r"region [`'](?P<region>[A-Za-z_]+)' overflowed by (?P<bytes>\d+) bytes")

# Header -> PlatformIO library that provides it.
HEADER_LIBRARIES = {
    "Adafruit_BME280.h": "adafruit/Adafruit BME280 Library",
    "Adafruit_BMP280.h": "adafruit/Adafruit BMP280 Library",
    "Adafruit_Sensor.h": "adafruit/Adafruit Unified Sensor",
    "Adafruit_SSD1306.h": "adafruit/Adafruit SSD1306",
    "Adafruit_GFX.h": "adafruit/Adafruit GFX Library",
    "Adafruit_MAX31865.h": "adafruit/Adafruit MAX31865 library",
    "Adafruit_MPU6050.h": "adafruit/Adafruit MPU6050",
    "Adafruit_NeoPixel.h": "adafruit/Adafruit NeoPixel",
    "Adafruit_ADS1X15.h": "adafruit/Adafruit ADS1X15",
    "Adafruit_INA219.h": "adafruit/Adafruit INA219",
    "RTClib.h": "adafruit/RTClib",
    "DHT.h": "adafruit/DHT sensor library",
    "OneWire.h": "paulstoffregen/OneWire",
    "DallasTemperature.h": "milesburton/DallasTemperature",
    "TinyGPS++.h": "mikalhart/TinyGPSPlus",
    "TinyGPSPlus.h": "mikalhart/TinyGPSPlus",
    "ModbusMaster.h": "4-20ma/ModbusMaster",
    "PubSubClient.h": "knolleary/PubSubClient",
    "ArduinoJson.h": "bblanchon/ArduinoJson",
    "LiquidCrystal_I2C.h": "marcoschwartz/LiquidCrystal_I2C",
    "ESP32Servo.h": "madhephaestus/ESP32Servo",
    "U8g2lib.h": "olikraus/U8g2",
    "FastLED.h": "fastled/FastLED",
    "MPU6050.h": "electroniccats/MPU6050",
    "VL53L0X.h": "pololu/VL53L0X",
    "MFRC522.h": "miguelbalboa/MFRC522",
    "HX711.h": "bogde/HX711",
    "AccelStepper.h": "waspinator/AccelStepper",
    "IRremote.hpp": "z3t0/IRremote",
}
_ARDUINO_API = {"Serial", "digitalWrite", "digitalRead", "pinMode", "delay", "millis", "analogRead", "Wire", "SPI", "String"}
_HAL_FUNC = re.compile(r"^HAL_(?P<module>[A-Z0-9]+?)(?:Ex)?_")


@dataclass
class Diagnostic:
    severity: str
    message: str
    file: str = ""
    line: int = 0
    fix: str = ""
    symbol: str = ""

    @property
    def key(self) -> str:
        return f"{self.file}:{self.line}:{self.message}" if self.file else self.message


@dataclass
class BuildDiagnosis:
    errors: list[Diagnostic] = field(default_factory=list)
    warnings: list[Diagnostic] = field(default_factory=list)
    size: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def signature(self) -> frozenset[str]:
        """Identity of the error set, to spot a fix that changed nothing."""
        return frozenset(re.sub(r":\d+:", ":", error.key) for error in self.errors)


def _fix_for(message: str, symbol: str = "") -> str:
    text = message
    header = re.search(r"([\w.+/-]+\.(?:h|hpp)): No such file or directory", text)
    if header:
        name = header.group(1).split("/")[-1]
        if name in HEADER_LIBRARIES:
            return f"Add the library: install_library or lib_deps = {HEADER_LIBRARIES[name]}."
        if name.lower().startswith("stm32") and "hal" in name.lower():
            return "STM32 HAL header missing: the project framework/board is not STM32Cube for this MCU family; check platformio.ini board and framework."
        if name in {"Arduino.h", "Wire.h", "SPI.h"}:
            return "Arduino header in a non-Arduino project: set framework = arduino or use the native HAL/ESP-IDF API instead."
        return f"No library provides {name}: search_libraries('{name.rsplit('.', 1)[0]}') and add it to lib_deps, or fix the include name."
    if symbol:
        hal = _HAL_FUNC.match(symbol)
        if hal:
            module = hal.group("module")
            return (f"{symbol} is not linked: enable HAL_{module}_MODULE_ENABLED in the *_hal_conf.h file "
                    f"and make sure the {module} HAL driver is part of the build.")
        if symbol in {"setup", "loop"}:
            return "Arduino needs both setup() and loop() defined in a .cpp/.ino file under src/."
        if symbol == "main":
            return "No main(): the entry file is missing from src/ or has a different name."
        return (f"{symbol} is declared but never defined (or defined in a file outside src/). "
                "If it is C called from C++, wrap the C header in extern \"C\".")
    multiple = _MULTIPLE.search(text)
    if multiple:
        return f"{multiple.group('sym')} is defined in two files: define it in one .c file, declare it extern in the header."
    declared = re.search(r"[`'‘](?P<name>\w+)['’] (?:undeclared|was not declared in this scope)", text)
    if declared:
        name = declared.group("name")
        if name in _ARDUINO_API:
            return f"{name} is an Arduino API: include <Arduino.h> or, if this is not an Arduino project, use the framework's own API."
        if name.startswith(("GPIO_", "HAL_", "RCC_", "SPI_", "I2C_", "UART_", "TIM_")):
            return f"{name} comes from the STM32 HAL: include the family HAL header (e.g. stm32f4xx_hal.h) or main.h."
        return f"{name} is not declared: add the #include that declares it, or fix the spelling."
    implicit = re.search(r"implicit declaration of function [`'‘](?P<name>\w+)", text)
    if implicit:
        return f"Add the #include or prototype that declares {implicit.group('name')}() before it is used."
    if "conflicting types" in text:
        return "The prototype and the definition disagree: make the header declaration match the function signature."
    if re.search(r"expected [`'‘;]", text):
        return "Syntax error: check the line above for a missing ';', brace or parenthesis."
    return ""


def parse_build_output(output: str) -> BuildDiagnosis:
    diagnosis = BuildDiagnosis()
    seen: set[str] = set()
    for match in _DIAG.finditer(output or ""):
        severity = "error" if "error" in match.group("sev") else "warning"
        diag = Diagnostic(
            severity=severity,
            message=match.group("msg").strip(),
            file=match.group("file").strip(),
            line=int(match.group("line")),
        )
        if diag.key in seen:
            continue
        seen.add(diag.key)
        if severity == "error":
            diag.fix = _fix_for(diag.message)
            diagnosis.errors.append(diag)
        else:
            diagnosis.warnings.append(diag)
    for match in _UNDEFINED.finditer(output or ""):
        symbol = match.group("sym")
        key = f"undefined reference to {symbol}"
        if key not in seen:
            seen.add(key)
            diagnosis.errors.append(Diagnostic("error", key, fix=_fix_for(key, symbol), symbol=symbol))
    for match in _MULTIPLE.finditer(output or ""):
        key = f"multiple definition of {match.group('sym')}"
        if key not in seen:
            seen.add(key)
            diagnosis.errors.append(Diagnostic("error", key, fix=_fix_for(match.group(0)), symbol=match.group("sym")))
    for match in _OVERFLOW.finditer(output or ""):
        key = f"{match.group('region')} overflowed by {match.group('bytes')} bytes"
        if key not in seen:
            seen.add(key)
            diagnosis.errors.append(Diagnostic(
                "error", key,
                fix="The firmware does not fit: build with -Os, drop float printf/large buffers, or move constant tables to flash.",
            ))
    for match in _SIZE.finditer(output or ""):
        diagnosis.size[match.group("kind")] = {
            "percent": float(match.group("pct")),
            "used": int(match.group("used")),
            "total": int(match.group("total")),
        }
    return diagnosis


def _context(files: dict[str, Any] | None, path: str, line: int, radius: int = 2) -> str:
    meta = (files or {}).get(path) or (files or {}).get(path.lstrip("./"))
    content = (meta or {}).get("content") if isinstance(meta, dict) else None
    if not content or line <= 0:
        return ""
    lines = content.splitlines()
    start, end = max(1, line - radius), min(len(lines), line + radius)
    return "\n".join(f"{'>' if n == line else ' '} {n:4d} | {lines[n - 1]}" for n in range(start, end + 1))


def summarize_build(
    *,
    success: bool,
    output: str,
    files: dict[str, Any] | None = None,
    max_errors: int = 10,
    max_warnings: int = 5,
) -> str:
    """A compact report for the model: errors with code, fixes, size."""
    diagnosis = parse_build_output(output)
    parts: list[str] = []
    for kind in ("Flash", "RAM"):
        usage = diagnosis.size.get(kind)
        if usage:
            flag = " ⚠ nearly full" if usage["percent"] >= 90 else ""
            parts.append(f"{kind}: {usage['percent']:.1f}% ({usage['used']} of {usage['total']} bytes){flag}")
    if diagnosis.errors:
        parts.append(f"\n{len(diagnosis.errors)} error(s):")
        for index, error in enumerate(diagnosis.errors[:max_errors], 1):
            where = f"{error.file}:{error.line}: " if error.file else ""
            parts.append(f"{index}. {where}{error.message}")
            snippet = _context(files, error.file, error.line)
            if snippet:
                parts.append(snippet)
            if error.fix:
                parts.append(f"   Likely fix: {error.fix}")
        if len(diagnosis.errors) > max_errors:
            parts.append(f"... and {len(diagnosis.errors) - max_errors} more; fix these first, later errors are often caused by earlier ones.")
    if diagnosis.warnings:
        parts.append(f"\n{len(diagnosis.warnings)} warning(s):")
        parts.extend(
            f"- {w.file}:{w.line}: {w.message}" for w in diagnosis.warnings[:max_warnings]
        )
    if not success and not diagnosis.errors:
        tail = (output or "").strip()[-1500:]
        parts.append("\nNo compiler errors were recognised; last part of the log:\n" + tail)
    return "\n".join(parts).strip()
