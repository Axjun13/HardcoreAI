"""Board compatibility: what each registry board can actually do in HardcoreAI.

Every board gets a capability record and one overall status. The status is
earned from evidence, never from the definition existing:

* ``full``         — builds with a toolchain this release compiled for real
                     (``data/board_validation.json``), has a working upload path, and the
                     clock and pin checks cover it.
* ``partial``      — project generation and the build configuration are valid
                     and the upload path is known, but this release has not
                     compiled for its platform, or the checks do not cover it.
* ``experimental`` — a third-party / deprecated PlatformIO platform, a board id
                     PlatformIO does not list, or no known upload method.
* ``unsupported``  — catalogue entry only: no toolchain is configured.

Physical-hardware validation is tracked separately (``data/board_hardware_validation.json``)
and is "not verified" unless a person recorded a test on a real board.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
from core.paths import BUNDLED_DATA_DIR  # noqa: E402

# Kept out of boards/: PlatformIO reads any boards/*.json in its working
# directory as custom board manifests and fails on these.
VALIDATION_PATH = BUNDLED_DATA_DIR / "board_validation.json"
HARDWARE_VALIDATION_PATH = BUNDLED_DATA_DIR / "board_hardware_validation.json"

STATUSES = ("full", "partial", "experimental", "unsupported")
STATUS_LABELS = {
    "full": "Fully supported",
    "partial": "Partially supported",
    "experimental": "Experimental",
    "unsupported": "Unsupported",
}

# PlatformIO platforms maintained by PlatformIO or the vendor and kept current.
MAINSTREAM_PLATFORMS = {
    "ststm32", "espressif32", "espressif8266", "atmelavr", "atmelmegaavr", "atmelsam",
    "nordicnrf52", "nordicnrf51", "raspberrypi", "teensy", "renesas-ra", "timsp430",
    "microchippic32", "infineonxmc", "ststm8",
}
# Community, vendor-niche or deprecated platforms: they build through PlatformIO
# but are not maintained to the same standard.
NICHE_PLATFORMS = {
    "libretiny": "community platform (third-party PlatformIO registry package)",
    "logicrom": "vendor platform for Logicrom modules",
    "aceinna_imu": "vendor platform for Aceinna IMUs",
    "heltec-cubecell": "vendor platform for Heltec CubeCell",
    "lgt8f": "community platform for LGT8F parts",
    "kendryte210": "PlatformIO platform no longer maintained",
    "k1921vk": "community platform for K1921VK parts",
    "titiva": "PlatformIO platform no longer maintained",
    "intel_arc32": "deprecated PlatformIO platform",
    "timsp432": "deprecated PlatformIO platform",
}

# Upload methods and how the IDE drives them (all through `pio run -t upload`).
UPLOAD_METHODS = {
    "stlink": "SWD probe (ST-Link; J-Link and CMSIS-DAP selectable)",
    "esptool": "USB serial bootloader (esptool)",
    "arduino": "USB serial bootloader (STK500 / avrdude)",
    "wiring": "USB serial bootloader (avrdude, wiring)",
    "avr109": "USB bootloader (Caterina / avr109)",
    "sam-ba": "USB bootloader (SAM-BA / bossac)",
    "usbtiny": "USBtiny ISP programmer",
    "dfu": "USB DFU bootloader",
    "serial": "PlatformIO's default upload method for this board",
}


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


@lru_cache(maxsize=1)
def compile_results() -> dict[str, Any]:
    """Compile results recorded by ``scripts/validate_boards.py --compile``."""
    return _load_json(VALIDATION_PATH, {"results": []})


@lru_cache(maxsize=1)
def hardware_results() -> dict[str, Any]:
    return _load_json(HARDWARE_VALIDATION_PATH, {"boards": {}})


@lru_cache(maxsize=1)
def pio_listed_ids() -> frozenset[str]:
    """Board ids that came from PlatformIO's own board list (``pio boards``)."""
    from boards.registry import CACHE_PATH

    data = _load_json(CACHE_PATH, {})
    boards = data.get("boards", data) if isinstance(data, dict) else data
    items = boards.values() if isinstance(boards, dict) else boards
    return frozenset(str(b.get("id")) for b in items if isinstance(b, dict) and b.get("pio_platform"))


