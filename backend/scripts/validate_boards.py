"""Validate the board registry and, optionally, compile representative boards.

    python scripts/validate_boards.py                 # static checks, every board
    python scripts/validate_boards.py --compile       # + real PlatformIO builds
    python scripts/validate_boards.py --matrix FILE   # + write the Markdown matrix

Compile mode builds a new HardcoreAI project for one representative board per
(PlatformIO platform, framework) whose toolchain is already installed, so it
never downloads anything. Results go to ``data/board_validation.json`` and are what
``boards.compatibility`` reads to mark a toolchain as compile-verified.
"""
from __future__ import annotations

import argparse
import json
import os
import platform as _platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("HARDCOREAI_LOCAL_DB", "1")  # never touch a server database
import core.config  # noqa: E402,F401  (loads backend/.env: PlatformIO paths)

# One representative per toolchain, preferred first; the first that exists wins.
REPRESENTATIVES = {
    ("atmelavr", "arduino"): ["uno", "megaatmega2560", "leonardo", "nanoatmega328"],
    ("ststm32", "stm32cube"): ["bluepill_f103c8", "genericSTM32F103C8"],
    ("ststm32", "arduino"): ["bluepill_f103c8"],
    ("espressif32", "arduino"): ["esp32dev"],
    ("espressif32", "espidf"): ["esp32dev"],
    ("espressif8266", "arduino"): ["nodemcuv2"],
    ("atmelsam", "arduino"): ["zeroUSB", "mkrzero"],
    ("atmelmegaavr", "arduino"): ["uno_wifi_rev2", "nano_every"],
    ("raspberrypi", "arduino"): ["pico"],
    ("nordicnrf52", "arduino"): ["adafruit_feather_nrf52840"],
    ("renesas-ra", "arduino"): ["uno_r4_minima"],
    ("teensy", "arduino"): ["teensy41"],
}
EXTRA_BOARDS = ["megaatmega2560", "leonardo", "nanoatmega328"]  # same core (framework-arduino-avr): other MCUs


def static_checks() -> dict:
    """Checks every board must pass (or be marked unsupported for a stated reason)."""
    from boards.compatibility import all_compatibility, summary
    from boards.registry import registry
    from services.projects import default_files

    rows = all_compatibility()
    problems: list[str] = []
    ids = [b.id for b in registry.list()]
    if len(ids) != len(set(ids)):
        problems.append("duplicate board ids")
    for row in rows:
        board = registry.get(row["id"])
        if board is None:
            problems.append(f"{row['id']}: listed but registry.get() returns nothing")
            continue
        for field in ("id", "label", "mcu", "arch"):
            if not getattr(board, field, None):
                problems.append(f"{row['id']}: missing {field}")
        if row["status"] == "unsupported":
            if board.supported and not row["notes"]:
                problems.append(f"{row['id']}: unsupported without a reason")
            continue
        files = {p: c for p, _l, c in default_files("Validation", board.id)}
        main = files.get("src/main.cpp") or files.get("src/main.c")
        if not main:
            problems.append(f"{row['id']}: project has no main source")
        if row["framework"] == "arduino" and "Arduino.h" not in (main or ""):
            problems.append(f"{row['id']}: arduino project without Arduino.h")
        if row["framework"] == "stm32cube" and "HAL_Init" not in (main or ""):
            problems.append(f"{row['id']}: stm32cube project without HAL_Init")
    return {"summary": summary(rows), "problems": problems}


def _installed(core: Path, platform: str, framework: str) -> bool:
    if not (core / "platforms" / platform).is_dir():
        return False
    packages = core / "packages"
    if framework == "stm32cube":
        return any(packages.glob("framework-stm32cube*"))
    prefix = {"arduino": f"framework-arduino", "espidf": "framework-espidf"}.get(framework, f"framework-{framework}")
    return any(packages.glob(prefix + "*"))


