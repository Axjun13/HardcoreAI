"""Run built firmware in the Renode simulator and capture what it does.

Used by the agent's ``simulate`` tool and the debugger tools: no board needed.
The firmware ELF is loaded into a Renode model of the part, run for a given
amount of simulated time, and the UART output, the final program counter (as a
symbol) and any accesses to peripherals the model lacks are reported.

Simulation is evidence the code runs, not that it works on the real board:
Renode models the CPU and common peripherals, not analog parts, timing of
external devices, or wiring.

Configuration:

* ``RENODE_BIN``  path to renode.exe / renode; or
* ``RENODE_DIR``  a folder containing it (searched one level deep)
* ``SIM_WORK_DIR`` scratch folder (default ``data/sim_runs``); Renode's own
  temp files go there too, never to the system drive's TEMP.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SIM_DIR = Path(__file__).resolve().parent / "sim"

# Renode models, by MCU name prefix (most specific first):
# prefix -> (Renode platform file, our overlays, UARTs if the model file cannot be read).
PLATFORMS: dict[str, tuple[str, list[str], list[str]]] = {
    "STM32F103": ("platforms/cpus/stm32f103.repl", ["stm32f1_rcc.repl"], ["usart1", "usart2", "usart3"]),
    "STM32F10": ("platforms/cpus/stm32f103.repl", ["stm32f1_rcc.repl"], ["usart1", "usart2", "usart3"]),
    "STM32F042": ("platforms/cpus/stm32f042.repl", [], ["usart1", "usart2"]),
    "STM32F072": ("platforms/cpus/stm32f072.repl", [], ["usart1", "usart2", "usart3", "usart4"]),
    "STM32F0": ("platforms/cpus/stm32f0.repl", [], ["usart1", "usart2"]),
    "STM32F412": ("platforms/cpus/stm32f412.repl", [], ["usart1", "usart2", "usart6"]),
    "STM32F429": ("platforms/cpus/stm32f429.repl", [], ["usart1", "usart2", "usart3"]),
    "STM32F439": ("platforms/cpus/stm32f429.repl", [], ["usart1", "usart2", "usart3"]),
    "STM32F4": ("platforms/cpus/stm32f4.repl", [], ["usart1", "usart2", "usart3", "uart4", "uart5"]),
    "STM32F7": ("platforms/cpus/stm32f746.repl", [], ["usart1", "usart2", "usart3", "usart6"]),
    "STM32G0": ("platforms/cpus/stm32g0.repl", [], ["usart1", "usart2"]),
    "STM32H7": ("platforms/cpus/stm32h743.repl", [], ["usart1", "usart2", "usart3"]),
    "STM32L07": ("platforms/cpus/stm32l072.repl", [], ["usart1", "usart2", "lpuart1"]),
    "STM32L0": ("platforms/cpus/stm32l071.repl", [], ["usart1", "usart2", "lpuart1"]),
    "STM32L1": ("platforms/cpus/stm32l151.repl", [], ["usart1", "usart2", "usart3"]),
    "STM32L5": ("platforms/cpus/stm32l552.repl", [], ["usart1", "usart2", "usart3", "lpuart1"]),
    "NRF52": ("platforms/cpus/nrf52840.repl", [], ["uart0", "uart1"]),
    "ATSAMD21": ("platforms/cpus/atsamd21j17d-aft.repl", [], ["usart0", "usart1", "usart2"]),
    "SAMD21": ("platforms/cpus/atsamd21j17d-aft.repl", [], ["usart0", "usart1", "usart2"]),
    "ATSAMD51": ("platforms/cpus/atsamd51g19a.repl", [], ["sercom3"]),
    "SAMD51": ("platforms/cpus/atsamd51g19a.repl", [], ["sercom3"]),
    "ATSAME70": ("platforms/cpus/sam_e70.repl", [], ["usart0", "usart1", "usart2"]),
    "R7FA4M1": ("platforms/cpus/renesas-r7fa4m1a.repl", [], ["sci0", "sci1", "sci2", "sci9"]),
    "R7FA2E1": ("platforms/cpus/renesas-r7fa2e1a9.repl", [], ["sci0", "sci1", "sci2", "sci9"]),
    "R7FA6M5": ("platforms/cpus/renesas-r7fa6m5b.repl", [], ["sci0", "sci1", "sci2", "sci9"]),
    "R7FA8M1": ("platforms/cpus/renesas-r7fa8m1a.repl", [], ["sci0", "sci1", "sci2", "sci9"]),
    "MSP430F2619": ("platforms/cpus/msp430f2619.repl", [], ["uart0"]),
}

# QEMU (upstream) AVR machines, by MCU name prefix.
QEMU_AVR_MACHINES = {"ATMEGA328": "uno", "ATMEGA2560": "mega2560", "ATMEGA1280": "mega", "ATMEGA168": "2009"}
# Espressif's QEMU fork: MCU name prefix -> (binary, machine, bootloader offset).
QEMU_ESP_MACHINES = {
    "ESP32S3": ("qemu-system-xtensa", "esp32s3", 0x0),
    "ESP32C3": ("qemu-system-riscv32", "esp32c3", 0x0),
    "ESP32": ("qemu-system-xtensa", "esp32", 0x1000),
}

_UART_NAME = re.compile(r"^((?:usart|uart|lpuart|sercom|sci)\d*)\s*:", re.M)
_USING = re.compile(r'^using\s+"([^"]+)"', re.M)


def _repl_uarts(repl: Path, depth: int = 0) -> list[str]:
    """UART peripherals a Renode platform file defines (following ``using``)."""
    try:
        text = repl.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    names = _UART_NAME.findall(text)
    if depth < 3:
        for include in _USING.findall(text):
            names += _repl_uarts((repl.parent / include).resolve(), depth + 1)
    return list(dict.fromkeys(names))


FAULT_SYMBOLS = {
    "HardFault_Handler", "MemManage_Handler", "BusFault_Handler", "UsageFault_Handler",
    "NMI_Handler", "Default_Handler", "Error_Handler",
}
_UNIMPLEMENTED = re.compile(
    r"(?:unimplemented register (\w+):(\w+)|non existing peripheral at (0x[0-9A-Fa-f]+))"
)
MAX_SECONDS = 10.0


@dataclass
class SimResult:
    status: str  # passed | failed | error | unsupported
    detail: str = ""
    uart: dict[str, str] = field(default_factory=dict)
    pc_symbol: str = ""
    fault: bool = False
    unmodelled: list[str] = field(default_factory=list)
    # Accesses to addresses with no memory or peripheral: a BusFault on the chip.
    bus_errors: list[dict[str, str]] = field(default_factory=list)
    simulated_seconds: float = 0.0
    wall_seconds: float = 0.0
    # The model lacks hardware the firmware waits on: only part of the run is real.
    limited: bool = False
    # Pin activity (AVR simulator) and other facts about the run worth showing.
    gpio: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def output(self) -> str:
        return "\n".join(text for text in self.uart.values() if text)


def renode_bin() -> Path | None:
    explicit = os.getenv("RENODE_BIN", "").strip()
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    names = ("renode.exe", "renode") if os.name == "nt" else ("renode",)
    folder = os.getenv("RENODE_DIR", "").strip()
    if folder and Path(folder).is_dir():
        base = Path(folder)
        for candidate in [base, *sorted(p for p in base.iterdir() if p.is_dir())]:
            for name in names:
                if (candidate / name).is_file():
                    return candidate / name
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _part(mcu: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (mcu or "").upper())


def platform_for(mcu: str) -> tuple[str, list[str], list[str]] | None:
    """Renode (platform file, overlays, UARTs) for *mcu*, or None."""
    key = _part(mcu)
    for prefix, (platform, overlays, fallback) in PLATFORMS.items():
        if key.startswith(prefix):
            uarts = fallback
            binary = renode_bin()
            if binary is not None:
                uarts = _repl_uarts(binary.parent / platform) or fallback
            return platform, overlays, uarts
    return None


def backend_for(mcu: str) -> str:
    """Which simulator models *mcu*: renode, qemu-avr, qemu-esp, or ''."""
    key = _part(mcu)
    if any(key.startswith(p) for p in PLATFORMS):
        return "renode"
    if avr_sim_part(mcu):
        return "avr-sim"
    if any(key.startswith(p) for p in QEMU_AVR_MACHINES):
        return "qemu-avr"
    if _esp_machine(mcu):
        return "qemu-esp"
    if generic_arm_core(mcu):
        return "renode-generic"
    return ""


def avr_sim_part(mcu: str) -> bool:
    """True when the built-in AVR simulator can run *mcu* (a classic AVR whose
    avr-libc header is installed)."""
    try:
        from boards import avr_regs
        from services.sim.avr import part_for

        if not avr_regs.is_avr(mcu) or avr_regs.find_header(mcu) is None:
            return False
        part_for(mcu)
        return True
    except Exception:  # noqa: BLE001 - AvrError: megaAVR-0 / no header
        return False


def generic_arm_core(mcu: str) -> str:
    """The Cortex-M core of *mcu* when Renode can run it on a generated
    platform (its family is Cortex-M and its SVD file is installed), else ''."""
    try:
        from boards.families import profile_for
        from boards.svd import find_svd

        core = profile_for(mcu=mcu).core
    except Exception:  # noqa: BLE001
        return ""
    if not core.startswith("cortex-m"):
        return ""
    return (core if core != "cortex-m" else "cortex-m4") if find_svd(mcu) else ""


def _find_exe(names: tuple[str, ...], env_bin: str, env_dir: str) -> Path | None:
    explicit = os.getenv(env_bin, "").strip()
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    exe_names = [n + ".exe" for n in names] + list(names) if os.name == "nt" else list(names)
    folder = os.getenv(env_dir, "").strip()
    if folder and Path(folder).is_dir():
        base = Path(folder)
        candidates = [base, base / "bin"]
        for sub in sorted(p for p in base.iterdir() if p.is_dir()):
            candidates += [sub, sub / "bin"]
        for candidate in candidates:
            for name in exe_names:
                if (candidate / name).is_file():
                    return candidate / name
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def qemu_avr_bin() -> Path | None:
    return _find_exe(("qemu-system-avr",), "QEMU_AVR_BIN", "QEMU_DIR")


def qemu_esp_bin(binary: str) -> Path | None:
    env = "QEMU_ESP_XTENSA_BIN" if "xtensa" in binary else "QEMU_ESP_RISCV_BIN"
    return _find_exe((binary,), env, "QEMU_ESP_DIR")


def _avr_machine(mcu: str) -> str:
    key = _part(mcu)
    return next((m for p, m in QEMU_AVR_MACHINES.items() if key.startswith(p)), "")


_ESP_VARIANT = re.compile(r"^ESP32(S2|S3|C2|C3|C5|C6|C61|H2|P4)?")


def _esp_machine(mcu: str) -> tuple[str, str, int] | None:
    """Espressif QEMU spec for the exact chip variant (an ESP32-S2 is not an ESP32)."""
    match = _ESP_VARIANT.match(_part(mcu))
    if not match:
        return None
    return QEMU_ESP_MACHINES.get("ESP32" + (match.group(1) or ""))


_MACHINE_CACHE: dict[str, set[str]] = {}


def _qemu_machines(binary: Path) -> set[str]:
    """Machine names a QEMU binary supports (``-machine help``), cached."""
    key = str(binary)
    if key not in _MACHINE_CACHE:
        try:
            proc = subprocess.run([str(binary), "-machine", "help"], capture_output=True, text=True, timeout=30)
            _MACHINE_CACHE[key] = {line.split()[0] for line in proc.stdout.splitlines()[1:] if line.strip()}
        except (OSError, subprocess.SubprocessError):
            _MACHINE_CACHE[key] = set()
    return _MACHINE_CACHE[key]


def supported_parts() -> list[str]:
    return sorted(set(PLATFORMS) | set(QEMU_AVR_MACHINES) | set(QEMU_ESP_MACHINES))


def availability(mcu: str) -> str:
    """'' when the part can be simulated here, else the reason it cannot."""
    backend = backend_for(mcu)
    if not backend:
        return (f"{mcu or 'This board'} has no simulator model here. Simulated parts: "
                "STM32 F0/F1/F4/F7/G0/H7/L0/L1/L5, nRF52, SAMD21/SAMD51, SAME70, Renesas RA2E1/RA4M1/RA6M5/RA8M1 "
                "(Renode); any other Cortex-M part whose SVD file is installed (generated Renode model); "
                "classic AVRs -- ATmega, ATtiny, AT90 (built-in simulator, needs the AVR toolchain installed); "
                "ESP32, ESP32-S3, ESP32-C3 (Espressif QEMU).")
    if backend in ("renode", "renode-generic") and renode_bin() is None:
        return "The Renode simulator is not installed (set RENODE_DIR or RENODE_BIN)."
    if backend == "avr-sim":
        return ""
    if backend == "qemu-avr" and qemu_avr_bin() is None:
        return "QEMU with AVR support is not installed (set QEMU_DIR to the folder with qemu-system-avr)."
    if backend == "qemu-esp":
        binary_name, machine, _ = _esp_machine(mcu)  # type: ignore[misc]
        binary = qemu_esp_bin(binary_name)
        if binary is None:
            return (f"Espressif's QEMU ({binary_name}) is not installed (set QEMU_ESP_DIR to the folder "
                    "with it).")
        machines = _qemu_machines(binary)
        if machines and machine not in machines:
            return f"This Espressif QEMU build has no {machine} machine (it has: {', '.join(sorted(machines))[:200]})."
    return ""


def debug_availability(mcu: str) -> str:
    """'' when *mcu* can be stopped and inspected in simulation (GDB attached)."""
    backend = backend_for(mcu)
    if backend in ("renode", "renode-generic", "avr-sim"):
        return availability(mcu)
    if backend == "qemu-esp":
        reason = availability(mcu)
        if reason:
            return reason
        if esp_gdb(mcu) is None:
            return (f"The ESP-IDF GDB for {mcu} is not installed (PlatformIO installs it with the "
                    "Espressif toolchain); simulate still works.")
        return ""
    if backend == "qemu-avr":
        return (f"{mcu} runs in QEMU here, without a debugger; build an AVR project once so the built-in AVR "
                "simulator (which has one) can find the part's avr-libc header.")
    return availability(mcu) or f"{mcu} cannot be debugged in simulation."


renode_availability = debug_availability  # older name


def _work_root() -> Path:
    from services.hardware import DATA_DIR

    root = Path(os.getenv("SIM_WORK_DIR", str(DATA_DIR / "sim_runs")))
    root.mkdir(parents=True, exist_ok=True)
    return root


def _renode_path(path: Path | str) -> str:
    text = str(path).replace("\\", "/")
    return f'@"{text}"' if " " in text else f"@{text}"


def _run_for(seconds: float) -> str:
    seconds = max(0.001, min(float(seconds), MAX_SECONDS))
    whole = int(seconds)
    frac = round(seconds - whole, 6)
    return f"00:00:{whole:02d}" + (f".{int(round(frac * 1_000_000)):06d}" if frac else "")


def build_script(elf: Path, mcu: str, work: Path, seconds: float, gdb_port: int | None = None) -> str:
    found = platform_for(mcu)
    if found:
        platform, overlays, uarts = found
        lines = ['mach create "target"', f"machine LoadPlatformDescription @{platform}"]
        lines += [f"machine LoadPlatformDescription {_renode_path(SIM_DIR / o)}" for o in overlays]
    else:
        from boards.families import profile_for
        from services.sim.generic_arm import build_platform

        profile = profile_for(mcu=mcu)
        text, uarts = build_platform(elf, mcu, generic_arm_core(mcu), cpu_hz=profile.hsi_hz or 16_000_000)
        (work / "platform.repl").write_text(text, encoding="utf-8")
        lines = ['mach create "target"', f"machine LoadPlatformDescription {_renode_path(work / 'platform.repl')}"]
    lines.append(f"sysbus LoadELF {_renode_path(elf)}")
    for uart in uarts:
        lines.append(f"{uart} CreateFileBackend {_renode_path(work / f'{uart}.txt')} true")
    if gdb_port:
        # No autostart: a connection (even a port probe) must not start the
        # firmware before GDB has set its breakpoint.
        lines.append(f"machine StartGdbServer {int(gdb_port)} false")
        return "\n".join(lines) + "\n"
    lines += [
        f'emulation RunFor "{_run_for(seconds)}"',
        'echo "@@PC"',
        "sysbus FindSymbolAt `cpu PC`",
        'echo "@@END"',
        "quit",
    ]
    return "\n".join(lines) + "\n"


def _env(work: Path) -> dict[str, str]:
    env = dict(os.environ)
    # Renode writes temp files (SVD copies, assemblies) to TEMP: keep them in
    # the work folder, not on the system drive.
    env["TMP"] = env["TEMP"] = env["TMPDIR"] = str(work)
    return env


_BAD_ACCESS = re.compile(
    r"\[cpu: (0x[0-9A-Fa-f]+)\] (Read|Write)\w* (?:to|from) non existing peripheral at (0x[0-9A-Fa-f]+)")


def _peripheral_space(address: int) -> bool:
    """Regions with real hardware Renode may not model (vs. nothing at all)."""
    return (0x40000000 <= address < 0x60000000      # on-chip peripherals
            or 0xA0000000 <= address < 0xA0001000   # FSMC registers
            or 0xE0000000 <= address < 0xE0100000)  # Cortex-M core peripherals


def _bus_errors(log: str) -> list[dict[str, str]]:
    seen: dict[tuple[str, str], dict[str, str]] = {}
    for match in _BAD_ACCESS.finditer(log):
        pc, kind, address = match.groups()
        if _peripheral_space(int(address, 16)):
            continue
        seen.setdefault((pc, address), {"pc": pc, "access": kind.lower(), "address": address})
    return list(seen.values())[:5]


def _source_line(elf: Path, pc: str) -> str:
    """file:line for an instruction address, via the toolchain's addr2line."""
    found = _where(elf, pc)
    if found:
        return found
    try:
        from services.debug import _find_gdb

        gdb = _find_gdb()
        if not gdb:
            return ""
        tool = Path(gdb).with_name(Path(gdb).name.replace("gdb-py", "addr2line").replace("gdb", "addr2line"))
        proc = subprocess.run([str(tool), "-f", "-e", str(elf), pc], capture_output=True, text=True, timeout=20)
        lines = (proc.stdout or "").split()
        if len(lines) >= 2 and "??" not in lines[1]:
            where = lines[1].replace("\\", "/")
            # <workspace>/.pio/build/<env>/firmware.elf: show paths from <workspace>.
            root = str(elf.parents[3]).replace("\\", "/").rstrip("/") + "/" if len(elf.parents) > 3 else ""
            if root and where.startswith(root):
                where = where[len(root):]
            return f"{lines[0]} ({where})"
    except Exception:  # noqa: BLE001 — a missing line number is not an error
        pass
    return ""