@lru_cache(maxsize=1)
def _verified_boards() -> dict[str, dict]:
    """board id -> the passing compile that vouches for its toolchain.

    The validation run stores, per toolchain variant, every board id that uses it
    (``covered``), so the verdict does not depend on PlatformIO files being
    installed on the machine that reads it."""
    data = compile_results()
    passing: dict[str, dict] = {}
    for row in data.get("results", []):
        if row.get("ok") and row.get("variant"):
            passing.setdefault(row["variant"], row)
    out: dict[str, dict] = {}
    for variant, ids in (data.get("covered") or {}).items():
        if variant in passing:
            for board_id in ids:
                out.setdefault(board_id, passing[variant])
    return out


@lru_cache(maxsize=4096)
def _pio_board_build(platform: str, board_id: str) -> dict:
    """``build`` section of an installed PlatformIO board manifest ({} if absent)."""
    try:
        from services.hardware import platformio_core_dir

        path = platformio_core_dir() / "platforms" / platform / "boards" / f"{board_id}.json"
        return json.loads(path.read_text(encoding="utf-8")).get("build", {}) or {}
    except Exception:  # noqa: BLE001
        return {}


def _stm32_series(mcu: str) -> str | None:
    m = re.match(r"^STM32([A-Z]+)(\d)", (mcu or "").upper())
    if not m:
        return None
    letters, digit = m.groups()
    return (letters + digit if len(letters) == 1 else letters).lower()


def toolchain_variant(device) -> str | None:
    """The toolchain a build of this board really uses, at the granularity that
    one test compile can vouch for: STM32Cube is one HAL package per series, and
    AVR Arduino boards use different cores (Arduino, MiniCore, MegaCore, ATtiny...).
    None when it cannot be determined (then the board is never marked verified)."""
    platform = device.pio_platform or ""
    framework = project_framework(device) or ""
    if not platform or not framework:
        return None
    if platform == "ststm32" and framework == "stm32cube":
        series = _stm32_series(device.mcu)
        return f"{platform}/{framework}/{series}" if series else None
    if platform == "atmelavr":
        core = _pio_board_build(platform, device.platformio_board_id or device.id).get("core")
        return f"{platform}/{framework}/{core}" if core else None
    return f"{platform}/{framework}"


def project_framework(device) -> str | None:
    """The framework a new project for this board is generated with."""
    from boards.device import uses_arduino_framework, uses_espidf_framework

    if uses_arduino_framework(device):
        return "arduino"
    if uses_espidf_framework(device):
        return "espidf"
    if device.arch == "arm-stm32":
        return "stm32cube"
    return None


def generated_ini(device) -> tuple[str | None, str | None]:
    """(platformio.ini text, error) for a new project on this board."""
    from services.hardware import platformio_ini_for_board

    try:
        return platformio_ini_for_board(device.id), None
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return None, str(exc)


def _ini_value(ini: str, key: str) -> str | None:
    m = re.search(rf"(?mi)^\s*{key}\s*=\s*([^\s;#]+)", ini or "")
    return m.group(1) if m else None


