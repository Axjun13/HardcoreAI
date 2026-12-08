"""Curated board profiles and board requirements.

Board choice works in two steps:

1. Requirements: what the design needs (Wi-Fi, CAN, ADC channels, 5 V logic,
   low power, ...). Text rules always run; at idea confirmation the model also
   fills the same fields once (``extract_requirements_with_model``). The two
   are merged, so a model outage never loses the rule-based answer.
2. Selection (services/board_selection.py): boards that miss a hard
   requirement are dropped, then the rest are ranked. The default pool is the
   ~30 boards below, whose capabilities were checked by hand; the full
   1,250-board registry is only used when nothing curated fits or the user
   names a board.
"""

from __future__ import annotations

import json
import re
from typing import Any

# cost: 1 budget, 2 standard, 3 performance. Counts are usable pins on the
# board's headers, not the MCU's package.
CURATED_BOARDS: dict[str, dict[str, Any]] = {
    "esp32dev":            {"wifi": 1, "bluetooth": 1, "can": 1, "adc": 15, "gpio": 25, "uart": 2, "flash_kb": 4096, "ram_kb": 520, "logic_v": 3.3, "cost": 1},
    "esp32-s3-devkitc-1":  {"wifi": 1, "bluetooth": 1, "can": 1, "usb": 1, "adc": 20, "gpio": 36, "uart": 3, "flash_kb": 8192, "ram_kb": 512, "logic_v": 3.3, "cost": 1, "performance": 1},
    "esp32-c3-devkitm-1":  {"wifi": 1, "bluetooth": 1, "can": 1, "usb": 1, "adc": 6, "gpio": 15, "uart": 1, "flash_kb": 4096, "ram_kb": 400, "logic_v": 3.3, "cost": 1, "low_power": 1},
    "esp32-c6-devkitc-1":  {"wifi": 1, "bluetooth": 1, "can": 1, "usb": 1, "adc": 7, "gpio": 23, "uart": 2, "flash_kb": 8192, "ram_kb": 512, "logic_v": 3.3, "cost": 1, "low_power": 1},
    "esp32cam":            {"wifi": 1, "bluetooth": 1, "camera": 1, "adc": 2, "gpio": 9, "uart": 1, "flash_kb": 4096, "ram_kb": 520, "logic_v": 3.3, "cost": 1},
    "seeed_xiao_esp32c3":  {"wifi": 1, "bluetooth": 1, "usb": 1, "adc": 4, "gpio": 11, "uart": 1, "flash_kb": 4096, "ram_kb": 400, "logic_v": 3.3, "cost": 1, "low_power": 1, "small": 1},
    "lolin_s2_mini":       {"wifi": 1, "usb": 1, "adc": 20, "gpio": 27, "uart": 2, "flash_kb": 4096, "ram_kb": 320, "logic_v": 3.3, "cost": 1, "small": 1},
    "d1_mini":             {"wifi": 1, "adc": 1, "gpio": 11, "uart": 1, "flash_kb": 4096, "ram_kb": 80, "logic_v": 3.3, "cost": 1, "small": 1},
    "uno":                 {"adc": 6, "gpio": 20, "uart": 1, "flash_kb": 32, "ram_kb": 2, "logic_v": 5.0, "cost": 1, "beginner": 2},
    "nanoatmega328":       {"adc": 8, "gpio": 20, "uart": 1, "flash_kb": 32, "ram_kb": 2, "logic_v": 5.0, "cost": 1, "small": 1, "beginner": 1},
    "megaatmega2560":      {"adc": 16, "gpio": 54, "uart": 4, "flash_kb": 256, "ram_kb": 8, "logic_v": 5.0, "cost": 1},
    "leonardo":            {"usb": 1, "adc": 12, "gpio": 20, "uart": 1, "flash_kb": 32, "ram_kb": 2.5, "logic_v": 5.0, "cost": 1},
    "nano33ble":           {"bluetooth": 1, "usb": 1, "adc": 8, "gpio": 14, "uart": 1, "flash_kb": 1024, "ram_kb": 256, "logic_v": 3.3, "cost": 2, "low_power": 1, "small": 1},
    "nano_33_iot":         {"wifi": 1, "bluetooth": 1, "usb": 1, "adc": 8, "gpio": 14, "uart": 1, "flash_kb": 256, "ram_kb": 32, "logic_v": 3.3, "cost": 2, "small": 1},
    "mkrwifi1010":         {"wifi": 1, "bluetooth": 1, "usb": 1, "adc": 7, "gpio": 22, "uart": 1, "flash_kb": 256, "ram_kb": 32, "logic_v": 3.3, "cost": 2, "low_power": 1},
    "seeed_xiao":          {"usb": 1, "adc": 11, "gpio": 11, "uart": 1, "flash_kb": 256, "ram_kb": 32, "logic_v": 3.3, "cost": 1, "small": 1},
    "pico":                {"usb": 1, "adc": 3, "gpio": 26, "uart": 2, "flash_kb": 2048, "ram_kb": 264, "logic_v": 3.3, "cost": 1},
    "nrf52840_dk":         {"bluetooth": 1, "usb": 1, "adc": 8, "gpio": 48, "uart": 2, "flash_kb": 1024, "ram_kb": 256, "logic_v": 3.3, "cost": 2, "low_power": 1},
    "bluepill_f103c8":     {"can": 1, "usb": 1, "adc": 10, "gpio": 32, "uart": 3, "flash_kb": 64, "ram_kb": 20, "logic_v": 3.3, "cost": 1},
    "blackpill_f411ce":    {"usb": 1, "adc": 10, "gpio": 32, "uart": 3, "flash_kb": 512, "ram_kb": 128, "logic_v": 3.3, "cost": 1, "performance": 1},
    "blackpill_f401cc":    {"usb": 1, "adc": 10, "gpio": 32, "uart": 3, "flash_kb": 256, "ram_kb": 64, "logic_v": 3.3, "cost": 1},
    "nucleo_f401re":       {"usb": 1, "adc": 16, "gpio": 50, "uart": 3, "flash_kb": 512, "ram_kb": 96, "logic_v": 3.3, "cost": 2},
    "nucleo_f446re":       {"can": 1, "usb": 1, "adc": 16, "gpio": 50, "uart": 4, "flash_kb": 512, "ram_kb": 128, "logic_v": 3.3, "cost": 2, "performance": 1},
    "nucleo_f103rb":       {"can": 1, "usb": 1, "adc": 16, "gpio": 51, "uart": 3, "flash_kb": 128, "ram_kb": 20, "logic_v": 3.3, "cost": 2},
    "nucleo_l476rg":       {"can": 1, "usb": 1, "adc": 16, "gpio": 51, "uart": 5, "flash_kb": 1024, "ram_kb": 128, "logic_v": 3.3, "cost": 2, "low_power": 1},
    "nucleo_g431rb":       {"can": 1, "usb": 1, "adc": 16, "gpio": 50, "uart": 3, "flash_kb": 128, "ram_kb": 32, "logic_v": 3.3, "cost": 2, "performance": 1},
    "disco_f407vg":        {"can": 1, "usb": 1, "adc": 16, "gpio": 80, "uart": 4, "flash_kb": 1024, "ram_kb": 192, "logic_v": 3.3, "cost": 2, "performance": 1},
    "black_f407vg":        {"can": 1, "usb": 1, "adc": 16, "gpio": 70, "uart": 4, "flash_kb": 1024, "ram_kb": 192, "logic_v": 3.3, "cost": 1, "performance": 1},
    "nucleo_f767zi":       {"ethernet": 1, "can": 1, "usb": 1, "adc": 24, "gpio": 114, "uart": 6, "flash_kb": 2048, "ram_kb": 512, "logic_v": 3.3, "cost": 3, "performance": 1},
    "nucleo_h743zi":       {"ethernet": 1, "can": 1, "usb": 1, "adc": 24, "gpio": 114, "uart": 6, "flash_kb": 2048, "ram_kb": 1024, "logic_v": 3.3, "cost": 3, "performance": 1},
    "teensy41":            {"ethernet": 1, "can": 1, "usb": 1, "adc": 18, "gpio": 55, "uart": 8, "flash_kb": 8192, "ram_kb": 1024, "logic_v": 3.3, "cost": 3, "performance": 1},
}