def _unmodelled(log: str) -> list[str]:
    seen: dict[str, int] = {}
    for match in _UNIMPLEMENTED.finditer(log):
        if match.group(3) and not _peripheral_space(int(match.group(3), 16)):
            continue  # nothing there at all: reported as a bus error instead
        key = f"{match.group(1)}:{match.group(2)}" if match.group(1) else f"address {match.group(3)}"
        seen[key] = seen.get(key, 0) + 1
    return [f"{k} ({n} access{'es' if n > 1 else ''})" for k, n in sorted(seen.items(), key=lambda kv: -kv[1])][:12]


def run_firmware(elf: str | Path, mcu: str, seconds: float = 1.0, timeout: float = 240.0,
                 cpu_hz: int = 0) -> SimResult:
    """Run *elf* for *seconds* of simulated time. Never raises for sim problems."""
    reason = availability(mcu)
    if reason:
        return SimResult("unsupported", reason)
    elf = Path(elf).resolve()
    if not elf.is_file():
        return SimResult("error", f"No firmware file at {elf}; build first.")
    backend = backend_for(mcu)
    if backend == "avr-sim":
        return _run_avr_sim(elf, mcu, seconds, cpu_hz)
    if backend == "qemu-avr":
        return _run_qemu_avr(elf, mcu, seconds)
    if backend == "qemu-esp":
        return _run_qemu_esp(elf, mcu, seconds)
    return _run_renode(elf, mcu, seconds, timeout)


