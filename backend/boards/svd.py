"""CMSIS-SVD register database.

SVD files describe every peripheral, register and bit field of a part. They
ship with PlatformIO's ststm32 platform (``platforms/ststm32/misc/svd``).
Each file is parsed once into a SQLite cache (``data/svd_cache``) and used to:

* answer ``lookup_register`` queries from the agent (base addresses, register
  offsets, reset values, bit fields), and
* flag register or bit names in generated code that the part does not have.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
_lock = threading.Lock()


def _cache_dir() -> Path:
    from services.hardware import DATA_DIR

    return Path(os.getenv("SVD_CACHE_DIR", str(DATA_DIR / "svd_cache")))


def svd_dirs() -> list[Path]:
    """Folders searched for .svd files: $SVD_DIR, then PlatformIO platforms."""
    dirs = []
    if os.getenv("SVD_DIR"):
        dirs.append(Path(os.environ["SVD_DIR"]))
    try:
        from services.hardware import platformio_core_dir

        platforms = platformio_core_dir() / "platforms"
        if platforms.is_dir():
            dirs.extend(sorted(p / "misc" / "svd" for p in platforms.iterdir() if (p / "misc" / "svd").is_dir()))
    except Exception:
        pass
    return [d for d in dirs if d.is_dir()]


def _stem_matches(stem: str, mcu: str) -> bool:
    """SVD stems use x as a wildcard: STM32F103xx matches STM32F103C8T6."""
    stem, mcu = stem.upper(), mcu.upper()
    if len(mcu) < len(stem):
        return False
    return all(s == "X" or s == m for s, m in zip(stem, mcu))


def find_svd(mcu: str) -> Path | None:
    """The most specific SVD file for *mcu*, or None."""
    mcu = re.sub(r"[^A-Za-z0-9]", "", mcu or "")
    best: tuple[int, Path] | None = None
    for folder in svd_dirs():
        for path in folder.glob("*.svd"):
            # Dual-core parts have one file per core (STM32H755_CM7); prefer
            # the main core's file over the other one.
            stem, _, core = path.stem.partition("_")
            if _stem_matches(stem, mcu):
                # Prefer longer stems, then fewer wildcards, then the M7/M33 core.
                score = len(stem) * 10 - stem.upper().count("X") - (1 if core.upper() == "CM4" else 0)
                if best is None or score > best[0]:
                    best = (score, path)
    return best[1] if best else None


# -- parsing --------------------------------------------------------------------


def _int(text: str | None, default: int | None = None) -> int | None:
    if text is None:
        return default
    text = text.strip().lower().replace("#", "0b")
    try:
        return int(text, 0)
    except ValueError:
        return default


def _child_text(node: ET.Element, tag: str) -> str | None:
    child = node.find(tag)
    return child.text.strip() if child is not None and child.text else None


def _expand(node: ET.Element, name: str) -> list[tuple[str, int]]:
    """Expand SVD dim arrays: name "ISER%s" with dim 3 -> ISER0..ISER2."""
    dim = _int(_child_text(node, "dim"))
    if not dim or "%s" not in name:
        return [(name.replace("[%s]", "").replace("%s", ""), 0)]
    increment = _int(_child_text(node, "dimIncrement"), 0) or 0
    index_text = _child_text(node, "dimIndex")
    if index_text and "-" in index_text and "," not in index_text:
        start, end = index_text.split("-")
        indices = [str(i) for i in range(int(start), int(end) + 1)] if start.isdigit() else list(
            map(chr, range(ord(start), ord(end) + 1))
        )
    elif index_text:
        indices = index_text.split(",")
    else:
        indices = [str(i) for i in range(dim)]
    return [(name.replace("[%s]", i).replace("%s", i), n * increment) for n, i in enumerate(indices[:dim])]


def parse_svd(path: Path) -> dict[str, Any]:
    root = ET.parse(path).getroot()
    device = _child_text(root, "name") or path.stem
    default_size = _int(_child_text(root, "size"), 32)
    peripherals: dict[str, dict[str, Any]] = {}
    nodes = root.find("peripherals")
    for node in nodes if nodes is not None else []:
        name = _child_text(node, "name") or ""
        derived = node.get("derivedFrom")
        base = peripherals.get(derived) if derived else None
        registers = []
        regs = node.find("registers")
        for reg in (regs.iter("register") if regs is not None else []):
            reg_name = _child_text(reg, "name") or ""
            offset = _int(_child_text(reg, "addressOffset"), 0) or 0
            fields = []
            for field in reg.iter("field"):
                bit_offset = _int(_child_text(field, "bitOffset"))
                bit_width = _int(_child_text(field, "bitWidth"))
                bit_range = _child_text(field, "bitRange")
                if bit_offset is None and bit_range:
                    high, low = (int(x) for x in bit_range.strip("[]").split(":"))
                    bit_offset, bit_width = low, high - low + 1
                for field_name, _ in _expand(field, _child_text(field, "name") or ""):
                    fields.append({
                        "name": field_name,
                        "bit_offset": bit_offset or 0,
                        "bit_width": bit_width or 1,
                        "description": " ".join((_child_text(field, "description") or "").split()),
                    })
            for expanded, extra in _expand(reg, reg_name):
                registers.append({
                    "name": expanded,
                    "offset": offset + extra,
                    "size": _int(_child_text(reg, "size"), default_size),
                    "reset": _int(_child_text(reg, "resetValue"), 0),
                    "description": " ".join((_child_text(reg, "description") or "").split()),
                    "fields": fields,
                })
        if not registers and base:
            registers = base["registers"]
        peripherals[name] = {
            "name": name,
            "base": _int(_child_text(node, "baseAddress"), 0) or 0,
            "group": _child_text(node, "groupName") or (base or {}).get("group") or re.sub(r"\d+$", "", name),
            "description": " ".join((_child_text(node, "description") or (base or {}).get("description") or "").split()),
            "derived_from": derived or "",
            "registers": registers,
        }
    return {"device": device, "peripherals": list(peripherals.values())}


# -- cache ----------------------------------------------------------------------


def _cache_path(svd: Path) -> Path:
    return _cache_dir() / f"{svd.stem}.v{SCHEMA_VERSION}.sqlite3"


def _build_cache(svd: Path, target: Path) -> None:
    data = parse_svd(svd)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(str(tmp))) as conn, conn:
        conn.executescript(
            "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
            "CREATE TABLE peripherals(name TEXT PRIMARY KEY, base INTEGER, grp TEXT, description TEXT, derived_from TEXT);"
            "CREATE TABLE registers(peripheral TEXT, name TEXT, offset INTEGER, size INTEGER, reset INTEGER, description TEXT,"
            " PRIMARY KEY(peripheral, name));"
            "CREATE TABLE fields(peripheral TEXT, register TEXT, name TEXT, bit_offset INTEGER, bit_width INTEGER, description TEXT);"
            "CREATE INDEX fields_reg ON fields(peripheral, register);"
        )
        conn.execute("INSERT INTO meta VALUES('device', ?)", (data["device"],))
        conn.execute("INSERT INTO meta VALUES('source', ?)", (svd.name,))
        for p in data["peripherals"]:
            conn.execute("INSERT OR REPLACE INTO peripherals VALUES(?,?,?,?,?)",
                         (p["name"], p["base"], p["group"], p["description"], p["derived_from"]))
            for r in p["registers"]:
                conn.execute("INSERT OR REPLACE INTO registers VALUES(?,?,?,?,?,?)",
                             (p["name"], r["name"], r["offset"], r["size"], r["reset"], r["description"]))
                conn.executemany("INSERT INTO fields VALUES(?,?,?,?,?,?)", [
                    (p["name"], r["name"], f["name"], f["bit_offset"], f["bit_width"], f["description"])
                    for f in r["fields"]
                ])
    os.replace(tmp, target)


class RegisterDB:
    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.source = source

    def _rows(self, sql: str, args: tuple = ()) -> list[tuple]:
        with closing(sqlite3.connect(str(self.path))) as conn:
            return conn.execute(sql, args).fetchall()

    def peripherals(self) -> list[str]:
        return [r[0] for r in self._rows("SELECT name FROM peripherals ORDER BY name")]

    def peripheral(self, name: str) -> tuple | None:
        rows = self._rows("SELECT name, base, grp, description FROM peripherals WHERE upper(name)=?", (name.upper(),))
        return rows[0] if rows else None

    def registers(self, peripheral: str) -> list[tuple]:
        return self._rows(
            "SELECT name, offset, size, reset, description FROM registers WHERE peripheral=? ORDER BY offset",
            (peripheral,),
        )

    def fields(self, peripheral: str, register: str) -> list[tuple]:
        return self._rows(
            "SELECT name, bit_offset, bit_width, description FROM fields WHERE peripheral=? AND register=? "
            "ORDER BY bit_offset",
            (peripheral, register),
        )

    def group_registers(self, group: str) -> dict[str, set[str]]:
        """register name -> field names, over every peripheral of a group (e.g. USART)."""
        rows = self._rows(
            "SELECT r.name, f.name FROM registers r JOIN peripherals p ON p.name = r.peripheral "
            "LEFT JOIN fields f ON f.peripheral = r.peripheral AND f.register = r.name "
            "WHERE upper(p.grp)=? OR upper(p.name)=?",
            (group.upper(), group.upper()),
        )
        result: dict[str, set[str]] = {}
        for reg, field in rows:
            result.setdefault(reg.upper(), set())
            if field:
                result[reg.upper()].add(field.upper())
        return result

    def groups(self) -> set[str]:
        return {str(r[0]).upper() for r in self._rows("SELECT DISTINCT grp FROM peripherals")}


def register_db(mcu: str) -> RegisterDB | None:
    svd = find_svd(mcu)
    if svd is None:
        return None
    target = _cache_path(svd)
    with _lock:
        if not target.exists() or target.stat().st_mtime < svd.stat().st_mtime:
            _build_cache(svd, target)
    return RegisterDB(target, svd.name)


# One STM32F1 SVD file covers every flash density of a line, so it lists
# peripherals that smaller parts do not have. The flash-size letter after the
# package letter gives the density (RM0008, "Low/medium/high/XL-density").
_F1_PART = re.compile(r"STM32F10[0-3]([A-Z])([0-9A-Z])", re.I)
_F1_DENSITY = {"4": "low", "6": "low", "8": "medium", "B": "medium",
               "C": "high", "D": "high", "E": "high", "F": "xl", "G": "xl"}
_F1_NOT_IN = {
    # Present only from high density up.
    "medium": {"UART4", "UART5", "TIM5", "TIM6", "TIM7", "TIM8", "SPI3", "DAC", "SDIO", "FSMC", "ADC3", "DMA2"},
    "xl": set(),
    "high": {"TIM9", "TIM10", "TIM11", "TIM12", "TIM13", "TIM14"},
}
_F1_NOT_IN["low"] = _F1_NOT_IN["medium"] | {"USART3", "I2C2", "SPI2", "TIM4"}
_F1_NOT_IN["medium"] = _F1_NOT_IN["medium"] | _F1_NOT_IN["high"]
_F1_NOT_IN["low"] = _F1_NOT_IN["low"] | _F1_NOT_IN["high"]


def f1_density(mcu: str) -> str:
    match = _F1_PART.search(mcu or "")
    return _F1_DENSITY.get(match.group(2).upper(), "") if match else ""


def peripheral_instances(mcu: str) -> set[str]:
    db = register_db(mcu)
    if not db:
        return set()
    found = {name.upper() for name in db.peripherals()}
    density = f1_density(mcu)
    if density:
        found -= _F1_NOT_IN[density]
    return found


# -- lookup -----------------------------------------------------------------------

_QUERY = re.compile(r"^\s*([A-Za-z][A-Za-z0-9]*)\s*(?:->|_|\.|\s)?\s*([A-Za-z][A-Za-z0-9_]*)?\s*$")


def register_address(mcu: str, query: str) -> tuple[str, int, int] | None:
    """(PERIPH->REG, address, size in bits) for "USART1->BRR" or "RCC_CR"."""
    db = register_db(mcu)
    if db is None:
        return None
    match = _QUERY.match((query or "").strip().replace("->", "_"))
    if not match or not match.group(2):
        return None
    head, rest = match.group(1).upper(), match.group(2).upper()
    info = db.peripheral(head)
    if info is None:
        return None
    for name, offset, size, _reset, _desc in db.registers(info[0]):
        if name.upper() == rest:
            return f"{info[0]}->{name}", info[1] + offset, int(size or 32)
    return None


def lookup(mcu: str, query: str, max_registers: int = 40) -> str:
    """Human-readable answer for ``USART1``, ``USART1->BRR``, ``RCC_APB2ENR``
    or ``USART_CR1_UE``."""
    db = register_db(mcu)
    if db is None:
        return f"No SVD register file found for {mcu}."
    query = (query or "").strip()
    match = _QUERY.match(query.replace("->", "_"))
    if not match:
        return "Give a peripheral (USART1), a register (USART1->BRR or RCC_APB2ENR) or a bit (USART_CR1_UE)."
    head, rest = match.group(1).upper(), (match.group(2) or "").upper()

    peripheral = db.peripheral(head)
    candidates = [peripheral[0]] if peripheral else [
        p for p in db.peripherals() if re.sub(r"\d+$", "", p.upper()) == head
    ]
    if not candidates:
        return f"{mcu} ({db.source}) has no peripheral {head}. Peripherals: " + ", ".join(db.peripherals())
    name = candidates[0]
    info = db.peripheral(name)
    base = info[1]
    lines = [f"{name} on {mcu} (from {db.source}): base address 0x{base:08X}. {info[3]}".rstrip()]
    if not peripheral and len(candidates) > 1:
        lines.append("Same layout in: " + ", ".join(candidates))

    registers = db.registers(name)
    if not rest:
        for reg in registers[:max_registers]:
            lines.append(f"- {reg[0]} at offset 0x{reg[1]:02X} (0x{base + reg[1]:08X}), reset 0x{(reg[3] or 0):08X}: {reg[4]}")
        if len(registers) > max_registers:
            lines.append(f"... and {len(registers) - max_registers} more registers")
        return "\n".join(lines)

    by_name = {reg[0].upper(): reg for reg in registers}
    register_name, field_name = rest, ""
    if rest not in by_name:
        for candidate in sorted(by_name, key=len, reverse=True):
            if rest.startswith(candidate + "_"):
                register_name, field_name = candidate, rest[len(candidate) + 1:]
                break
        else:
            return "\n".join(lines + [f"{name} has no register {rest}. Registers: " + ", ".join(sorted(by_name))])
    reg = by_name[register_name]
    lines.append(
        f"{name}->{reg[0]} at offset 0x{reg[1]:02X} (0x{base + reg[1]:08X}), {reg[2]} bits, reset 0x{(reg[3] or 0):08X}: {reg[4]}"
    )
    fields = db.fields(name, reg[0])
    if field_name:
        hit = [f for f in fields if f[0].upper() == field_name or field_name.startswith(f[0].upper())]
        if not hit:
            lines.append(f"{reg[0]} has no bit field {field_name}. Fields: " + ", ".join(f[0] for f in fields))
            return "\n".join(lines)
        fields = hit
    for f in fields:
        bits = f"bit {f[1]}" if f[2] == 1 else f"bits {f[1] + f[2] - 1}:{f[1]}"
        lines.append(f"- {f[0]} ({bits}): {f[3]}")
    return "\n".join(lines)


# -- checking generated code --------------------------------------------------------

_REG_ACCESS = re.compile(r"\b([A-Z][A-Z0-9]*?\d*)->([A-Z][A-Z0-9_]*)\b")
_BIT_MACRO = re.compile(r"\b([A-Z][A-Z0-9]*)_([A-Z][A-Z0-9]*)_([A-Z0-9][A-Z0-9_]*)\b")
_SUFFIXES = re.compile(r"_(?:POS|MSK)$")


def check_code(mcu: str, code: str) -> dict[str, Any]:
    """Register and bit names in *code* that the part's SVD does not define.

    Only names that look like register access are judged: ``PERIPH->REG``
    and CMSIS bit macros ``GROUP_REG_FIELD`` whose register exists. Anything
    else (HAL constants such as ``GPIO_MODE_OUTPUT_PP``) is left alone.
    """
    db = register_db(mcu)
    if db is None:
        return {"status": "skipped", "issues": [], "detail": f"No SVD register file for {mcu}."}
    peripherals = {p.upper() for p in db.peripherals()}
    groups = db.groups()
    issues: list[dict[str, str]] = []
    seen: set[str] = set()
    group_cache: dict[str, dict[str, set[str]]] = {}

    def layout(group: str) -> dict[str, set[str]]:
        if group not in group_cache:
            group_cache[group] = db.group_registers(group)
        return group_cache[group]

    for match in _REG_ACCESS.finditer(code):
        periph, reg = match.group(1), match.group(2)
        if code[match.end():match.end() + 1] in {".", "["}:
            continue  # a register cluster or array (SERCOM0->USART.CTRLA), not a plain register
        key = f"{periph}->{reg}"
        if key in seen:
            continue
        seen.add(key)
        if periph not in peripherals:
            # Handles and typedef'd pointers (hspi1->Instance) are not peripherals.
            continue
        registers = db.registers(next(p for p in db.peripherals() if p.upper() == periph))
        names = {r[0].upper() for r in registers}
        if reg not in names:
            issues.append({"severity": "error", "code": "unknown_register",
                           "message": f"{key}: {periph} has no register {reg} on {mcu}."})

    for match in _BIT_MACRO.finditer(code):
        group, reg, field = match.group(1), match.group(2), _SUFFIXES.sub("", match.group(3))
        key = f"{group}_{reg}_{field}"
        if key in seen or group not in groups:
            continue
        seen.add(key)
        fields = layout(group).get(reg)
        if fields is None or not fields:
            continue  # not a register of this group: a HAL constant, not a bit name
        if any(field.startswith(f) or f.startswith(field) for f in fields):
            continue
        issues.append({"severity": "warning", "code": "unknown_bit",
                       "message": f"{match.group(0)}: {group} register {reg} has no bit field {field} on {mcu}."})

    status = "failed" if any(i["severity"] == "error" for i in issues) else "warnings" if issues else "passed"
    return {"status": status, "issues": issues, "detail": f"Checked against {db.source}."}
