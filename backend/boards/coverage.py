"""What each registry board gets from the engineering checks and simulators.

``python -m boards.coverage`` prints a per-family table and totals. A
capability counts only when its data or model exists for the board's part:

* clock: a clock limit (``max_cpu_hz``) or HAL clock-tree parser,
* pins: family pin rules (ESP32/ESP8266 flash and strapping pins, AVR and ATtiny pin ranges/PWM,
  STM32 HAL, RP2040 ADC pins, SAMD/nRF52 port pins; see services/pin_rules.py),
* registers: where register names come from (SVD files or avr-libc headers),
* simulator: Renode / QEMU model for the exact part, or the generated
  Cortex-M model (needs the part's SVD file, like the register checks),
* pack: a knowledge-pack recipe in ``rag/pack_sources.json``.
"""

from __future__ import annotations

import collections
import json
import sys
from typing import Any


def board_capabilities(board: Any) -> dict[str, Any]:
    from boards.families import profile_for
    from services import pin_rules, simulation

    profile = profile_for(board)
    mcu = str(getattr(board, "mcu", "") or (board.get("mcu") if isinstance(board, dict) else "") or "")
    return {
        "family": profile.key,
        "clock": bool(profile.max_cpu_hz or profile.hal_clock),
        "pins": profile.pin_style in {"stm32-hal", "esp32", "arduino-avr"} or profile.key in pin_rules.FAMILIES,
        "registers": profile.registers,
        "simulator": simulation.backend_for(mcu) or _static_simulator(profile, mcu),
        "pack": profile.pack,
    }


def _static_simulator(profile: Any, mcu: str) -> str:
    """The simulator a part gets once its data files are installed (SVD files
    or avr-libc headers come with the PlatformIO platform/toolchain)."""
    import re

    if profile.core.startswith("cortex-m") and profile.registers == "svd":
        return "renode-generic"
    part = re.sub(r"[^A-Z0-9]", "", mcu.upper())
    new_avr = profile.key == "megaAVR-0" or re.match(r"^ATTINY\d{1,2}[012][2467]$", part)
    if profile.registers == "avr-header" and not new_avr:
        return "avr-sim"
    return ""


def report() -> dict[str, Any]:
    from boards.registry import registry
    from rag.packs import pack_sources

    recipes = {r["id"] for r in pack_sources()}
    boards = registry.all() if hasattr(registry, "all") else list(registry.list())
    families: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    totals: collections.Counter = collections.Counter()
    for board in boards:
        caps = board_capabilities(board)
        row = families[caps["family"]]
        row["boards"] += 1
        for key, present in (("clock", caps["clock"]), ("pins", caps["pins"]), ("registers", bool(caps["registers"])),
                             ("simulator", bool(caps["simulator"])), ("pack", caps["pack"] in recipes)):
            if present:
                row[key] += 1
                totals[key] += 1
        totals["boards"] += 1
    return {"totals": dict(totals), "families": {k: dict(v) for k, v in
                                                 sorted(families.items(), key=lambda kv: -kv[1]["boards"])}}


def _main() -> int:
    data = report()
    if "--json" in sys.argv:
        print(json.dumps(data, indent=1))
        return 0
    cols = ("boards", "clock", "pins", "registers", "simulator", "pack")
    print(f"{'family':12}" + "".join(f"{c:>10}" for c in cols))
    for family, row in data["families"].items():
        print(f"{family:12}" + "".join(f"{row.get(c, 0):>10}" for c in cols))
    print(f"{'TOTAL':12}" + "".join(f"{data['totals'].get(c, 0):>10}" for c in cols))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