def _run_renode(elf: Path, mcu: str, seconds: float, timeout: float) -> SimResult:
    binary = renode_bin()
    work = Path(tempfile.mkdtemp(prefix="sim-", dir=_work_root()))
    started = time.perf_counter()
    try:
        script = work / "run.resc"
        try:
            script.write_text(build_script(elf, mcu, work, seconds), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - GenericPlatformError, unreadable ELF
            return SimResult("error", f"Could not build a simulator model for {mcu}: {exc}")
        try:
            proc = subprocess.run(
                [str(binary), "--disable-gui", "--plain", "--console", str(script)],
                cwd=str(binary.parent), env=_env(work), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            )
            log = (proc.stdout or "") + "\n" + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            return SimResult("error", f"The simulator did not finish within {int(timeout)} s.",
                             wall_seconds=round(time.perf_counter() - started, 1))
        uart = {}
        for path in sorted(work.glob("*.txt")):
            text = path.read_text(encoding="utf-8", errors="replace")
            if text:
                uart[path.stem] = text[-20000:]
        pc_symbol = ""
        match = re.search(r"@@PC\s*\n(.*?)\n.*?@@END", log, re.S)
        if match:
            pc_symbol = match.group(1).strip().splitlines()[-1].strip() if match.group(1).strip() else ""
        errors = [line for line in log.splitlines() if "There was an error executing command" in line
                  or "[ERROR]" in line or "CPU abort" in line]
        if errors and not match:
            return SimResult("error", "Renode failed: " + " | ".join(errors[:3])[:600],
                             wall_seconds=round(time.perf_counter() - started, 1))
        base = pc_symbol.split("+")[0].split("(")[0].strip()
        fault = base in FAULT_SYMBOLS or any("CPU abort" in e for e in errors)
        bus_errors = _bus_errors(log)
        for item in bus_errors:
            item["where"] = _source_line(elf, item["pc"])
        result = SimResult(
            status="failed" if fault or bus_errors else "passed",
            uart=uart,
            pc_symbol=pc_symbol,
            fault=fault or bool(bus_errors),
            unmodelled=_unmodelled(log),
            bus_errors=bus_errors,
            simulated_seconds=min(float(seconds), MAX_SECONDS),
            wall_seconds=round(time.perf_counter() - started, 1),
        )
        if bus_errors and not fault:
            first = bus_errors[0]
            result.detail = (
                f"The firmware {'wrote to' if first['access'] == 'write' else 'read from'} {first['address']}, "
                f"where there is no memory or peripheral, at {first.get('where') or first['pc']}. On the chip this "
                "raises a BusFault (escalating to HardFault); the simulator ignores it and kept running."
            )
            return result
        generic = (" Model: generic Cortex-M built from the firmware and the SVD file (memory, SysTick, "
                   "clock-ready flags and UARTs are modelled; other peripherals read as 0)."
                   if platform_for(mcu) is None else "")
        if generic and result.unmodelled:
            result.limited = True
        result.detail = (
            f"Stopped in {pc_symbol} after {result.simulated_seconds:g} s simulated: the firmware faulted or hit its error handler."
            if fault else f"Ran {result.simulated_seconds:g} s of simulated time; ended in {pc_symbol or 'an unknown location'}."
        )
        result.detail += generic
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


# -- QEMU backends (AVR, ESP32) ---------------------------------------------------------

_ESP_PANIC = re.compile(
    r"(Guru Meditation Error[^\n]*|abort\(\) was called[^\n]*|Stack canary watchpoint triggered[^\n]*|"
    r"assert failed[^\n]*|\*\*\*ERROR\*\*\* A stack overflow[^\n]*|Task watchdog got triggered[^\n]*)"
)
_ESP_PC = re.compile(r"(?:\bPC\s*:\s*|MEPC\s*:\s*|Backtrace:\s*)(0x[0-9a-fA-F]{8})")
_ESP_BOOT_FAIL = re.compile(r"(invalid header[^\n]*|No bootable app partitions[^\n]*|"
                            r"chip revision[^\n]*not[^\n]*|Image requires efuse blk rev[^\n]*)", re.I)
_QEMU_UNIMP = re.compile(r"unimplemented device (?:read|write)[^\n]*?\(addr 0x([0-9a-fA-F]+)\)|"
                         r"(\w[\w-]*): unimplemented device (?:read|write)")


def _find_addr2line(elf: Path) -> str:
    """The addr2line matching the firmware's architecture (ELF machine field)."""
    try:
        machine = int.from_bytes(elf.read_bytes()[18:20], "little")
    except OSError:
        return ""
    prefix = {40: "arm-none-eabi-", 94: "xtensa-", 243: "riscv32-esp-elf-", 83: "avr-"}.get(machine, "")
    if not prefix:
        return ""
    try:
        from services.hardware import platformio_packages_dir

        packages = platformio_packages_dir()
        hits = sorted(p for p in packages.glob(f"*/bin/{prefix}*addr2line*") if p.is_file())
        if prefix == "xtensa-":
            # Pick the toolchain for this chip when several are installed.
            hits.sort(key=lambda p: ("esp32s3" in str(elf).lower()) != ("esp32s3" in p.name))
        if hits:
            return str(hits[0])
    except Exception:  # noqa: BLE001
        pass
    return shutil.which(f"{prefix}addr2line") or ""


def _where(elf: Path, pc: str) -> str:
    tool = _find_addr2line(elf)
    if not tool:
        return ""
    try:
        proc = subprocess.run([tool, "-f", "-e", str(elf), pc], capture_output=True, text=True, timeout=20)
        lines = (proc.stdout or "").split()
        if len(lines) >= 2 and "??" not in lines[1]:
            where = lines[1].replace("\\", "/")
            root = str(elf.parents[3]).replace("\\", "/").rstrip("/") + "/" if len(elf.parents) > 3 else ""
            if root and where.startswith(root):
                where = where[len(root):]
            return f"{lines[0]} ({where})"
    except Exception:  # noqa: BLE001
        pass
    return ""


def _run_qemu(cmd: list[str], work: Path, seconds: float, boot_seconds: float,
              serial: Path) -> tuple[str, float]:
    """Run QEMU for *seconds* (+ boot time) of wall clock, then stop it.

    The guest's serial port is QEMU's stdout (``-serial stdio``), written to
    *serial*: QEMU's own ``file:`` backend loses buffered output when the
    process is stopped on Windows. QEMU's messages go to the returned log."""
    started = time.perf_counter()
    log = work / "qemu.log"
    with open(serial, "wb") as out, open(log, "w", encoding="utf-8") as err:
        proc = subprocess.Popen(cmd, cwd=str(work), env=_env(work), stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err)
        try:
            proc.wait(timeout=min(float(seconds), MAX_SECONDS) + boot_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    return log.read_text(encoding="utf-8", errors="replace"), round(time.perf_counter() - started, 1)


def _qemu_unmodelled(log: str) -> list[str]:
    seen: dict[str, int] = {}
    for match in _QEMU_UNIMP.finditer(log):
        key = match.group(2) or f"address 0x{match.group(1)}"
        seen[key] = seen.get(key, 0) + 1
    return [f"{k} ({n} access{'es' if n > 1 else ''})" for k, n in sorted(seen.items(), key=lambda kv: -kv[1])][:12]


def _run_avr_sim(elf: Path, mcu: str, seconds: float, cpu_hz: int = 0) -> SimResult:
    """Classic AVR firmware in the built-in simulator (services/sim/avr.py)."""
    from services.sim import avr

    # The board's clock (F_CPU): delays and baud rates are counted in its cycles.
    cpu_hz = int(cpu_hz or 0) or int(os.getenv("AVR_SIM_CPU_HZ", "0") or 0) or 16_000_000
    started = time.perf_counter()
    try:
        run = avr.run_elf(elf, mcu, min(float(seconds), MAX_SECONDS), cpu_hz=cpu_hz)
    except avr.AvrError as exc:
        return SimResult("error", str(exc), wall_seconds=round(time.perf_counter() - started, 1))
    wall = round(time.perf_counter() - started, 1)
    failed = bool(run.fault or run.resets)
    result = SimResult(
        status="failed" if failed else "passed", uart=run.uart, pc_symbol=run.pc_symbol, fault=bool(run.fault),
        unmodelled=run.unmodelled, simulated_seconds=round(run.seconds, 3), wall_seconds=wall,
        gpio=run.gpio, notes=run.notes,
    )
    result.pc_symbol = avr.demangle(run.pc_symbol)
    where = f" in {avr.demangle(run.fault_symbol)}" if run.fault_symbol else ""
    if run.fault:
        result.detail = f"{run.fault} (stopped{where} after {run.seconds:.3f} s simulated)"
        line = _source_line(elf, f"0x{_symbol_pc(run.fault_symbol, elf):X}") if run.fault_symbol else ""
        if line and "?" not in line:
            result.detail += f" Source: {line}."
    elif run.resets:
        result.detail = (f"The program restarted {len(run.resets)} time(s): " + "; ".join(run.resets[:3])
                         + ("" if len(run.resets) <= 3 else f"; and {len(run.resets) - 3} more") + ".")
    else:
        result.detail = (f"Ran {run.seconds:g} s of simulated time at {cpu_hz / 1e6:g} MHz on the built-in AVR "
                         f"simulator ({mcu}); ended in {result.pc_symbol or 'an unknown location'}.")
    if run.reason == "wall":
        result.limited = True
        result.detail += f" Stopped early by the wall-clock limit (only {run.seconds:.3f} s simulated)."
    if mcu.upper().replace("-", "").startswith(("ATMEGA32U4", "ATMEGA16U4", "AT90USB")):
        result.notes.append("USB is not simulated: on this chip Serial is USB, so its output does not appear "
                            "(Serial1 does). A sketch that waits with while (!Serial) stops there.")
    return result


def _symbol_pc(symbol: str, elf: Path) -> int:
    """Byte address of 'name+offset' in *elf* (0 if unknown)."""
    from services.sim.avr import load_elf

    name, _, offset = symbol.partition("+")
    try:
        _chunks, symbols = load_elf(elf)
    except Exception:  # noqa: BLE001
        return 0
    base = symbols.get(name, (0, 0))[0]
    return base + int(offset or 0)


_AVR_STALLS = {
    "avr-timer8": "the 8-bit timers (Timer0 drives delay() and millis())",
    "avr-adc": "the ADC (analogRead)",
    "avr-twi": "TWI/I2C (Wire)",
    "avr-spi": "SPI",
    "avr-eeprom": "the EEPROM",
    "avr-watchdog": "the watchdog",
}


def _run_qemu_avr(elf: Path, mcu: str, seconds: float) -> SimResult:
    """AVR firmware in QEMU's Arduino machines (Uno, Mega, Duemilanove).

    QEMU models the AVR core, USART, 16-bit timers and GPIO. The 8-bit
    timers (Timer0, behind Arduino's delay() and millis()), ADC, TWI (I2C) and
    SPI are not modelled, so code that waits on them stalls; the result says
    so (``limited``)."""
    binary = qemu_avr_bin()
    work = Path(tempfile.mkdtemp(prefix="simavr-", dir=_work_root()))
    try:
        cmd = [str(binary), "-machine", _avr_machine(mcu), "-bios", str(elf), "-display", "none",
               "-monitor", "none", "-serial", "stdio",
               "-d", "unimp,guest_errors", "-D", (work / "qemu-debug.log").as_posix()]
        log, wall = _run_qemu(cmd, work, seconds, boot_seconds=1.5, serial=work / "usart0.txt")
        debug_log = (work / "qemu-debug.log").read_text(encoding="utf-8", errors="replace") \
            if (work / "qemu-debug.log").exists() else ""
        uart_text = (work / "usart0.txt").read_text(encoding="utf-8", errors="replace") \
            if (work / "usart0.txt").exists() else ""
        if "qemu-system-avr:" in log and not uart_text:
            return SimResult("error", "QEMU failed: " + log.strip()[:600], wall_seconds=wall)
        result = SimResult(
            status="passed", uart={"usart0": uart_text[-20000:]} if uart_text else {},
            unmodelled=_qemu_unmodelled(debug_log), simulated_seconds=min(float(seconds), MAX_SECONDS),
            wall_seconds=wall,
        )
        result.detail = (f"Ran about {result.simulated_seconds:g} s on QEMU's {_avr_machine(mcu)} machine "
                         f"({mcu}). QEMU runs AVR code in real time, so timing is approximate.")
        stalls = sorted({name for name, label in _AVR_STALLS.items() if name in debug_log})
        if stalls:
            result.limited = True
            result.detail += (" QEMU does not model " + ", ".join(_AVR_STALLS[s] for s in stalls)
                              + ": code that waits on it stops there, so only behaviour before that point was "
                              "simulated (not a fault in the firmware).")
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def esp_flash_image(elf: Path, bootloader_offset: int, size: int = 4 * 1024 * 1024) -> bytes:
    """A whole flash image from PlatformIO's build output next to *elf*:
    bootloader.bin, partitions.bin, boot_app0.bin (if any) and firmware.bin."""
    build = elf.parent
    parts = [(bootloader_offset, build / "bootloader.bin"), (0x8000, build / "partitions.bin"),
             (0x10000, build / "firmware.bin")]
    boot_app0 = next(iter(sorted(build.glob("boot_app0.bin"))), None)
    if boot_app0:
        parts.append((0xE000, boot_app0))
    missing = [p.name for _, p in parts if not p.is_file()]
    if missing:
        raise FileNotFoundError(", ".join(missing))
    end = max(offset + p.stat().st_size for offset, p in parts)
    while size < end:
        size *= 2
    image = bytearray(b"\xff" * size)
    for offset, path in parts:
        data = path.read_bytes()
        image[offset:offset + len(data)] = data
    return bytes(image)


def esp_qemu_command(elf: Path, mcu: str, work: Path, gdb_port: int | None = None,
                     wait: bool = True) -> list[str]:
    """Espressif QEMU command line for *elf* (writes work/flash.bin). With
    *gdb_port*, QEMU serves GDB there and (*wait*) does not start until GDB
    continues it."""
    binary_name, machine, boot_offset = _esp_machine(mcu)  # type: ignore[misc]
    binary = qemu_esp_bin(binary_name)
    (work / "flash.bin").write_bytes(esp_flash_image(elf, boot_offset))
    cmd = [str(binary), "-machine", machine, "-display", "none", "-monitor", "none", "-no-reboot",
           "-drive", f"file={(work / 'flash.bin').as_posix()},if=mtd,format=raw", "-serial", "stdio"]
    if "riscv" in binary_name:
        cmd[1:1] = ["-icount", "3"]
    if gdb_port:
        cmd += ["-gdb", f"tcp:127.0.0.1:{int(gdb_port)}"] + (["-S"] if wait else [])
    return cmd


def esp_gdb(mcu: str) -> Path | None:
    """The ESP-IDF GDB for *mcu*'s core (xtensa-esp32-elf-gdb, riscv32-esp-elf-gdb, ...)."""
    found = _esp_machine(mcu)
    if not found:
        return None
    binary_name, machine, _ = found
    names = (("riscv32-esp-elf-gdb",) if "riscv" in binary_name else
             (f"xtensa-{machine}-elf-gdb", "xtensa-esp-elf-gdb", "xtensa-esp32-elf-gdb"))
    try:
        from services.hardware import platformio_packages_dir

        packages = platformio_packages_dir()
        for name in names:
            for exe in sorted(packages.glob(f"tool-*gdb*/bin/{name}*")) + sorted(packages.glob(f"toolchain-*/bin/{name}*")):
                if exe.is_file() and exe.suffix in ("", ".exe"):
                    return exe
    except Exception:  # noqa: BLE001
        pass
    for name in names:
        hit = shutil.which(name)
        if hit:
            return Path(hit)
    return None


def _run_qemu_esp(elf: Path, mcu: str, seconds: float) -> SimResult:
    """ESP32-family firmware in Espressif's QEMU, from a flash image built
    from the bootloader, partition table and app. Wi-Fi and Bluetooth are not
    emulated; a panic (Guru Meditation, abort, watchdog) is a failure."""
    _binary_name, machine, _boot_offset = _esp_machine(mcu)  # type: ignore[misc]
    work = Path(tempfile.mkdtemp(prefix="simesp-", dir=_work_root()))
    try:
        try:
            cmd = esp_qemu_command(elf, mcu, work)
        except FileNotFoundError as exc:
            return SimResult("error", f"The build output lacks {exc}; rebuild the project first.")
        log, wall = _run_qemu(cmd, work, seconds, boot_seconds=4.0, serial=work / "uart0.txt")
        uart_text = (work / "uart0.txt").read_text(encoding="utf-8", errors="replace") \
            if (work / "uart0.txt").exists() else ""
        if not uart_text and log.strip():
            return SimResult("error", "Espressif QEMU failed: " + log.strip()[:600], wall_seconds=wall)
        boot_fail = _ESP_BOOT_FAIL.search(uart_text)
        if boot_fail:
            return SimResult("error", f"The image did not boot in QEMU: {boot_fail.group(1).strip()}",
                             uart={"uart0": uart_text[-20000:]}, wall_seconds=wall)
        panic = _ESP_PANIC.search(uart_text)
        result = SimResult(status="failed" if panic else "passed", uart={"uart0": uart_text[-20000:]},
                           fault=bool(panic), simulated_seconds=min(float(seconds), MAX_SECONDS), wall_seconds=wall)
        if panic:
            pc = _ESP_PC.search(uart_text[panic.start():])
            where = _where(elf, pc.group(1)) if pc else ""
            result.pc_symbol = where or (pc.group(1) if pc else "")
            result.detail = f"The firmware crashed on {machine}: {panic.group(1).strip()}" + \
                (f" at {where}." if where else ".")
        else:
            result.detail = (f"Ran about {result.simulated_seconds:g} s on Espressif QEMU ({machine}). "
                             "Wi-Fi and Bluetooth are not emulated.")
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def render_result(result: SimResult, max_chars: int = 3000) -> str:
    lines = [f"Simulation {result.status.upper()}: {result.detail}"]
    if result.uart:
        for name, text in result.uart.items():
            shown = text if len(text) <= max_chars else "...\n" + text[-max_chars:]
            lines.append(f"\n{name} output ({len(text.splitlines())} line(s)):\n{shown.rstrip()}")
    elif result.status in {"passed", "failed"}:
        lines.append("\nNo UART output.")
    if result.gpio:
        lines.append("\nPin activity (output pins):\n  " + "\n  ".join(result.gpio))
    if result.notes:
        lines.append("\nNotes:\n  " + "\n  ".join(result.notes))
    if result.unmodelled:
        lines.append(
            "\nThe simulator does not model these registers/addresses (reads return defaults, "
            "so code that waits on them may stall here but not on the board):\n  " + "\n  ".join(result.unmodelled)
        )
    return "\n".join(lines)
