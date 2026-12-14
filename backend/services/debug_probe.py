"""One-shot, read-only debugger inspection for the agent.

Connects GDB to a running target, optionally lets it run until a function or
line is reached, then reads core registers, the backtrace, locals, and any
memory or peripheral registers asked for, and disconnects. Two targets:

* ``simulation``: Renode's GDB server on the built ELF. No board, no approval.
* ``hardware``: OpenOCD on the connected board (ST-Link). The agent tool asks
  the user before connecting, like flashing.

Nothing is written to the target: expressions with assignments, increments or
function calls are refused, and GDB is never given ``set var``/``call``.
When the CPU is in a fault handler, the Cortex-M fault registers and the
stacked exception frame are decoded to the faulting instruction.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

GDB_TIMEOUT = 90.0
SERVER_START_TIMEOUT = 90.0
MAX_READS = 12
MAX_WORDS = 64

# Cortex-M exception numbers (IPSR) of the fault handlers.
_FAULTS = {2: "NMI", 3: "HardFault", 4: "MemManage fault", 5: "BusFault", 6: "UsageFault"}
_CFSR_BITS = {
    0: "IACCVIOL: instruction access violation", 1: "DACCVIOL: data access violation",
    3: "MUNSTKERR", 4: "MSTKERR", 7: "MMARVALID",
    8: "IBUSERR: instruction bus error", 9: "PRECISERR: precise data bus error (BFAR holds the address)",
    10: "IMPRECISERR: imprecise data bus error", 11: "UNSTKERR", 12: "STKERR", 15: "BFARVALID",
    16: "UNDEFINSTR: undefined instruction", 17: "INVSTATE: invalid state (Thumb bit / bad function pointer)",
    18: "INVPC: invalid PC load", 19: "NOCP: no coprocessor (FPU disabled?)",
    24: "UNALIGNED: unaligned access", 25: "DIVBYZERO: divide by zero",
}

_SAFE_EXPR = re.compile(r"^[\w\s\.\->\[\]\*&\(\)\+\-/%<>|^~!,:'\"=]+$")
# Any assignment (=, +=, <<=, ...), increment/decrement, call or GDB "set".
_UNSAFE = re.compile(r"(?<![=!<>])=(?!=)|<<=|>>=|\+\+|--|\bcall\b|\bset\b|\$\w+\s*=", re.I)
_CALL = re.compile(r"\b(?!sizeof\b)[A-Za-z_]\w*\s*\(")
_CAST = re.compile(r"\(\s*(?:const\s+|volatile\s+)*[A-Za-z_]\w*(?:\s*\*)+\s*\)")
_ADDR = re.compile(r"^(0x[0-9A-Fa-f]{1,8})(?:\s*[:x]\s*(\d{1,3}))?$")


class DebugError(RuntimeError):
    pass


@dataclass
class Inspection:
    status: str  # ok | not_reached | error
    detail: str = ""
    stopped_at: str = ""
    registers: dict[str, str] = field(default_factory=dict)
    backtrace: list[str] = field(default_factory=list)
    locals: str = ""
    reads: dict[str, str] = field(default_factory=dict)
    fault: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# -- tools ----------------------------------------------------------------------------


def find_gdb() -> str | None:
    from services.debug import _find_gdb

    found = _find_gdb()
    if found and (Path(found).is_file() or shutil.which(found)):
        return found
    return None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_port(port: int, proc: subprocess.Popen, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise DebugError(f"The debug server exited early (code {proc.returncode}).")
        with socket.socket() as sock:
            sock.settimeout(0.5)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.5)
    raise DebugError(f"The debug server did not open port {port} within {int(timeout)} s.")


def _kill(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


# -- read requests ------------------------------------------------------------------------


def check_expression(expr: str) -> str:
    """Raise DebugError unless *expr* is a side-effect-free C expression."""
    expr = (expr or "").strip()
    if not expr or len(expr) > 120 or not _SAFE_EXPR.match(expr):
        raise DebugError(f"'{expr}' is not a plain C expression.")
    if _UNSAFE.search(expr):
        raise DebugError(f"'{expr}' would change the target (assignment, ++/-- or call); only reads are allowed.")
    if _CALL.search(_CAST.sub("", expr)):
        raise DebugError(f"'{expr}' calls a function on the target; only reads are allowed.")
    return expr


def read_commands(item: str, mcu: str) -> tuple[str, list[str]]:
    """(label, GDB commands) for one read request.

    Accepts ``0x20000000`` / ``0x20000000:8`` (words), ``USART1->BRR`` (SVD),
    or a C expression such as ``huart1.Instance`` or ``buf[2]``."""
    item = (item or "").strip()
    match = _ADDR.match(item)
    avr = _avr_read(item, match, mcu)
    if avr:
        return avr
    if match:
        count = max(1, min(int(match.group(2) or 1), MAX_WORDS))
        return item, [f"x/{count}xw {match.group(1)}"]
    if "->" in item or re.match(r"^[A-Z][A-Z0-9]+_[A-Z0-9]+$", item):
        from boards.svd import register_address

        found = register_address(mcu, item) if mcu else None
        if found:
            name, address, bits = found
            unit = {8: "b", 16: "h"}.get(bits, "w")
            return f"{name} @0x{address:08X}", [f"x/1x{unit} 0x{address:08X}"]
        if re.match(r"^[A-Z][A-Z0-9]*->[A-Z][A-Z0-9_]*$", item):
            raise DebugError(f"{item} is not a register of {mcu or 'this part'} (checked its SVD file).")
    expr = check_expression(item)
    return expr, [f"print /x {expr}" if not re.search(r"[\[\.]|->", expr) else f"print {expr}"]


def _avr_read(item: str, match: Any, mcu: str) -> tuple[str, list[str]] | None:
    """AVR: addresses are data space (avr-gdb maps it at 0x800000) and
    register names come from the part's avr-libc header."""
    try:
        from boards import avr_regs
    except Exception:  # noqa: BLE001
        return None
    if not mcu or not avr_regs.is_avr(mcu):
        return None
    if match:
        count = max(1, min(int(match.group(2) or 1), MAX_WORDS))
        return item, [f"x/{count}xb 0x{0x800000 + int(match.group(1), 16):X}"]
    name = item.upper()
    if re.match(r"^[A-Z][A-Z0-9_]*$", name):
        header = avr_regs.find_header(mcu)
        reg = avr_regs.parse_header(str(header))["registers"].get(name) if header else None
        if reg:
            unit = "h" if reg["size"] == 16 else "b"
            return f"{name} @0x{reg['address']:02X}", [f"x/1x{unit} 0x{0x800000 + reg['address']:X}"]
    return None