FEATURES = ("wifi", "bluetooth", "can", "ethernet", "usb", "camera")
COUNTS = {"min_adc": "adc", "min_gpio": "gpio", "min_uart": "uart", "min_flash_kb": "flash_kb", "min_ram_kb": "ram_kb"}
PREFERENCES = ("low_power", "small", "performance", "beginner")

_TEXT_RULES: dict[str, tuple[str, ...]] = {
    "beginner": ("beginner", "first project", "cheapest", "cheap board", "low cost", "low-cost", "budget", "learning electronics"),
    "camera": ("camera", "image sensor", "ov2640", "take photos", "video stream"),
    "low_power": ("battery", "coin cell", "low power", "low-power", "deep sleep", "solar", "years on", "months on"),
    "small": ("wearable", "tiny", "small form", "compact", "fits in", "pocket"),
    "performance": ("fft", "dsp", "audio processing", "machine learning", "tinyml", "neural", "lvgl", "image processing", "motor control loop", "freertos"),
}


def requirements_from_text(text: str) -> dict[str, Any]:
    """Rule-based extras on top of infer_board_requirements (always available)."""
    lowered = f" {(text or '').casefold()} "
    found: dict[str, Any] = {key: True for key, needles in _TEXT_RULES.items() if any(n in lowered for n in needles)}
    if re.search(r"\b5\s?v[ -](?:logic|signals?|i/o|io|project|board|system|microcontroller|mcu|arduino)\b|\b5v-tolerant\b|\b5 volt logic\b", lowered):
        found["logic_voltage"] = 5.0
    uarts = len(re.findall(r"\b(?:rs-?485|rs-?232|modbus|gps|uart|serial (?:link|port|device))\b", lowered))
    if uarts:
        found["min_uart"] = min(uarts, 4)
    adc = re.search(r"(\d+)\s+(?:analog|adc)\s+(?:inputs?|channels?|sensors?)", lowered)
    if adc:
        found["min_adc"] = int(adc.group(1))
    gpio = re.search(r"(\d+)\s*(?:gpios?|i/os?|io pins|digital (?:pins|i/?os?|inputs|outputs)|pins)\b", lowered)
    if gpio and 0 < int(gpio.group(1)) < 200:
        found["min_gpio"] = int(gpio.group(1))
    return found