def compile_board(pio: str, board_id: str, work: Path) -> dict:
    from boards.compatibility import toolchain_variant
    from boards.registry import registry
    from services.hardware import platformio_ini_for_board
    from services.projects import default_files

    proj = work / board_id
    shutil.rmtree(proj, ignore_errors=True)
    for path, _lang, content in default_files("Validation", board_id):
        target = proj / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (proj / "platformio.ini").write_text(platformio_ini_for_board(board_id), encoding="utf-8")
    t = time.time()
    try:
        res = subprocess.run([pio, "run", "-d", str(proj)], capture_output=True, text=True, timeout=900)
        out = (res.stdout or "") + (res.stderr or "")
        ok = res.returncode == 0
    except subprocess.TimeoutExpired:
        ok, out = False, "timed out after 900 s"
    elapsed = round(time.time() - t, 1)
    firmware = next((str(p.name) for p in (proj / ".pio" / "build").rglob("firmware.*")
                     if p.suffix in {".elf", ".hex", ".bin"}), None) if ok else None
    return {"board": board_id, "variant": toolchain_variant(registry.get(board_id)), "ok": ok,
            "seconds": elapsed, "firmware": firmware,
            "log_tail": "" if ok else out[-1500:]}


def compile_checks() -> dict:
    from boards.compatibility import project_framework
    from boards.registry import registry
    from services.hardware import ensure_platformio, platformio_core_dir

    pio = ensure_platformio()
    core = platformio_core_dir()
    version = subprocess.run([pio, "--version"], capture_output=True, text=True).stdout.strip()
    results, skipped = [], []
    work = Path(tempfile.mkdtemp(prefix="hc-validate-"))
    try:
        for (plat, fw), candidates in REPRESENTATIVES.items():
            if not _installed(core, plat, fw):
                skipped.append({"platform": plat, "framework": fw, "reason": "toolchain not installed"})
                continue
            board = next((b for b in candidates if (d := registry.get(b)) and d.pio_platform == plat
                          and project_framework(d) == fw), None)
            if board is None:
                skipped.append({"platform": plat, "framework": fw, "reason": "no representative board"})
                continue
            row = compile_board(pio, board, work)
            row.update(platform=plat, framework=fw)
            results.append(row)
            print(f"  {plat}/{fw} {board}: {'ok' if row['ok'] else 'FAILED'} ({row['seconds']} s)", flush=True)
            if plat == "atmelavr" and row["ok"]:
                for extra in EXTRA_BOARDS:
                    if registry.get(extra):
                        r2 = compile_board(pio, extra, work)
                        r2.update(platform=plat, framework=fw)
                        results.append(r2)
                        print(f"  {plat}/{fw} {extra}: {'ok' if r2['ok'] else 'FAILED'} ({r2['seconds']} s)", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    from boards.compatibility import toolchain_variant
    ok_variants = {r["variant"] for r in results if r["ok"] and r.get("variant")}
    covered: dict[str, list[str]] = {v: [] for v in sorted(ok_variants)}
    for board in registry.list():
        v = toolchain_variant(board)
        if v in covered:
            covered[v].append(board.id)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "platformio": version,
        "host": f"{_platform.system()} {_platform.release()}",
        "results": results,
        "skipped": skipped,
        "covered": covered,
    }


