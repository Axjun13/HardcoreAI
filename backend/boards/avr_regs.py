"""AVR register data from avr-libc's device headers.

AVR parts have no SVD files; avr-libc ships one ``io*.h`` header per part
(``iom328p.h``) with every register (``#define UCSR0A _SFR_MEM8(0xC0)``) and
bit (``#define UDRE0 5``). They come with PlatformIO's ``toolchain-atmelavr``
package, installed the first time an AVR project is built.

Used like ``boards.svd``: register lookups for the agent, and a check that
flags register or bit names in code that exist on other AVR parts but not on
this one (``UCSR1A`` on an ATmega328P).
"""

from __future__ import annotations

import json
import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

_lock = threading.Lock()
_REG = re.compile(r"^\s*#\s*define\s+([A-Z][A-Z0-9_]*)\s+_SFR_(IO|MEM)(8|16)\s*\(\s*(0[xX][0-9A-Fa-f]+)\s*\)", re.M)
_BIT = re.compile(r"^\s*#\s*define\s+([A-Z][A-Z0-9_]*)\s+([0-7])\s*(?:/\*.*)?$", re.M)
_IO_MAP = re.compile(r"defined\s*\(\s*__AVR_(\w+?)__\s*\)[^\n]*\n\s*#\s*include\s*<avr/(io\w+\.h)>")


def include_dirs() -> list[Path]:
    """avr/include folders: $AVR_INCLUDE_DIR, then PlatformIO's AVR toolchains."""
    dirs: list[Path] = []
    if os.getenv("AVR_INCLUDE_DIR"):
        dirs.append(Path(os.environ["AVR_INCLUDE_DIR"]))
    try:
        from services.hardware import platformio_packages_dir

        packages = platformio_packages_dir()
        if packages.is_dir():
            dirs += sorted(packages.glob("toolchain-atmelavr*/avr/include"))
    except Exception:  # noqa: BLE001
        pass
    return [d for d in dirs if (d / "avr" / "io.h").is_file()]


def _part_key(mcu: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (mcu or "").upper())


@lru_cache(maxsize=8)
def _io_map(include: str) -> dict[str, str]:
    """Part key (ATMEGA328P) -> header file name (iom328p.h), from avr/io.h."""
    text = (Path(include) / "avr" / "io.h").read_text(encoding="utf-8", errors="replace")
    return {_part_key(part): header for part, header in _IO_MAP.findall(text)}


def find_header(mcu: str) -> Path | None:
    key = _part_key(mcu)
    for include in include_dirs():
        header = _io_map(str(include)).get(key)
        if header and (include / "avr" / header).is_file():
            return include / "avr" / header
    return None


_INCLUDE = re.compile(r"^\s*#\s*include\s*<avr/(io\w+\.h)>", re.M)