def merge_requirements(*parts: dict[str, Any] | None) -> dict[str, Any]:
    """Union of features/preferences, maximum of counts."""
    merged: dict[str, Any] = {}
    for part in parts:
        for key, value in (part or {}).items():
            if value in (None, False, 0, "", []):
                continue
            if key in COUNTS or key == "logic_voltage":
                merged[key] = max(float(merged.get(key) or 0), float(value))
            elif key == "connectivity":
                merged[key] = sorted(set(merged.get(key) or []) | set(value))
            else:
                merged[key] = value
    return merged


def hard_requirements(requirements: dict[str, Any]) -> dict[str, Any]:
    """Normalise to {features: set, counts: {field: min}, logic_voltage}."""
    features = {f for f in requirements.get("connectivity") or [] if f in FEATURES}
    features |= {f for f in FEATURES if requirements.get(f)}
    counts = {field: float(requirements[key]) for key, field in COUNTS.items() if requirements.get(key)}
    if requirements.get("minimum_gpio"):
        counts["gpio"] = max(counts.get("gpio", 0), float(requirements["minimum_gpio"]))
    if requirements.get("needs_analog"):
        counts["adc"] = max(counts.get("adc", 0), 1)
    return {"features": features, "counts": counts, "logic_voltage": requirements.get("logic_voltage")}


def profile_misses(board_id: str, requirements: dict[str, Any]) -> list[str]:
    """Why a curated board fails the hard requirements ([] means it fits)."""
    profile = CURATED_BOARDS.get(board_id)
    if profile is None:
        return ["not a curated board"]
    hard = hard_requirements(requirements)
    misses = [f"no {feature}" for feature in sorted(hard["features"]) if not profile.get(feature)]
    misses += [
        f"only {profile.get(field, 0):g} {field.replace('_kb', ' KB')} (needs {need:g})"
        for field, need in hard["counts"].items() if float(profile.get(field, 0)) < need
    ]
    wanted_v = hard["logic_voltage"]
    if wanted_v and abs(float(profile["logic_v"]) - float(wanted_v)) > 0.5:
        misses.append(f"{profile['logic_v']:g} V logic (needs {float(wanted_v):g} V)")
    return misses