# -- GDB script and output -------------------------------------------------------------------

_MARK = "@@"


def gdb_commands(port: int, *, stop_at: str = "", hardware: bool = False,
                 reads: list[tuple[str, list[str]]] = (), arch: str = "arm") -> tuple[list[str], str, list[str]]:
    """(commands before the fault block, fault block script, closing commands).

    Each command is passed with its own -ex so one failing read does not stop
    the rest (an error inside a sourced file aborts the whole file). Only the
    conditional fault decoding needs a script file. ``target remote`` (not
    extended-remote) because GDB 8 asserts on Renode's thread list otherwise.
    """
    head = ["set pagination off", "set confirm off", "set print pretty off", "set width 0",
            f"target remote localhost:{port}"]
    if stop_at:
        head.append(f"{'hbreak' if hardware else 'break'} {stop_at}")
        if not hardware and arch == "arm":
            head.append("monitor start")  # Renode: start the machine (no autostart)
        head.append("continue")
    elif hardware:
        head.append("monitor halt")
    nl = "\\n"  # GDB's echo needs the two characters backslash + n
    head += [
        f"echo {_MARK}STOP{nl}", "info symbol $pc", "info line *$pc",
        f"echo {_MARK}REGS{nl}", "info registers",
        f"echo {_MARK}BT{nl}", "bt 12",
        f"echo {_MARK}LOCALS{nl}", "info locals",
    ]
    for label, commands in reads:
        head.append(f"echo {_MARK}READ {label}{nl}")
        head += commands
    fault = "\n".join([
        "if ($xpsr & 0x1ff) >= 2 && ($xpsr & 0x1ff) <= 6",
        f"  echo {_MARK}FAULT{nl}",
        "  p/x $xpsr & 0x1ff",
        "  x/4xw 0xE000ED28",
        "  x/8xw $sp",
        "  info symbol ((unsigned int *)$sp)[6]",
        "  info line *(((unsigned int *)$sp)[6])",
        "end",
    ]) + "\n"
    if arch != "arm":
        fault = ""  # the Cortex-M fault registers do not exist there
    tail = [f"echo {_MARK}END{nl}", "detach" if hardware else "kill"]
    return head, fault, tail


