"""A Renode platform for any Cortex-M part, built from its firmware and SVD.

Renode ships models for some parts (``simulation.PLATFORMS``). For the rest
(STM32 F3/L4/G4/WB/WL/U5, nRF51, Kinetis, ...) this module writes a platform
file at run time:

* memory: flash and RAM regions from the ELF's load segments and the initial
  stack pointer in its vector table, so the firmware's own linker layout is
  mapped exactly;
* CPU + NVIC (SysTick, so ``HAL_Delay`` and ``millis`` advance);
* clock-controller stubs from the SVD (RCC, PWR, FLASH, SYSCTRL, CLOCK, ...):
  registers keep what is written, every bit field named ``*RDY``/``*READY``/
  ``*LOCK``/``*STARTED`` reads as set, and STM32 ``SWS`` mirrors ``SW``, so
  clock setup code that waits for oscillators and PLLs gets through;
* UARTs Renode has a model for: STM32 USART/UART/LPUART (old SR/DR or new
  ISR/TDR register layout, told apart by the SVD) and nRF UART0.

Everything else is unmodelled (reads return 0), and the result says so.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

PT_LOAD = 1
_CPU_TYPES = {
    "cortex-m0": "cortex-m0", "cortex-m0plus": "cortex-m0+", "cortex-m3": "cortex-m3",
    "cortex-m4": "cortex-m4f", "cortex-m7": "cortex-m7", "cortex-m33": "cortex-m33",
    "cortex-m55": "cortex-m55", "cortex-m23": "cortex-m23",
}
_CLOCK_PERIPHERAL = re.compile(
    r"^(RCC|PWR|FLASH|SYSCTRL|OSCCTRL|OSC32KCTRL|GCLK|PM|PMC|MCLK|CLOCK|POWER|MCG|SCG|OSC|SIM|CCM|CCM_ANALOG|"
    r"SYSCON|SYSCTL|CKGEN|SCU_CLK|SCU_PLL|SCU_POWER|SCU_OSC|CLKCTRL|CMU|CRG|NVMCTRL|FMC|EFC|SUPC)\d*$", re.I)
_READY_FIELD = re.compile(r"(RDY|READY|STARTED|LOCK\d*|LOCKED|STABLE|STAT_OK)$", re.I)


class GenericPlatformError(RuntimeError):
    pass


# -- ELF ---------------------------------------------------------------------------------

def elf_layout(elf: Path) -> dict[str, Any]:
    """Load segments and the initial stack pointer of a 32-bit little-endian ARM ELF."""
    data = elf.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise GenericPlatformError("Not a 32-bit little-endian ELF file.")
    machine = struct.unpack_from("<H", data, 18)[0]
    if machine != 40:
        raise GenericPlatformError("The firmware is not ARM code.")
    phoff, = struct.unpack_from("<I", data, 28)
    phentsize, phnum = struct.unpack_from("<HH", data, 42)
    segments = []
    for i in range(phnum):
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz = struct.unpack_from("<6I", data, phoff + i * phentsize)
        if p_type == PT_LOAD and p_memsz:
            segments.append({"offset": p_offset, "vaddr": p_vaddr, "paddr": p_paddr,
                             "filesz": p_filesz, "memsz": p_memsz})
    if not segments:
        raise GenericPlatformError("The ELF has no loadable segments.")
    code = [s for s in segments if s["filesz"]]
    first = min(code, key=lambda s: s["paddr"])
    initial_sp, = struct.unpack_from("<I", data, first["offset"])
    return {"segments": segments, "initial_sp": initial_sp, "vector_table": first["paddr"]}


def _align(value: int, to: int, up: bool) -> int:
    return ((value + to - 1) // to * to) if up else (value // to * to)


def memory_regions(layout: dict[str, Any], ram_bytes: int = 0) -> list[tuple[int, int]]:
    """(base, size) regions covering every load address, run-time address and
    the stack, merged and aligned to 4 KiB."""
    spans: list[tuple[int, int]] = []
    for seg in layout["segments"]:
        if seg["filesz"]:
            spans.append((seg["paddr"], seg["paddr"] + seg["filesz"]))
        spans.append((seg["vaddr"], seg["vaddr"] + seg["memsz"]))
    sp = layout["initial_sp"]
    if 0x10000000 <= sp <= 0x40000000:
        # The stack grows down from the initial SP: map the RAM block below it.
        ram_base = sp & 0xFFF00000 if sp & 0xFFF00000 != sp else (sp - 1) & 0xFFF00000
        low = min([ram_base] + [s for s, e in spans if ram_base <= s < sp])
        if ram_bytes:
            low = max(low, sp - ram_bytes) if sp - ram_bytes >= ram_base else low
        spans.append((low, sp))
    spans = sorted((_align(s, 0x1000, False), _align(e, 0x1000, True)) for s, e in spans if e > s)
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + 0x10000:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end - start) for start, end in merged]


# -- SVD-derived peripherals ---------------------------------------------------------------

def _clock_stub(name: str, base: int, registers: list[tuple[str, int, list[tuple[str, int, int]]]]) -> str:
    """A Python peripheral: echo writes, report every READY-type field as set,
    mirror SW into SWS."""
    ready: dict[int, int] = {}
    mirror: list[tuple[int, int, int, int]] = []  # offset, sw shift, sws shift, width
    size = 0x400
    for reg_name, offset, fields in registers:
        size = max(size, _align(offset + 4, 0x400, True))
        mask = 0
        by_name = {f[0].upper(): f for f in fields}
        for field_name, bit, width in fields:
            if _READY_FIELD.search(field_name) and not field_name.upper().endswith(("UNLOCK", "LOCKIE", "LOCKF")):
                mask |= ((1 << width) - 1) << bit
        if mask:
            ready[offset] = mask
        if "SW" in by_name and "SWS" in by_name:
            sw, sws = by_name["SW"], by_name["SWS"]
            mirror.append((offset, sw[1], sws[1], min(sw[2], sws[2])))
    script = [
        "if request.IsInit:",
        "    regs = {}",
        "elif request.IsRead:",
        "    v = regs.get(request.Offset, 0)",
        f"    v = v | {ready!r}.get(request.Offset, 0)",
    ]
    for offset, sw_shift, sws_shift, width in mirror:
        mask = (1 << width) - 1
        script += [f"    if request.Offset == {offset}:",
                   f"        v = (v & ~({mask} << {sws_shift})) | (((v >> {sw_shift}) & {mask}) << {sws_shift})"]
    script += ["    request.Value = v", "elif request.IsWrite:", "    regs[request.Offset] = request.Value"]
    body = "\n".join(script)
    return (f"{name.lower()}_stub: Python.PythonPeripheral @ sysbus 0x{base:08X}\n"
            f"    size: 0x{size:X}\n    initable: true\n    script: '''\n{body}\n'''\n")


def _uart_entry(name: str, base: int, registers: set[str], mcu: str) -> str:
    key = name.lower()
    if mcu.upper().startswith("STM32") and re.match(r"^(US?ART|LPUART)\d+$", name, re.I):
        if "ISR" in registers or "TDR" in registers:
            return f"{key}: UART.STM32F7_USART @ sysbus 0x{base:08X}\n    frequency: 200000000\n"
        if "SR" in registers and "DR" in registers:
            return f"{key}: UART.STM32_UART @ sysbus <0x{base:08X}, +0x100>\n"
    if mcu.upper().startswith("NRF5") and re.match(r"^UART0$", name, re.I):
        return f"{key}: UART.NRF52840_UART @ sysbus 0x{base:08X}\n"
    return ""


def build_platform(elf: Path, mcu: str, core: str, ram_bytes: int = 0,
                   cpu_hz: int = 16_000_000) -> tuple[str, list[str]]:
    """(platform text, UART names) for *elf* on *mcu*. Raises GenericPlatformError."""
    layout = elf_layout(elf)
    cpu_type = _CPU_TYPES.get(core, "cortex-m4f")
    lines = [f"// Generated for {mcu} from {elf.name} and its SVD file (generic Cortex-M model)."]
    for index, (base, size) in enumerate(memory_regions(layout, ram_bytes)):
        lines.append(f"mem{index}: Memory.MappedMemory @ sysbus 0x{base:08X}\n    size: 0x{size:X}\n")
    lines.append(f"nvic: IRQControllers.NVIC @ sysbus 0xE000E000\n    priorityMask: 0xF0\n"
                 f"    systickFrequency: {int(cpu_hz)}\n    IRQ -> cpu@0\n")
    lines.append(f'cpu: CPU.CortexM @ sysbus\n    cpuType: "{cpu_type}"\n    nvic: nvic\n')
    uarts: list[str] = []
    try:
        from boards.svd import register_db

        db = register_db(mcu)
    except Exception:  # noqa: BLE001
        db = None
    if db is not None:
        used: set[int] = set()
        for name in db.peripherals():
            info = db.peripheral(name)
            if not info or info[1] in used or not (0x40000000 <= info[1] < 0x60000000 or info[1] >= 0xE0040000):
                continue
            regs = db.registers(name)
            if _CLOCK_PERIPHERAL.match(name):
                detail = [(r[0], r[1], [(f[0], f[1], f[2]) for f in db.fields(name, r[0])]) for r in regs]
                lines.append(_clock_stub(name, info[1], detail))
                used.add(info[1])
                continue
            entry = _uart_entry(name, info[1], {r[0].upper() for r in regs}, mcu)
            if entry:
                lines.append(entry)
                uarts.append(name.lower())
                used.add(info[1])
    return "\n".join(lines) + "\n", uarts