def fit_score(board_id: str, requirements: dict[str, Any]) -> tuple[int, list[str]]:
    """Preference score among boards that already meet the hard requirements."""
    profile = CURATED_BOARDS[board_id]
    score, reasons = 0, []
    wants_perf = bool(requirements.get("performance"))
    if requirements.get("low_power") and profile.get("low_power"):
        score += 250
        reasons.append("Designed for low-power / battery use.")
    if requirements.get("beginner") and profile.get("beginner"):
        score += 125 * int(profile["beginner"])
        reasons.append("Beginner-friendly, with the most tutorials and examples.")
    if requirements.get("small") and profile.get("small"):
        score += 200
        reasons.append("Small form factor.")
    if wants_perf:
        if profile.get("performance"):
            score += 220
            reasons.append("Has the processing headroom the design asks for.")
    else:
        # Without a reason to pay for more, the cheaper, simpler board wins.
        score += {1: 90, 2: 45, 3: 0}[profile["cost"]]
        if profile["cost"] == 1:
            reasons.append("Low cost and widely available.")
    return score, reasons


def tradeoff_line(board_id: str) -> str:
    profile = CURATED_BOARDS.get(board_id) or {}
    have = [name for name in ("wifi", "bluetooth", "can", "ethernet", "usb", "camera") if profile.get(name)]
    extras = [label for key, label in (("low_power", "low power"), ("small", "small"), ("performance", "fast")) if profile.get(key)]
    cost = {1: "budget", 2: "mid-price", 3: "premium"}.get(profile.get("cost"), "")
    return ", ".join(filter(None, [
        "/".join(have) or "no radio",
        f"{profile.get('gpio', '?')} GPIO",
        f"{profile.get('adc', '?')} ADC",
        f"{profile.get('logic_v', '?')} V logic",
        *extras,
        cost,
    ]))


# ── Model-assisted extraction (once, at idea confirmation) ─────────────────

_EXTRACT_PROMPT = """Read this embedded-product conversation and fill in what the CONTROLLER BOARD must provide.
Answer with JSON only, using exactly these keys (use false / 0 / null when not stated or not needed):
{"wifi": bool, "bluetooth": bool, "can": bool, "ethernet": bool, "usb": bool, "camera": bool,
 "low_power": bool, "small": bool, "performance": bool, "beginner": bool,
 "min_adc": int, "min_gpio": int, "min_uart": int, "min_flash_kb": int, "min_ram_kb": int,
 "logic_voltage": 3.3 | 5 | null}
Only mark something true if the conversation needs it; do not guess nice-to-haves.
"usb" means the board itself must act as a USB device (HID, MIDI, CDC), not just be programmed over USB."""


def _clean_model_requirements(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    clean: dict[str, Any] = {}
    for key in (*FEATURES, *PREFERENCES):
        if data.get(key) is True:
            clean[key] = True
    for key in COUNTS:
        try:
            value = int(data.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if 0 < value < 100_000:
            clean[key] = value
    try:
        voltage = float(data.get("logic_voltage") or 0)
    except (TypeError, ValueError):
        voltage = 0
    if voltage in (3.3, 5.0):
        clean["logic_voltage"] = voltage
    return clean


async def extract_requirements_with_model(conversation: str, provider: str | None) -> dict[str, Any]:
    """One model call; returns {} on any failure (rules still apply)."""
    from llm import core as llm

    try:
        raw = await llm.complete(
            provider or "deepseek",
            [
                {"role": "system", "content": _EXTRACT_PROMPT},
                {"role": "user", "content": conversation[-12000:]},
            ],
            mode="research",
        )
        text = str(raw)
        match = re.search(r"\{.*\}", text, re.DOTALL)
        return _clean_model_requirements(json.loads(match.group(0))) if match else {}
    except Exception:  # noqa: BLE001 — extraction is an optional improvement
        return {}