def write_matrix(path: Path) -> None:
    from boards.compatibility import STATUS_LABELS, all_compatibility, summary

    rows = all_compatibility()
    s = summary(rows)
    lines = [
        "# Board Compatibility Matrix",
        "",
        f"Generated by `backend/scripts/validate_boards.py --matrix` on {datetime.now().date()}.",
        "Do not edit by hand: change the registry or the rules in `backend/boards/compatibility.py` and regenerate.",
        "",
        "## How a status is earned",
        "",
        "- **Fully supported**: new projects generate a valid build configuration, this release compiled a project "
        "for the board's toolchain (`backend/data/board_validation.json`), the upload method is known, and the clock and pin checks cover it.",
        "- **Partially supported**: valid build configuration and upload method, but the toolchain was not "
        "compile-tested in this release (PlatformIO installs it on the first build) or the clock/pin checks do not cover it.",
        "- **Experimental**: builds through a community, vendor-niche or deprecated PlatformIO platform, "
        "or the board id is not in PlatformIO's list, or its upload method is unknown.",
        "- **Unsupported**: catalogue entry only (no toolchain), or project generation is not valid for it.",
        "- **Hardware**: no board has been tested on physical hardware for this release; every row says *not verified*.",
        "",
        "## Totals",
        "",
        f"- Boards: **{s['boards']}**",
    ]
    for key, label in STATUS_LABELS.items():
        lines.append(f"- {label}: **{s['status'][key]}**")
    lines += [
        f"- Toolchain compile-verified: {s['compile_verified']}",
        f"- Hardware debugging (SWD probe): {s['hardware_debug']}",
        f"- Simulator: {s['simulator']} (with simulator debugger: {s['simulator_debug']})",
        f"- Verified on physical hardware: {s['hardware_verified']}",
        "",
        "## By platform",
        "",
        "| Platform | Boards | Full | Partial | Experimental | Unsupported |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    by: dict[str, dict] = {}
    for r in rows:
        d = by.setdefault(r["platform"] or "(none)", {"n": 0, **{k: 0 for k in STATUS_LABELS}})
        d["n"] += 1
        d[r["status"]] += 1
    for plat, d in sorted(by.items(), key=lambda kv: -kv[1]["n"]):
        lines.append(f"| {plat} | {d['n']} | {d['full']} | {d['partial']} | {d['experimental']} | {d['unsupported']} |")
    lines += [
        "",
        "## Every board",
        "",
        "Build: framework of new projects (✓ = compiled in this release). Upload: method. "
        "Debug: HW = SWD probe, Sim = simulator debugger. Checks: C = clock, P = pins, R = registers.",
        "",
        "| Board id | Name | MCU | Platform | Status | Build | Upload | Debug | Simulator | Checks | Docs pack | Notes |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def cell(v) -> str:
        return str(v or "").replace("|", "/").replace("\n", " ")

    for r in rows:
        build = (r["framework"] or "—") + (" ✓" if r["build"]["compile_verified"] else "")
        debug = "/".join(x for x, on in (("HW", r["debug"]["hardware"]), ("Sim", r["debug"]["simulator"])) if on) or "—"
        checks = "".join(x for x, on in (("C", r["checks"]["clock"]), ("P", r["checks"]["pins"]), ("R", r["checks"]["registers"])) if on) or "—"
        lines.append("| " + " | ".join(cell(x) for x in (
            r["id"], r["label"], r["mcu"], r["platform"] or "—", r["status_label"], build,
            r["upload"]["method"] or "—", debug, r["simulation"] or "—", checks, r["docs_pack"] or "—",
            "; ".join(r["notes"]),
        )) + " |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--compile", action="store_true")
    ap.add_argument("--matrix", type=Path)
    args = ap.parse_args()

    if args.compile:
        print("Compiling representative boards ...", flush=True)
        data = compile_checks()
        from boards.compatibility import VALIDATION_PATH, compile_results
        VALIDATION_PATH.write_text(json.dumps(data, indent=1), encoding="utf-8")
        compile_results.cache_clear()
        from boards.compatibility import _verified_boards
        _verified_boards.cache_clear()
        failed = [r for r in data["results"] if not r["ok"]]
        print(f"  {len(data['results']) - len(failed)} ok, {len(failed)} failed, {len(data['skipped'])} toolchains skipped")

    report = static_checks()
    print(json.dumps(report["summary"], indent=1))
    for p in report["problems"][:50]:
        print("PROBLEM", p)
    if args.matrix:
        write_matrix(args.matrix)
        print(f"wrote {args.matrix}")
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
