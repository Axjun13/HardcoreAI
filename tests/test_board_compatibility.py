"""Every registry board: parsing, project generation, build configuration and status.

These run over the whole registry (1,250+ boards), so a board added or changed
later is covered automatically.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from boards import compatibility as compat
from boards.registry import registry
from services import hardware
from services.projects import default_files

ALL = registry.list()
ROWS = {r["id"]: r for r in compat.all_compatibility()}


def _ini(text: str, key: str) -> str | None:
    m = re.search(rf"(?mi)^\s*{key}\s*=\s*([^\s;#]+)", text)
    return m.group(1) if m else None


def test_registry_is_large_and_unique():
    ids = [b.id for b in ALL]
    assert len(ids) >= 1200
    assert len(ids) == len(set(ids))


def test_every_board_can_be_looked_up_and_has_identity():
    for b in ALL:
        got = registry.get(b.id)
        assert got is not None, b.id
        assert got.label and got.mcu and got.arch, b.id


def test_every_board_has_a_status_with_reasons():
    assert set(ROWS) == {b.id for b in ALL}
    for row in ROWS.values():
        assert row["status"] in compat.STATUSES
        if row["status"] in {"unsupported", "experimental"}:
            assert row["notes"], f"{row['id']} is {row['status']} without a reason"
        assert row["hardware_validation"] == "not verified" or isinstance(row["hardware_validation"], dict)


def test_full_status_is_earned():
    full = [r for r in ROWS.values() if r["status"] == "full"]
    assert full, "no board is fully supported: validation.json missing?"
    for r in full:
        assert r["build"]["configured"] and r["build"]["compile_verified"], r["id"]
        assert r["upload"]["method"], r["id"]
        assert r["checks"]["clock"] and r["checks"]["pins"], r["id"]


@pytest.mark.parametrize("board", [b for b in ALL if ROWS[b.id]["status"] != "unsupported"], ids=lambda b: b.id)
def test_project_generation_matches_build_configuration(board):
    row = ROWS[board.id]
    ini = hardware.platformio_ini_for_board(board.id)
    assert _ini(ini, "platform") == board.pio_platform
    assert _ini(ini, "board") == (board.platformio_board_id or board.id)
    assert _ini(ini, "framework") == row["framework"]
    if board.frameworks:
        assert row["framework"] in board.frameworks
    files = {p: c for p, _l, c in default_files("Check", board.id)}
    main = files.get("src/main.cpp") or files.get("src/main.c")
    assert main, "no main source generated"
    marker = {"arduino": "Arduino.h", "espidf": "app_main", "stm32cube": "HAL_Init"}[row["framework"]]
    assert marker in main
    assert "â€" not in ini, "mis-encoded text in platformio.ini"


def test_unsupported_boards_refuse_cleanly():
    for row in ROWS.values():
        if row["status"] != "unsupported":
            continue
        board = registry.get(row["id"])
        if not board.supported:
            with pytest.raises(ValueError):
                hardware.platformio_ini_for_board(board.id)


# --- regressions -------------------------------------------------------------

@pytest.mark.parametrize("board_id,platform", [
    ("uno", "atmelavr"), ("bluepill_f103c8", "ststm32"), ("nucleo_f401re", "ststm32"),
    ("nodemcuv2", "espressif8266"), ("mkrzero", "atmelsam"),
])
def test_curated_boards_have_their_platform(board_id, platform):
    """Curated seed entries used to lose pio_platform and show as unsupported."""
    assert registry.get(board_id).pio_platform == platform
    assert ROWS[board_id]["status"] in {"full", "partial", "experimental"}


@pytest.mark.parametrize("board_id", ["portenta_h7_m7", "opta", "nicla_vision"])
def test_arduino_only_stm32_boards_get_arduino_projects(board_id):
    """These have no stm32cube in PlatformIO; a HAL project could never build."""
    ini = hardware.platformio_ini_for_board(board_id)
    assert _ini(ini, "framework") == "arduino"
    files = {p for p, _l, _c in default_files("X", board_id)}
    assert "src/main.cpp" in files


def test_renesas_boards_use_their_own_platform():
    ini = hardware.platformio_ini_for_board("uno_r4_minima")
    assert _ini(ini, "platform") == "renesas-ra"
    assert _ini(ini, "framework") == "arduino"


def test_detect_device_without_openocd_target_uses_serial(monkeypatch):
    """Boards with no SWD target used to pass None to OpenOCD (TypeError)."""
    monkeypatch.setattr(hardware, "_list_serial_ports", lambda: [])
    monkeypatch.setattr(hardware, "openocd_bin", lambda: (_ for _ in ()).throw(AssertionError("OpenOCD must not run")))
    for board_id in ("uno_r4_minima", "esp32dev", "pico"):
        status = hardware.detect_device(board_id)
        assert status.connected is False and "serial" in status.detail.lower() or "port" in status.detail.lower()


def test_verification_is_per_toolchain_variant():
    """One STM32F1 compile must not vouch for an STM32F4 board."""
    f1 = ROWS["bluepill_f103c8"]
    f4 = ROWS.get("nucleo_f401re")
    assert f1["build"]["compile_verified"]
    assert f4 and not f4["build"]["compile_verified"]


def test_stm32_series_parsing():
    assert compat._stm32_series("STM32F103C8T6") == "f1"
    assert compat._stm32_series("STM32WB55RG") == "wb"
    assert compat._stm32_series("STM32H743ZI") == "h7"
    assert compat._stm32_series("ATmega328P") is None
