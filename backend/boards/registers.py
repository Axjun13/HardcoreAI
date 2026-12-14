"""Register data for any part: CMSIS-SVD files (ARM, ESP32, RISC-V) or
avr-libc headers (AVR). One entry point for lookups and code checks."""

from __future__ import annotations

from typing import Any

from boards import avr_regs, svd


def source(mcu: str) -> str:
    """Where register data for *mcu* comes from: a file name, or ''."""
    if avr_regs.is_avr(mcu):
        header = avr_regs.find_header(mcu)
        return f"avr-libc {header.name}" if header else ""
    found = svd.find_svd(mcu)
    return found.name if found else ""


def lookup(mcu: str, query: str) -> str:
    if avr_regs.is_avr(mcu):
        return avr_regs.lookup(mcu, query)
    return svd.lookup(mcu, query)


def check_code(mcu: str, code: str) -> dict[str, Any]:
    """{status, issues, detail}: register/bit names the part does not have."""
    if avr_regs.is_avr(mcu):
        result = avr_regs.check_code(mcu, code)
        result.setdefault("detail", f"Checked against avr-libc {result.get('source', '')}.")
        return result
    return svd.check_code(mcu, code)