def board_compatibility(device) -> dict[str, Any]:
    """Capabilities, status and the reasons behind it, for one board."""
    from boards.coverage import board_capabilities

    notes: list[str] = []
    caps = board_capabilities(device)
    platform = device.pio_platform
    framework = project_framework(device)
    frameworks = list(device.frameworks or [])
    ini, ini_error = generated_ini(device) if device.supported else (None, "catalogue entry only")

    build_ok = bool(
        device.supported and platform and ini and framework
        and _ini_value(ini, "platform") == platform
        and _ini_value(ini, "framework") == framework
        and (not frameworks or framework in frameworks)
    )
    if not device.supported:
        notes.append("catalogue entry only: no toolchain is configured for this board"
                     + (f" ({device.availability})" if getattr(device, "availability", None) else ""))
    if device.supported and not platform:
        notes.append("no PlatformIO platform recorded for this board")
    if ini_error and device.supported:
        notes.append(f"project generation fails: {ini_error}")
    if not build_ok and device.supported and platform and not ini_error:
        if framework and frameworks and framework not in frameworks:
            notes.append(f"generated framework '{framework}' is not one the board supports")
        else:
            notes.append("no framework HardcoreAI can generate projects for (board lists: "
                         + (", ".join(frameworks) or "none") + ")")

    listed = device.id in pio_listed_ids()
    if device.supported and platform and not listed:
        notes.append("board id is not in PlatformIO's board list on record")

    verified = _verified_boards().get(device.id)
    variant = (verified or {}).get("variant") or toolchain_variant(device)
    upload = device.upload_protocol if device.upload_protocol in UPLOAD_METHODS else None
    if device.supported and not upload:
        notes.append("no upload method known")

    hw_debug = bool(device.supports_live_debug and device.openocd_target and device.arch == "arm-stm32")
    sim = caps["simulator"] or ""
    sim_debug = sim in {"renode", "renode-generic", "avr-sim", "qemu-esp"}

    if not device.supported or not platform or not build_ok:
        status = "unsupported"
    elif platform in NICHE_PLATFORMS or not listed or not upload:
        status = "experimental"
        if platform in NICHE_PLATFORMS:
            notes.append(NICHE_PLATFORMS[platform])
    elif verified and caps["clock"] and caps["pins"]:
        status = "full"
    else:
        status = "partial"
        if not verified:
            notes.append("toolchain not compile-tested in this release (installed on first build)")
        if not caps["clock"] or not caps["pins"]:
            missing = [k for k in ("clock", "pins") if not caps[k]]
            notes.append("no " + " / ".join(missing) + " checks")

    hw = hardware_results().get("boards", {}).get(device.id)
    return {
        "id": device.id,
        "label": device.label,
        "vendor": device.vendor,
        "mcu": device.mcu,
        "arch": device.arch,
        "family": caps["family"],
        "platform": platform,
        "framework": framework,
        "frameworks": frameworks,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "build": {"configured": build_ok, "toolchain": variant, "compile_verified": bool(verified),
                  "verified_with": (verified or {}).get("board")},
        "upload": {"method": upload, "description": UPLOAD_METHODS.get(upload or "", "")},
        "serial_monitor": bool(device.supported),
        "debug": {"hardware": hw_debug, "simulator": sim_debug,
                  "probe": device.debug_tool if hw_debug else None},
        "simulation": sim or None,
        "checks": {"clock": caps["clock"], "pins": caps["pins"], "registers": caps["registers"] or None},
        "docs_pack": caps["pack"] or None,
        "hardware_validation": hw or "not verified",
        "notes": notes,
    }


def all_compatibility() -> list[dict[str, Any]]:
    from boards.registry import registry

    return [board_compatibility(b) for b in registry.list()]


def summary(rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = rows if rows is not None else all_compatibility()
    counts = {s: 0 for s in STATUSES}
    for r in rows:
        counts[r["status"]] += 1
    return {
        "boards": len(rows),
        "status": counts,
        "compile_verified": sum(1 for r in rows if r["build"]["compile_verified"]),
        "hardware_debug": sum(1 for r in rows if r["debug"]["hardware"]),
        "simulator": sum(1 for r in rows if r["simulation"]),
        "simulator_debug": sum(1 for r in rows if r["debug"]["simulator"]),
        "hardware_verified": sum(1 for r in rows if r["hardware_validation"] != "not verified"),
    }


_INDEX: dict[str, dict[str, Any]] | None = None
_INDEX_KEY: int = -1


def compatibility_index() -> dict[str, dict[str, Any]]:
    """board id -> compatibility record, computed once per registry size."""
    global _INDEX, _INDEX_KEY
    from boards.registry import registry

    size = len(registry.list())
    if _INDEX is None or _INDEX_KEY != size:
        _INDEX = {row["id"]: row for row in all_compatibility()}
        _INDEX_KEY = size
    return _INDEX


def for_board(device) -> dict[str, Any]:
    return compatibility_index().get(device.id) or board_compatibility(device)
