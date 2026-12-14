"""A GDB remote-protocol server for the AVR simulator.

``avr-gdb`` (in PlatformIO's toolchain-atmelavr) connects with ``target
remote``; the simulator then runs under GDB: breakpoints, single steps,
registers, memory. avr-gdb's address map: flash at 0, data (SRAM and
registers) at 0x800000, EEPROM at 0x810000. Register packet: r0-r31, SREG,
SP (2 bytes), PC (4 bytes, a byte address).

The server answers one connection, then stops. Memory reads return what is
stored without side effects (reading UDR through GDB does not take a byte).
"""

from __future__ import annotations

import socket
import threading


from services.sim.avr import SPH, SPL, SREG, AvrSim

DATA, EEPROM = 0x800000, 0x810000


def _checksum(payload: bytes) -> bytes:
    return b"%02x" % (sum(payload) & 0xFF)


class GdbServer:
    def __init__(self, sim: AvrSim, max_cycles: int, *, budget_cycles: int = 0, idle_timeout: float | None = 120) -> None:
        self.sim = sim
        self.max_cycles = max_cycles  # a continue that hits nothing stops here
        # Interactive sessions: each continue runs at most this many cycles
        # past the current one (a "pause" that comes on its own), and the
        # connection may sit idle while the user reads the code.
        self.budget_cycles = budget_cycles
        self.idle_timeout = idle_timeout
        self.hit_breakpoint = False
        self.timed_out = False
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.error = ""

    def start(self) -> int:
        self.thread.start()
        return self.port

    def stop(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=5)

    # -- protocol ------------------------------------------------------------------------------
    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(self.idle_timeout)
            buffer = b""
            try:
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    buffer += chunk
                    while True:
                        buffer = buffer.lstrip(b"+-\x03")
                        start = buffer.find(b"$")
                        end = buffer.find(b"#", start)
                        if start < 0 or end < 0 or len(buffer) < end + 3:
                            break
                        payload = buffer[start + 1:end]
                        buffer = buffer[end + 3:]
                        conn.sendall(b"+")
                        reply = self.handle(payload.decode("latin-1"))
                        if reply is None:  # kill / detach
                            conn.sendall(b"$OK#" + _checksum(b"OK"))
                            return
                        data = reply.encode("latin-1")
                        conn.sendall(b"$" + data + b"#" + _checksum(data))
            except (OSError, ValueError) as exc:
                self.error = str(exc)

    def handle(self, packet: str) -> str | None:  # noqa: C901 - one switch
        sim = self.sim
        if packet.startswith("qSupported"):
            return "PacketSize=1000;swbreak+;hwbreak+"
        if packet == "?":
            return "S05"
        if packet in ("qAttached",):
            return "1"
        if packet.startswith(("Hg", "Hc")) or packet.startswith("qSymbol") or packet.startswith("qRcmd"):
            return "OK"
        if packet == "g":
            return self._registers().hex()
        if packet.startswith("p"):
            n = int(packet[1:], 16)
            regs = self._registers()
            spans = {**{i: (i, 1) for i in range(32)}, 32: (32, 1), 33: (33, 2), 34: (35, 4)}
            if n not in spans:
                return "E01"
            at, size = spans[n]
            return regs[at:at + size].hex()
        if packet.startswith("P"):
            n_text, value = packet[1:].split("=")
            self._set_register(int(n_text, 16), bytes.fromhex(value))
            return "OK"
        if packet.startswith("G"):
            raw = bytes.fromhex(packet[1:])
            for i in range(32):
                sim.data[i] = raw[i]
            return "OK"
        if packet.startswith("m"):
            addr_text, length_text = packet[1:].split(",")
            return self._read(int(addr_text, 16), min(int(length_text, 16), 0x800)).hex()
        if packet.startswith("M"):
            head, value = packet[1:].split(":")
            addr_text, _length = head.split(",")
            self._write(int(addr_text, 16), bytes.fromhex(value))
            return "OK"
        if packet.startswith(("Z0", "Z1")):
            addr = int(packet.split(",")[1], 16)
            sim.breakpoints.add(addr // 2)
            return "OK"
        if packet.startswith(("z0", "z1")):
            sim.breakpoints.discard(int(packet.split(",")[1], 16) // 2)
            return "OK"
        if packet.startswith("c"):
            return self._continue()
        if packet.startswith("s"):
            sim.step()
            return "S05"
        if packet in ("k", "D") or packet.startswith("D;"):
            return None
        return ""  # unsupported: GDB falls back

    def _continue(self) -> str:
        sim = self.sim
        limit = sim.cycles + self.budget_cycles if self.budget_cycles else self.max_cycles
        reason = sim.run(limit)
        if reason == "breakpoint":
            self.hit_breakpoint = True
            return "S05"
        if reason == "fault":
            return "S0b"  # SIGSEGV: GDB shows where it stopped
        self.timed_out = True
        return "S05"

    # -- registers and memory --------------------------------------------------------------------
    def _registers(self) -> bytes:
        d = self.sim.data
        pc = self.sim.pc * 2
        return bytes(d[0:32]) + bytes([d[SREG], d[SPL], d[SPH]]) + pc.to_bytes(4, "little")

    def _set_register(self, n: int, value: bytes) -> None:
        d = self.sim.data
        if n < 32:
            d[n] = value[0]
        elif n == 32:
            d[SREG] = value[0]
        elif n == 33:
            d[SPL], d[SPH] = value[0], value[1] if len(value) > 1 else 0
        elif n == 34:
            self.sim.pc = int.from_bytes(value[:4], "little") // 2

    def _read(self, addr: int, length: int) -> bytes:
        sim = self.sim
        if addr >= EEPROM:
            start = addr - EEPROM
            return bytes(sim.eeprom[start:start + length])
        if addr >= DATA:
            start = addr - DATA
            for timer in sim.timers:  # show live counter values
                if timer.tcnt is not None and start <= timer.tcnt < start + length:
                    count = timer.read_count()
                    sim.data[timer.tcnt] = count & 0xFF
                    if timer.wide:
                        sim.data[timer.tcnt + 1] = count >> 8
            return bytes(sim.data[start:start + length])
        return bytes(sim.flash[addr:addr + length])

    def _write(self, addr: int, value: bytes) -> None:
        sim = self.sim
        if addr >= EEPROM:
            sim.eeprom[addr - EEPROM:addr - EEPROM + len(value)] = value
        elif addr >= DATA:
            sim.data[addr - DATA:addr - DATA + len(value)] = value
        else:
            sim.flash[addr:addr + len(value)] = value
            for word in range(addr // 2, (addr + len(value) + 1) // 2):
                if word < len(sim.decoded):
                    sim.decoded[word] = None