def _header_text(path: Path, depth: int = 0) -> str:
    """The header with the shared family headers it includes inlined
    (iom2560.h only includes iomxx0_1.h)."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if depth >= 3:
        return text
    return _INCLUDE.sub(lambda m: _header_text(path.with_name(m.group(1)), depth + 1)
                        if path.with_name(m.group(1)).is_file() else m.group(0), text)


@lru_cache(maxsize=64)
def parse_header(path: str) -> dict[str, Any]:
    """{registers: {name: {address, size, bits: {bit: n}}}} in data-space addresses."""
    text = _header_text(Path(path))
    registers: dict[str, dict[str, Any]] = {}
    events = sorted([(m.start(), "reg", m) for m in _REG.finditer(text)] +
                    [(m.start(), "bit", m) for m in _BIT.finditer(text)], key=lambda e: e[0])
    current: str | None = None
    for _, kind, match in events:
        if kind == "reg":
            name, space, size, address = match.groups()
            # _SFR_IO addresses are I/O space; data space is 0x20 higher.
            data_address = int(address, 16) + (0x20 if space == "IO" else 0)
            registers[name] = {"address": data_address, "size": int(size), "bits": {}}
            current = name
        elif current is not None:
            registers[current]["bits"].setdefault(match.group(1), int(match.group(2)))
    vectors = {name: int(num) for name, num in _VECT.findall(text)}
    return {"registers": registers, "vectors": vectors, "constants": _constants(text)}


_VECT = re.compile(r"^\s*#\s*define\s+(\w+_vect)\s+_VECTOR\s*\(\s*(\d+)\s*\)", re.M)
_DEFINE = re.compile(r"^\s*#\s*define\s+([A-Za-z_]\w*)[ \t]+([^\n]*?)\s*(?:/\*.*|//.*)?$", re.M)
_CONSTANT_NAMES = ("RAMSTART", "RAMEND", "FLASHEND", "E2END", "_VECTORS_SIZE", "_VECTOR_SIZE", "SPM_PAGESIZE")


def _constants(text: str) -> dict[str, int]:
    """Memory-layout numbers (RAMEND, FLASHEND, ...), evaluating the simple
    macro arithmetic the headers use (``RAMEND (RAMSTART + RAMSIZE - 1)``)."""
    defines = {name: value for name, value in _DEFINE.findall(text)}

    def value(name: str, depth: int = 0) -> int | None:
        expr = defines.get(name)
        if expr is None or depth > 8:
            return None
        expr = re.sub(r"\(\s*(?:unsigned\s+)?(?:int|long|char|uint\d+_t|signed)\s*\)", "", expr)
        expr = re.sub(r"\b(0[xX][0-9A-Fa-f]+|\d+)[uUlL]+\b", r"\1", expr)
        for ident in set(re.findall(r"\b[A-Za-z_]\w*\b", expr)) - {"x", "X"}:
            if re.fullmatch(r"0[xX][0-9A-Fa-f]+", ident):
                continue
            sub = value(ident, depth + 1)
            if sub is None:
                return None
            expr = re.sub(rf"\b{ident}\b", str(sub), expr)
        if not re.fullmatch(r"[0-9a-fA-FxX()+\-*/<>|&~ \t]+", expr):
            return None
        try:
            return int(eval(expr.replace("/", "//"), {"__builtins__": {}}, {}))  # noqa: S307 - digits/operators only
        except Exception:  # noqa: BLE001
            return None

    found = {name: value(name) for name in _CONSTANT_NAMES}
    return {k: v for k, v in found.items() if v is not None}


def _cache_file() -> Path:
    from services.hardware import DATA_DIR

    return Path(os.getenv("SVD_CACHE_DIR", str(DATA_DIR / "svd_cache"))) / "avr_names.v1.json"


def all_names() -> dict[str, set[str]]:
    """Register and bit names defined for any AVR part (to recognise AVR names)."""
    includes = include_dirs()
    if not includes:
        return {"registers": set(), "bits": set()}
    target = _cache_file()
    stamp = str((includes[0] / "avr" / "io.h").stat().st_mtime)
    with _lock:
        if target.is_file():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
                if data.get("stamp") == stamp:
                    return {"registers": set(data["registers"]), "bits": set(data["bits"])}
            except (OSError, ValueError, KeyError):
                pass
        registers: set[str] = set()
        bits: set[str] = set()
        for header in (includes[0] / "avr").glob("io*.h"):
            parsed = parse_header(str(header))["registers"]
            registers |= set(parsed)
            for reg in parsed.values():
                bits |= set(reg["bits"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"stamp": stamp, "registers": sorted(registers), "bits": sorted(bits)}),
                          encoding="utf-8")
        return {"registers": registers, "bits": bits}


def is_avr(mcu: str) -> bool:
    return bool(re.match(r"^(ATMEGA|ATTINY|AT90|ATXMEGA|AVR\d)", _part_key(mcu)))


def lookup(mcu: str, query: str) -> str:
    header = find_header(mcu)
    if header is None:
        return (f"No avr-libc header for {mcu}: build an AVR project once so PlatformIO installs "
                "toolchain-atmelavr, or set AVR_INCLUDE_DIR.")
    registers = parse_header(str(header))["registers"]
    name = (query or "").strip().upper()
    if name in registers:
        reg = registers[name]
        lines = [f"{name} on {mcu} (from avr-libc {header.name}): data address 0x{reg['address']:02X}"
                 + (f" (I/O 0x{reg['address'] - 0x20:02X}, usable with in/out/sbi/cbi)" if reg["address"] < 0x60 else "")
                 + f", {reg['size']} bits."]
        lines += [f"- {bit}: bit {n}" for bit, n in sorted(reg["bits"].items(), key=lambda kv: kv[1])]
        return "\n".join(lines)
    for reg_name, reg in registers.items():
        if name in reg["bits"]:
            return f"{name} on {mcu}: bit {reg['bits'][name]} of {reg_name} (0x{reg['address']:02X}), from avr-libc {header.name}."
    prefix = [r for r in registers if r.startswith(name)] if name else sorted(registers)
    if prefix:
        return f"{mcu} has no register {name}. Registers starting with it: " + ", ".join(sorted(prefix)[:60])
    return f"{mcu} ({header.name}) has no register or bit named {name}."


_TOKEN = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")


def check_code(mcu: str, code: str) -> dict[str, Any]:
    """Register and bit names that exist on some AVR part but not on *mcu*."""
    header = find_header(mcu)
    if header is None:
        return {"status": "skipped", "issues": [], "detail": f"No avr-libc header for {mcu}."}
    part = parse_header(str(header))["registers"]
    part_bits = {bit for reg in part.values() for bit in reg["bits"]}
    known = all_names()
    defined = set(re.findall(r"#\s*define\s+([A-Z][A-Z0-9_]*)", code))
    issues: list[dict[str, str]] = []
    seen: set[str] = set()
    for token in _TOKEN.findall(re.sub(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"", " ", code, flags=re.S)):
        if token in seen or token in defined or token in part or token in part_bits:
            continue
        seen.add(token)
        if token in known["registers"]:
            issues.append({"severity": "error", "code": "unknown_register",
                           "message": f"{token} is a register on other AVR parts, but {mcu} has no {token}."})
        elif token in known["bits"]:
            issues.append({"severity": "error", "code": "unknown_bit",
                           "message": f"{token} is a register bit on other AVR parts, but not on {mcu}."})
    status = "failed" if issues else "passed"
    return {"status": status, "issues": issues, "source": header.name}