def _sections(output: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    current = None
    buf: list[str] = []
    for line in output.splitlines():
        if line.startswith(_MARK):
            if current:
                parts[current] = "\n".join(buf).strip()
            current, buf = line[len(_MARK):].strip(), []
        elif current:
            buf.append(line)
    if current:
        parts[current] = "\n".join(buf).strip()
    return parts


def _words(text: str) -> list[int]:
    return [int(w, 16) for w in re.findall(r"0x[0-9a-fA-F]{8}\b", text.split(":", 1)[-1] if ":" in text else text)]


def decode_fault(text: str) -> dict[str, Any]:
    lines = [l for l in text.splitlines() if l.strip()]
    fault: dict[str, Any] = {}
    ipsr = re.search(r"=\s*(0x[0-9a-f]+)", lines[0]) if lines else None
    number = int(ipsr.group(1), 16) if ipsr else 0
    fault["exception"] = _FAULTS.get(number, f"exception {number}")
    regs = [w for l in lines[1:2] for w in _words(l)]
    if len(regs) >= 4:
        cfsr, hfsr, _dfsr, mmfar = regs[:4]
        fault["cfsr"] = f"0x{cfsr:08X}"
        fault["hfsr"] = f"0x{hfsr:08X}"
        fault["causes"] = [desc for bit, desc in _CFSR_BITS.items() if cfsr & (1 << bit)]
        if hfsr & (1 << 30):
            fault["causes"].append("FORCED: a configurable fault escalated to HardFault")
        if cfsr & (1 << 7):
            fault["mmfar"] = f"0x{mmfar:08X}"
    frame = [w for l in lines[2:4] for w in _words(l)]
    if len(frame) >= 8:
        names = ["r0", "r1", "r2", "r3", "r12", "lr", "pc", "xpsr"]
        fault["stacked"] = {n: f"0x{v:08X}" for n, v in zip(names, frame)}
    rest = "\n".join(lines[4:])
    where = re.search(r"^(\S.*? in section \S+)", rest, re.M)
    line = re.search(r"Line (\d+) of \"([^\"]+)\"", rest)
    if where:
        fault["faulting_function"] = where.group(1)
    if line:
        fault["faulting_line"] = f"{line.group(2)}:{line.group(1)}"
    return fault


def parse_output(output: str, reads: list[tuple[str, list[str]]]) -> Inspection:
    parts = _sections(output)
    if "STOP" not in parts:
        tail = "\n".join(l for l in output.splitlines()[-8:] if l.strip())
        return Inspection("error", f"GDB did not reach the target: {tail[-500:]}")
    stop = parts["STOP"]
    where = stop.splitlines()[0] if stop else ""
    line = re.search(r"Line (\d+) of \"([^\"]+)\"", stop)
    stopped = where.replace(" in section .text", "")
    if line:
        stopped += f" ({line.group(2)}:{line.group(1)})"
    registers = {}
    for row in parts.get("REGS", "").splitlines():
        cols = row.split()
        if len(cols) >= 2 and re.match(r"^[a-z]\w*$", cols[0]):
            registers[cols[0]] = cols[1]
    result = Inspection(
        "ok",
        stopped_at=stopped,
        registers=registers,
        backtrace=[l.strip() for l in parts.get("BT", "").splitlines() if l.strip().startswith("#")][:12],
        locals=parts.get("LOCALS", "")[:1500],
    )
    for label, _commands in reads:
        result.reads[label] = parts.get(f"READ {label}", "")[:800]
    if "FAULT" in parts:
        result.fault = decode_fault(parts["FAULT"])
    return result


def run_gdb(elf: Path, commands: tuple[list[str], str, list[str]], timeout: float = GDB_TIMEOUT,
            gdb: str | None = None) -> str:
    gdb = gdb or find_gdb()
    if not gdb:
        raise DebugError("arm-none-eabi-gdb was not found (it comes with PlatformIO's ARM toolchain).")
    head, fault, tail = commands
    work = Path(tempfile.mkdtemp(prefix="gdb-", dir=_work_root()))
    try:
        fault_file = work / "fault.gdb"
        fault_file.write_text(fault, encoding="utf-8")
        args = [gdb, "-q", "-nx", "-batch"]
        for command in head:
            args += ["-ex", command]
        args += ["-x", str(fault_file)]
        for command in tail:
            args += ["-ex", command]
        args.append(str(elf))
        env = dict(os.environ, TMP=str(work), TEMP=str(work))
        # stderr merged into stdout, so an error lands in the section it belongs to.
        proc = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, env=env,
        )
        return proc.stdout or ""
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _work_root() -> Path:
    from services.simulation import _work_root as sim_root

    return sim_root()


# -- entry points -------------------------------------------------------------------------------


def _requests(read: list[str], mcu: str) -> list[tuple[str, list[str]]]:
    requests = []
    for item in [r for r in read if r.strip()][:MAX_READS]:
        requests.append(read_commands(item, mcu))
    return requests


def inspect_simulation(elf: str | Path, mcu: str, *, stop_at: str = "", after_seconds: float = 0.5,
                       read: list[str] = ()) -> Inspection:
    """Run *elf* in Renode, stop (at *stop_at*, or after *after_seconds*), inspect."""
    from services import simulation

    reason = simulation.debug_availability(mcu)
    if reason:
        return Inspection("error", reason)
    backend = simulation.backend_for(mcu)
    if backend == "avr-sim":
        return _inspect_avr(Path(elf).resolve(), mcu, stop_at=stop_at, after_seconds=after_seconds, read=read)
    if backend == "qemu-esp":
        return _inspect_esp(Path(elf).resolve(), mcu, stop_at=stop_at, after_seconds=after_seconds, read=read)
    elf = Path(elf).resolve()
    if not elf.is_file():
        return Inspection("error", f"No firmware file at {elf}; build first.")
    try:
        requests = _requests(list(read), mcu)
        if stop_at:
            check_expression(stop_at.replace(":", " "))
    except DebugError as exc:
        return Inspection("error", str(exc))

    port = free_port()
    work = Path(tempfile.mkdtemp(prefix="simgdb-", dir=_work_root()))
    script = simulation.build_script(elf, mcu, work, after_seconds, gdb_port=port)
    if not stop_at:
        # Run first, then open the GDB server on the paused machine.
        script = script.replace(f"machine StartGdbServer {port} false",
                                f'emulation RunFor "{simulation._run_for(after_seconds)}"\nmachine StartGdbServer {port} false')
    (work / "debug.resc").write_text(script, encoding="utf-8")
    binary = simulation.renode_bin()
    renode = None
    try:
        renode = subprocess.Popen(
            [str(binary), "--disable-gui", "--plain", "-P", "-1", str(work / "debug.resc")],
            cwd=str(binary.parent), env=simulation._env(work), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        _wait_for_port(port, renode, SERVER_START_TIMEOUT)
        try:
            output = run_gdb(elf, gdb_commands(port, stop_at=stop_at, reads=requests))
        except subprocess.TimeoutExpired:
            return Inspection("not_reached", f"{stop_at} was not reached within {int(GDB_TIMEOUT)} s of running.")
        return bad_location(output, stop_at) or parse_output(output, requests)
    except DebugError as exc:
        return Inspection("error", str(exc))
    finally:
        _kill(renode)
        shutil.rmtree(work, ignore_errors=True)


_BAD_LOCATION = re.compile(r'(Function "[^"]+" not defined|No source file named [^.\n]+|No line \d+ in [^.\n]+)')


def bad_location(output: str, stop_at: str) -> Inspection | None:
    """GDB could not place the breakpoint: say so instead of 'not reached'."""
    match = _BAD_LOCATION.search(output or "")
    if not stop_at or not match:
        return None
    return Inspection("error", f"{stop_at} is not a function or file:line in this firmware ({match.group(1)}). "
                               "Use a function name or source_file.cpp:line from the project.")


def _prepare(elf: Path, mcu: str, stop_at: str, read: list[str]) -> list[tuple[str, list[str]]]:
    if not elf.is_file():
        raise DebugError(f"No firmware file at {elf}; build first.")
    requests = _requests(list(read), mcu)
    if stop_at:
        check_expression(stop_at.replace(":", " "))
    return requests


def _inspect_avr(elf: Path, mcu: str, *, stop_at: str, after_seconds: float, read: list[str]) -> Inspection:
    """Built-in AVR simulator + its GDB server + avr-gdb."""
    from services.sim import avr
    from services.sim.avr_gdb import GdbServer

    try:
        requests = _prepare(elf, mcu, stop_at, read)
        gdb = avr_gdb()
        if gdb is None:
            raise DebugError("avr-gdb was not found (it comes with PlatformIO's toolchain-atmelavr).")
        chunks, symbols = avr.load_elf(elf)
        sim = avr.AvrSim(avr.part_for(mcu), chunks, symbols)
        if not stop_at:
            sim.run(int(min(max(after_seconds, 0.0), 10.0) * sim.cpu_hz))
        server = GdbServer(sim, max_cycles=sim.cycles + 10 * sim.cpu_hz)
        port = server.start()
        try:
            output = run_gdb(elf, gdb_commands(port, stop_at=stop_at, reads=requests, arch="avr"), gdb=gdb)
        finally:
            server.stop()
        bad = bad_location(output, stop_at)
        if bad:
            return bad
        if stop_at and not server.hit_breakpoint:
            return Inspection("not_reached", f"{stop_at} was not reached within 10 s of simulated time"
                              + (f" ({sim.fault})" if sim.fault else "") + ".")
        result = parse_output(output, requests)
        if sim.fault and result.status == "ok":
            result.fault = {"kind": "AVR fault", "detail": sim.fault}
        return result
    except (DebugError, avr.AvrError, subprocess.TimeoutExpired) as exc:
        return Inspection("error", str(exc) or "avr-gdb did not finish.")


def avr_gdb() -> str | None:
    try:
        from services.hardware import platformio_packages_dir

        for exe in sorted(platformio_packages_dir().glob("toolchain-atmelavr*/bin/avr-gdb*")):
            if exe.is_file() and exe.suffix in ("", ".exe"):
                return str(exe)
    except Exception:  # noqa: BLE001
        pass
    return shutil.which("avr-gdb")


def _inspect_esp(elf: Path, mcu: str, *, stop_at: str, after_seconds: float, read: list[str]) -> Inspection:
    """Espressif QEMU started with its GDB stub (-gdb ... -S) + the ESP-IDF GDB."""
    from services import simulation

    try:
        requests = _prepare(elf, mcu, stop_at, read)
    except DebugError as exc:
        return Inspection("error", str(exc))
    port = free_port()
    work = Path(tempfile.mkdtemp(prefix="espgdb-", dir=_work_root()))
    qemu = None
    try:
        try:
            # With a breakpoint QEMU waits for GDB (-S); without one it runs
            # for a while and GDB attaching stops it where it is.
            cmd = simulation.esp_qemu_command(elf, mcu, work, gdb_port=port, wait=bool(stop_at))
        except FileNotFoundError as exc:
            return Inspection("error", f"The build output lacks {exc}; rebuild the project first.")
        with open(work / "serial.txt", "wb") as serial:
            qemu = subprocess.Popen(cmd, cwd=str(work), env=simulation._env(work), stdin=subprocess.DEVNULL,
                                    stdout=serial, stderr=subprocess.DEVNULL)
        _wait_for_port(port, qemu, SERVER_START_TIMEOUT)
        if not stop_at:
            time.sleep(min(max(after_seconds, 0.1), 10.0) + 2.0)  # + boot time (wall clock)
        commands = gdb_commands(port, stop_at=stop_at, reads=requests, arch="esp")
        try:
            output = run_gdb(elf, commands, gdb=str(simulation.esp_gdb(mcu)))
        except subprocess.TimeoutExpired:
            return Inspection("not_reached", f"{stop_at} was not reached within {int(GDB_TIMEOUT)} s of running.")
        return bad_location(output, stop_at) or parse_output(output, requests)
    except DebugError as exc:
        return Inspection("error", str(exc))
    finally:
        _kill(qemu)
        shutil.rmtree(work, ignore_errors=True)


def inspect_hardware(elf: str | Path, board_id: str, mcu: str, *, probe: str = "ST-Link V2",
                     stop_at: str = "", read: list[str] = ()) -> Inspection:
    """Halt the connected board through OpenOCD, inspect it, and let it run again."""
    from services.debug import (
        _board_to_openocd_target,
        _find_openocd,
        _find_openocd_scripts,
        _probe_to_openocd_interface,
    )

    elf = Path(elf).resolve()
    if not elf.is_file():
        return Inspection("error", f"No firmware file at {elf}; build and flash first.")
    try:
        requests = _requests(list(read), mcu)
        if stop_at:
            check_expression(stop_at.replace(":", " "))
    except DebugError as exc:
        return Inspection("error", str(exc))
    openocd = _find_openocd()
    port = free_port()
    command = [openocd]
    scripts = _find_openocd_scripts()
    if scripts:
        command += ["-s", scripts]
    command += ["-f", _probe_to_openocd_interface(probe), "-f", _board_to_openocd_target(board_id),
                "-c", f"gdb_port {port}", "-c", "tcl_port disabled", "-c", "telnet_port disabled"]
    server = None
    try:
        try:
            server = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
        except OSError as exc:
            return Inspection("error", f"OpenOCD could not start: {exc}")
        _wait_for_port(port, server, 20)
        try:
            output = run_gdb(elf, gdb_commands(port, stop_at=stop_at, hardware=True, reads=requests))
        except subprocess.TimeoutExpired:
            return Inspection("not_reached", f"{stop_at} was not reached within {int(GDB_TIMEOUT)} s.")
        return parse_output(output, requests)
    except DebugError as exc:
        return Inspection("error", f"{exc} Is the board connected over ST-Link?")
    finally:
        _kill(server)


def render(result: Inspection, target: str) -> str:
    if result.status != "ok":
        return f"Debugger ({target}): {result.status.upper()}: {result.detail}"
    lines = [f"Debugger ({target}): stopped in {result.stopped_at or 'an unknown location'}."]
    if result.fault:
        f = result.fault
        lines.append(f"FAULT: {f.get('exception')}" + (f" at {f['faulting_function']}" if f.get("faulting_function") else "")
                     + (f" ({f['faulting_line']})" if f.get("faulting_line") else ""))
        for cause in f.get("causes", []):
            lines.append(f"  - {cause}")
        if f.get("stacked"):
            lines.append("  stacked frame: " + ", ".join(f"{k}={v}" for k, v in f["stacked"].items()))
    if result.backtrace:
        lines.append("Backtrace:\n  " + "\n  ".join(result.backtrace))
    core = ["r0", "r1", "r2", "r3", "r12", "sp", "lr", "pc", "xpsr"]
    if result.registers:
        lines.append("Registers: " + ", ".join(f"{r}={result.registers[r]}" for r in core if r in result.registers))
    if result.locals and "No symbol table" not in result.locals:
        lines.append("Locals:\n  " + result.locals.replace("\n", "\n  "))
    for label, value in result.reads.items():
        lines.append(f"{label}:\n  " + (value or "(no value)").replace("\n", "\n  "))
    return "\n".join(lines)
