"""An AVR simulator for classic AVR parts (ATmega, ATtiny, AT90), in Python.

QEMU has machines for three Arduino boards only, and it does not model the
8-bit timers, so Arduino's ``delay()`` and ``millis()`` never advance there.
This simulator takes every address and interrupt vector from the part's
avr-libc header (``boards.avr_regs``), so the same code runs any classic AVR
avr-libc knows:

* the whole AVR instruction set (cycle counts as in the datasheet),
* 8- and 16-bit timers (normal, CTC, fast and phase-correct PWM; overflow and
  compare interrupts) -- ``millis()``, ``delay()``, ``tone()`` and timer
  interrupts work,
* USARTs with real frame timing (UDRE/TXC, interrupts) -> serial output,
* ADC (returns mid-scale, 512), SPI (no device: reads 0xFF), TWI/I2C (no
  device: every address gets a NACK, so ``Wire`` returns an error instead of
  hanging), EEPROM, the watchdog (it resets the part), GPIO (pin changes are
  recorded),
* bug detection: stack overflow into static data, jump outside flash,
  unexpected restart (jump to 0), sleep with interrupts off, illegal opcodes.

Not modelled (reported when used): USB (Serial on ATmega32U4 boards is USB),
USI, the ATtiny85's Timer1, analog comparator, input from outside.

``AvrSim.run`` is also the target of the GDB server in ``avr_gdb``.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

SREG, SPL, SPH = 0x5F, 0x5D, 0x5E
RAMPZ, EIND = 0x5B, 0x5C
C_, Z_, N_, V_, S_, H_, T_, I_ = 1, 2, 4, 8, 16, 32, 64, 128
_PLAIN = re.compile(
    r"^(SREG|SPL|SPH|SP|GPIOR\d|MCUSR|MCUCR|MCUCSR|SMCR|PRR\d?|CLKPR|OSCCAL|RAMPZ|EIND|EICR[AB]|EIMSK|EIFR|"
    r"GIMSK|GIFR|PCICR|PCIFR|PCMSK\d?|DIDR\d|ACSR|ADCSRB|ADMUX|UBRR\w*|UCSR\d?C|TCCR\d[ABC]?|OCR\d\w*|ICR\d\w*|"
    r"TWBR|TWAR|TWAMR|ASSR|GTCCR|SPMCSR|SPMCR|CLKSEL\d|CLKSTA|PLLFRQ|RCCTRL|DWDR|OCDR|MONDR|"
    r"PORT\w|DDR\w|PIN\w|TCNT\d\w*|TIMSK\d?|TIFR\d?|UDR\d?|UCSR\d?[AB]|ADC[LHW]?|ADCSRA?|EEDR|EEAR\w*|EECR|"
    r"SPSR\d?|SPCR\d?|SPDR\d?|TWDR|TWSR|TWCR|WDTCSR|WDTCR|PLLCSR)$")


class AvrError(RuntimeError):
    pass


# -- ELF ------------------------------------------------------------------------------------

def load_elf(path: Path) -> tuple[dict[int, bytes], dict[str, tuple[int, int]]]:
    """({load address: bytes} for flash, {symbol: (address, size)})."""
    data = Path(path).read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 1:
        raise AvrError("Not a 32-bit ELF file.")
    if struct.unpack_from("<H", data, 18)[0] != 83:
        raise AvrError("The firmware is not AVR code.")
    phoff, shoff = struct.unpack_from("<II", data, 28)
    phentsize, phnum, shentsize, shnum = struct.unpack_from("<HHHH", data, 42)
    chunks: dict[int, bytes] = {}
    for i in range(phnum):
        p_type, p_offset, _vaddr, p_paddr, p_filesz, _memsz = struct.unpack_from("<6I", data, phoff + i * phentsize)
        if p_type == 1 and p_filesz and p_paddr < 0x800000:
            chunks[p_paddr] = data[p_offset:p_offset + p_filesz]
    symbols: dict[str, tuple[int, int]] = {}
    sections = [struct.unpack_from("<10I", data, shoff + i * shentsize) for i in range(shnum)]
    for sh in sections:
        if sh[1] == 2:  # SHT_SYMTAB
            strtab = sections[sh[6]]
            for off in range(sh[4], sh[4] + sh[5], 16):
                name_off, value, size, info, _other, _shndx = struct.unpack_from("<IIIBBH", data, off)
                if not name_off:
                    continue
                end = data.index(b"\0", strtab[4] + name_off)
                name = data[strtab[4] + name_off:end].decode("ascii", "replace")
                symbols.setdefault(name, (value, size if info & 0xF in (1, 2) else 0))
    return chunks, symbols


def demangle(symbol: str) -> str:
    """Readable form of an Itanium-mangled name: _ZN14HardwareSerial5writeEh+4 ->
    HardwareSerial::write+4, _Z5depthh -> depth. Plain C names pass through."""
    name, plus, offset = symbol.partition("+")
    if not name.startswith("_Z"):
        return symbol
    rest = name[3:] if name.startswith("_ZN") else name[2:]
    parts: list[str] = []
    while rest and rest[0].isdigit():
        digits = re.match(r"\d+", rest).group(0)  # type: ignore[union-attr]
        size = int(digits)
        parts.append(rest[len(digits):len(digits) + size])
        rest = rest[len(digits) + size:]
        if not name.startswith("_ZN"):
            break
    readable = "::".join(p for p in parts if p) or name
    return readable + (plus + offset if plus else "")


class Symbols:
    """Address -> function name for program addresses (byte addresses)."""

    def __init__(self, symbols: dict[str, tuple[int, int]]) -> None:
        self.funcs = sorted((addr, size, name) for name, (addr, size) in symbols.items()
                            if addr < 0x800000 and size and not name.startswith("."))

    def at(self, byte_addr: int) -> str:
        best = ""
        for addr, size, name in self.funcs:
            if addr <= byte_addr < addr + size:
                best = name if byte_addr == addr else f"{name}+{byte_addr - addr}"
        return best


# -- peripherals -------------------------------------------------------------------------------

@dataclass
class Part:
    """Addresses and vectors of one part, from its avr-libc header."""

    name: str
    registers: dict[str, dict[str, Any]]
    vectors: dict[str, int]
    flash_size: int
    ram_start: int
    ram_end: int
    eeprom_size: int

    def addr(self, name: str) -> int | None:
        reg = self.registers.get(name)
        return reg["address"] if reg else None

    def bit(self, register: str, name: str, default: int | None = None) -> int | None:
        reg = self.registers.get(register)
        if reg and name in reg["bits"]:
            return reg["bits"][name]
        for other in self.registers.values():  # some headers list bits under a sibling register
            if name in other["bits"]:
                return other["bits"][name]
        return default

    def vector(self, *names: str) -> int | None:
        for name in names:
            if name in self.vectors:
                return self.vectors[name]
        return None


def part_for(mcu: str) -> Part:
    from boards import avr_regs

    header = avr_regs.find_header(mcu)
    if header is None:
        raise AvrError(f"No avr-libc header for {mcu} (build an AVR project once so PlatformIO installs "
                       "toolchain-atmelavr).")
    parsed = avr_regs.parse_header(str(header))
    consts = parsed["constants"]
    if "FLASHEND" not in consts or "RAMEND" not in consts:
        raise AvrError(f"{header.name} has no FLASHEND/RAMEND.")
    if consts.get("RAMSTART", 0x100) >= 0x1000 or "USART0_TXDATAL" in parsed["registers"]:
        raise AvrError(f"{mcu} is an AVR with the newer (megaAVR-0 / AVR-Dx) peripherals, which this simulator "
                       "does not model.")
    return Part(mcu, parsed["registers"], parsed["vectors"], consts["FLASHEND"] + 1,
                consts.get("RAMSTART", 0x60), consts["RAMEND"], consts.get("E2END", -1) + 1)


_CS_TABLE = {0: 0, 1: 1, 2: 8, 3: 64, 4: 256, 5: 1024, 6: 0, 7: 0}
_CS_TABLE_ASYNC = {0: 0, 1: 1, 2: 8, 3: 32, 4: 64, 5: 128, 6: 256, 7: 1024}
# 16-bit WGM -> (TOP: int | 'ocra' | 'icr', phase correct)
_WGM16 = {0: (0xFFFF, False), 1: (0xFF, True), 2: (0x1FF, True), 3: (0x3FF, True), 4: ("ocra", False),
          5: (0xFF, False), 6: (0x1FF, False), 7: (0x3FF, False), 8: ("icr", True), 9: ("ocra", True),
          10: ("icr", True), 11: ("ocra", True), 12: ("icr", False), 13: (0xFFFF, False), 14: ("icr", False),
          15: ("ocra", False)}
_WGM8 = {0: (0xFF, False), 1: (0xFF, True), 2: ("ocra", False), 3: (0xFF, False), 4: (0xFF, False),
         5: ("ocra", True), 6: (0xFF, False), 7: ("ocra", False)}


class Timer:
    """One 8/16-bit timer counting up from the CPU clock through its prescaler.
    Phase-correct modes are counted as a period of 2*TOP (overflow at BOTTOM)."""

    def __init__(self, sim: "AvrSim", n: int, part: Part) -> None:
        self.sim, self.n = sim, n
        p = part
        self.wide = f"TCNT{n}H" in p.registers or p.registers.get(f"TCNT{n}", {}).get("size") == 16
        self.tccra, self.tccrb = p.addr(f"TCCR{n}A"), p.addr(f"TCCR{n}B")
        self.tcnt = p.addr(f"TCNT{n}") if p.addr(f"TCNT{n}") is not None else p.addr(f"TCNT{n}L")
        self.ocr = {c: (p.addr(f"OCR{n}{c}") if p.addr(f"OCR{n}{c}") is not None else p.addr(f"OCR{n}{c}L"))
                    for c in "ABC"}
        self.icr = p.addr(f"ICR{n}") if p.addr(f"ICR{n}") is not None else p.addr(f"ICR{n}L")
        self.timsk = p.addr(f"TIMSK{n}") if p.addr(f"TIMSK{n}") is not None else p.addr("TIMSK")
        self.tifr = p.addr(f"TIFR{n}") if p.addr(f"TIFR{n}") is not None else p.addr("TIFR")
        reg_msk = f"TIMSK{n}" if f"TIMSK{n}" in p.registers else "TIMSK"
        reg_flg = f"TIFR{n}" if f"TIFR{n}" in p.registers else "TIFR"
        self.bits = {
            "ovf": (p.bit(reg_msk, f"TOIE{n}"), p.bit(reg_flg, f"TOV{n}"),
                    p.vector(f"TIMER{n}_OVF_vect", f"TIM{n}_OVF_vect")),
        }
        for c in "ABC":
            if self.ocr[c] is not None:
                self.bits[c] = (p.bit(reg_msk, f"OCIE{n}{c}"), p.bit(reg_flg, f"OCF{n}{c}"),
                                p.vector(f"TIMER{n}_COMP{c}_vect", f"TIM{n}_COMP{c}_vect"))
        self.cs_table = _CS_TABLE_ASYNC if n == 2 and "ASSR" in p.registers else _CS_TABLE
        self.wgm_bits = [(self.tccra, p.bit(f"TCCR{n}A", f"WGM{n}0")), (self.tccra, p.bit(f"TCCR{n}A", f"WGM{n}1")),
                         (self.tccrb, p.bit(f"TCCR{n}B", f"WGM{n}2")), (self.tccrb, p.bit(f"TCCR{n}B", f"WGM{n}3"))]
        self.count = 0
        self.ctc = False
        self.base = 0  # cycle the count was last brought up to date
        self.latch = 0  # 16-bit TEMP register

    # configuration read from data memory
    def prescale(self) -> int:
        return self.cs_table.get(self.sim.data[self.tccrb] & 7, 0) if self.tccrb is not None else 0

    def _word(self, addr: int | None) -> int:
        if addr is None:
            return 0
        d = self.sim.data
        return d[addr] | (d[addr + 1] << 8) if self.wide else d[addr]

    def mode(self) -> tuple[int, bool]:
        wgm = 0
        for i, (reg, bit) in enumerate(self.wgm_bits):
            if reg is not None and bit is not None and self.sim.data[reg] >> bit & 1:
                wgm |= 1 << i
        top, phase = (_WGM16 if self.wide else _WGM8).get(wgm, (0xFFFF if self.wide else 0xFF, False))
        self.ctc = top in ("ocra", "icr") and not phase and wgm not in (7, 14, 15)
        if top == "ocra":
            top = self._word(self.ocr["A"])
        elif top == "icr":
            top = self._word(self.icr)
        return max(int(top), 1), phase

    def _flag(self, key: str) -> None:
        _mask, flag, _vector = self.bits.get(key, (None, None, None))
        if flag is not None and self.tifr is not None:
            self.sim.data[self.tifr] |= 1 << flag
            self.sim.irq_check = True

    def advance(self, now: int) -> None:
        prescale = self.prescale()
        if not prescale:
            self.base = now
            return
        ticks = (now - self.base) // prescale
        if ticks <= 0:
            return
        self.base += ticks * prescale
        top, phase = self.mode()
        period = 2 * top if phase else top + 1
        old = self.count
        new = old + ticks
        for c in "ABC":
            if self.ocr[c] is None:
                continue
            value = self._word(self.ocr[c])
            # the count equals value at some step in (old, new]?
            if value < period and (new - value) // period > (old - value) // period:
                self._flag(c)
        if new >= period and not self.ctc:
            self._flag("ovf")
        self.count = new % period

    def next_event(self) -> int | None:
        prescale = self.prescale()
        if not prescale:
            return None
        top, phase = self.mode()
        period = 2 * top if phase else top + 1
        targets = [period]
        for c in "ABC":
            if self.ocr[c] is not None:
                value = self._word(self.ocr[c])
                if self.count < value < period:
                    targets.append(value)
        return self.base + (min(targets) - self.count) * prescale

    def read_count(self) -> int:
        self.advance(self.sim.cycles)
        return self.count


class Usart:
    def __init__(self, sim: "AvrSim", suffix: str, part: Part) -> None:
        self.sim = sim
        p = part
        self.name = f"usart{suffix or '0'}"
        self.udr, self.ucsra, self.ucsrb = p.addr(f"UDR{suffix}"), p.addr(f"UCSR{suffix}A"), p.addr(f"UCSR{suffix}B")
        self.ubrrl = p.addr(f"UBRR{suffix}L") if p.addr(f"UBRR{suffix}L") is not None else p.addr(f"UBRR{suffix}")
        self.ubrrh = p.addr(f"UBRR{suffix}H")
        ra, rb = f"UCSR{suffix}A", f"UCSR{suffix}B"
        s = suffix
        self.UDRE = 1 << p.bit(ra, f"UDRE{s}", 5)
        self.TXC = 1 << p.bit(ra, f"TXC{s}", 6)
        self.U2X = 1 << p.bit(ra, f"U2X{s}", 1)
        self.TXEN = 1 << p.bit(rb, f"TXEN{s}", 3)
        self.UDRIE = 1 << p.bit(rb, f"UDRIE{s}", 5)
        self.TXCIE = 1 << p.bit(rb, f"TXCIE{s}", 6)
        # The only USART of a part is often named without its number (USART_UDRE_vect on an ATmega328P).
        alias = ["USART", "USART0", "UART", "UART0"] if s in ("", "0") else [f"USART{s}", f"UART{s}"]
        self.v_udre = p.vector(*[f"{a}_UDRE_vect" for a in alias])
        self.v_tx = p.vector(*[f"{a}_TX_vect" for a in alias])
        self.shift_until = 0  # cycle the byte in the shift register is out
        self.pending: int | None = None
        self.out = bytearray()

    def frame_cycles(self) -> int:
        d = self.sim.data
        ubrr = (d[self.ubrrl] if self.ubrrl is not None else 0) | (((d[self.ubrrh] & 0x0F) << 8) if self.ubrrh else 0)
        per_bit = (8 if d[self.ucsra] & self.U2X else 16) * (ubrr + 1)
        return 10 * per_bit

    def write_udr(self, value: int) -> None:
        d = self.sim.data
        if not d[self.ucsrb] & self.TXEN:
            return
        self.advance(self.sim.cycles)
        if self.sim.cycles >= self.shift_until and self.pending is None:
            self._start(value)
        else:
            self.pending = value
            d[self.ucsra] &= ~self.UDRE & 0xFF
        self.sim.reschedule()

    def _start(self, value: int) -> None:
        self.out.append(value)
        self.shift_until = max(self.sim.cycles, self.shift_until) + self.frame_cycles()
        self.sim.data[self.ucsra] = (self.sim.data[self.ucsra] | self.UDRE) & ~self.TXC & 0xFF

    def advance(self, now: int) -> None:
        d = self.sim.data
        while self.shift_until and now >= self.shift_until:
            if self.pending is not None:
                value, self.pending = self.pending, None
                start = self.shift_until
                self.out.append(value)
                self.shift_until = start + self.frame_cycles()
                d[self.ucsra] |= self.UDRE
                self.sim.irq_check = True
            else:
                self.shift_until = 0
                d[self.ucsra] |= self.TXC
                self.sim.irq_check = True

    def next_event(self) -> int | None:
        return self.shift_until or None


class AvrSim:
    def __init__(self, part: Part, chunks: dict[int, bytes], symbols: dict[str, tuple[int, int]],
                 cpu_hz: int = 16_000_000, adc_value: int = 512) -> None:
        self.part = part
        self.cpu_hz = cpu_hz
        self.flash = bytearray(b"\xff" * part.flash_size)
        for addr, blob in chunks.items():
            if addr + len(blob) > len(self.flash):
                raise AvrError(f"The firmware ({addr + len(blob)} bytes) does not fit {part.name}'s "
                               f"{len(self.flash)} bytes of flash.")
            self.flash[addr:addr + len(blob)] = blob
        self.words = len(self.flash) // 2
        self.pc22 = part.flash_size > 0x20000
        self.vec_words = 2 if part.flash_size > 0x2000 else 1
        self.data = bytearray(0x10000)
        self.eeprom = bytearray(b"\xff" * max(part.eeprom_size, 0))
        self.symbols = Symbols(symbols)
        heap = symbols.get("__heap_start") or symbols.get("__bss_end") or symbols.get("_end")
        self.stack_limit = (heap[0] & 0xFFFF) if heap else part.ram_start
        self.decoded: list[Callable[[], None] | None] = [None] * self.words
        bad = symbols.get("__bad_interrupt")
        self.bad_interrupt = bad[0] // 2 if bad else -1
        self._bad_irq_pending = False
        self.restarting = True
        self.pc = 0
        self.cycles = 0
        self.next_event = 1 << 62
        self.irq_check = False
        self.irq_hold = False
        self.last_vector = -1
        self.max_cycles = 1 << 62
        self.stop_reason = ""
        self.fault = ""
        self.fault_pc = -1
        self.resets: list[str] = []
        self.read_hooks: dict[int, Callable[[int], int]] = {}
        self.write_hooks: dict[int, Callable[[int, int], None]] = {}
        self.irq_sources: list[tuple[int, Callable[[], bool], Callable[[], None]]] = []
        self.accessed: dict[int, int] = {}
        self.gpio_changes: dict[str, int] = {}
        self.gpio_log: list[tuple[int, str, int]] = []
        self.i2c_nacks: dict[int, int] = {}
        self.notes: set[str] = set()
        self.adc_value = adc_value
        self.breakpoints: set[int] = set()
        self.writes = 0
        # Polling fast-forward: micros()/millis() entry points (word addresses)
        self.time_funcs = {symbols[n][0] // 2 for n in ("micros", "millis") if n in symbols and symbols[n][1]}
        self.poll = {"ret": -1, "cycle": 0, "start": 0, "writes": -1}
        self.loop: list[Any] = [-1, b"", -1, 0]  # target, registers, writes, cycle
        self.warped = 0
        self._setup_peripherals()
        self.reset(initial=True)

    # -- memory --------------------------------------------------------------------------------
    def rd(self, addr: int) -> int:
        if 0x20 <= addr < 0x100:
            hook = self.read_hooks.get(addr)
            if hook is not None:
                return hook(addr) & 0xFF
            if addr not in self.plain:
                self.accessed[addr] = self.accessed.get(addr, 0) + 1
        return self.data[addr]

    def wr(self, addr: int, value: int) -> None:
        value &= 0xFF
        if addr >= 0x60 or addr < 0x5D:  # not SP/SREG: the program changed something
            self.writes += 1
        if 0x20 <= addr < 0x100:
            hook = self.write_hooks.get(addr)
            if hook is not None:
                hook(addr, value)
                return
            if addr not in self.plain:
                self.accessed[addr] = self.accessed.get(addr, 0) + 1
        self.data[addr] = value

    def sp(self) -> int:
        return self.data[SPL] | (self.data[SPH] << 8)

    def set_sp(self, value: int) -> None:
        value &= 0xFFFF
        self.data[SPL] = value & 0xFF
        self.data[SPH] = value >> 8
        if value < self.stack_limit and not self.fault:
            self._stack_overflow(value)

    def _stack_overflow(self, sp: int) -> None:
        self.fault = (f"Stack overflow: the stack pointer reached 0x{sp:04X}, below the end of static data "
                      f"(0x{self.stack_limit:04X}), so the stack is overwriting global variables. Too much "
                      "recursion, large local arrays, or too little free RAM.")
        self.fault_pc = self.pc
        self.stop_reason = "fault"

    def push(self, value: int) -> None:
        sp = self.data[SPL] | (self.data[SPH] << 8)
        self.data[sp] = value & 0xFF
        sp = (sp - 1) & 0xFFFF
        self.data[SPL] = sp & 0xFF
        self.data[SPH] = sp >> 8
        if sp < self.stack_limit and not self.fault:
            self._stack_overflow(sp)

    def pop(self) -> int:
        sp = ((self.data[SPL] | (self.data[SPH] << 8)) + 1) & 0xFFFF
        self.data[SPL] = sp & 0xFF
        self.data[SPH] = sp >> 8
        return self.data[sp]

    def push_pc(self, pc: int) -> None:
        self.push(pc & 0xFF)
        self.push((pc >> 8) & 0xFF)
        if self.pc22:
            self.push((pc >> 16) & 0xFF)

    def pop_pc(self) -> int:
        pc = 0
        if self.pc22:
            pc = self.pop() << 16
        pc |= self.pop() << 8
        pc |= self.pop()
        return pc

    def reset(self, initial: bool = False, reason: str = "") -> None:
        if not initial:
            self.resets.append(reason)
        for addr in range(0x20, 0x100):
            self.data[addr] = 0
        self.set_sp(self.part.ram_end)
        self.pc = 0
        self.wdt_deadline = 0
        self.restarting = True
        for timer in self.timers:
            timer.count, timer.base = 0, self.cycles
        for usart in self.usarts:
            self.data[usart.ucsra] = usart.UDRE
            usart.shift_until, usart.pending = 0, None
        self.reschedule()

    # -- peripherals -----------------------------------------------------------------------------
    def _setup_peripherals(self) -> None:
        p = self.part
        self.timers: list[Timer] = []
        self.usarts: list[Usart] = []
        # SREG and SP are defined in avr/common.h, not in the part header
        self.plain = {reg["address"] for name, reg in p.registers.items() if _PLAIN.match(name)} | {SPL, SPH, SREG}
        self.w1_regs = {reg["address"] for name, reg in p.registers.items()
                        if re.match(r"^(PIN[A-L]|TIFR\d?|EIFR|GIFR|PCIFR)$", name)}
        for n in range(6):
            if p.addr(f"TCCR{n}B") is not None and (p.addr(f"TCNT{n}") is not None or p.addr(f"TCNT{n}L") is not None):
                self._add_timer(Timer(self, n, p))
        for suffix in ("", "0", "1", "2", "3"):
            if p.addr(f"UDR{suffix}") is not None and p.addr(f"UCSR{suffix}A") is not None:
                self._add_usart(Usart(self, suffix, p))
        self._add_gpio()
        self._add_adc()
        self._add_twi()
        self._add_spi()
        self._add_eeprom()
        self._add_watchdog()
        # SREG and SP writes
        self.write_hooks[SREG] = self._write_sreg
        self.write_hooks[SPL] = lambda a, v: self.set_sp((self.sp() & 0xFF00) | v)
        self.write_hooks[SPH] = lambda a, v: self.set_sp((self.sp() & 0x00FF) | (v << 8))
        pll = p.addr("PLLCSR")
        if pll is not None:  # 32U4/AT90USB: the PLL locks at once
            lock = p.bit("PLLCSR", "PLOCK", 0)
            self.read_hooks[pll] = lambda a: self.data[a] | ((1 << lock) if self.data[a] & 0x02 else 0)
        self.irq_sources.sort(key=lambda s: s[0])

    def _write_sreg(self, addr: int, value: int) -> None:
        self.data[SREG] = value
        if value & I_:
            self.irq_check = True

    def _irq(self, vector: int | None, pending: Callable[[], bool], clear: Callable[[], None]) -> None:
        if vector is not None:
            self.irq_sources.append((vector, pending, clear))

    def _add_timer(self, t: Timer) -> None:
        self.timers.append(t)
        d = self.data

        def write_cfg(addr: int, value: int) -> None:
            t.advance(self.cycles)
            d[addr] = value
            self.reschedule()

        for addr in (t.tccra, t.tccrb):
            if addr is not None:
                self.write_hooks[addr] = write_cfg
        for addr in [a for a in list(t.ocr.values()) + [t.icr] if a is not None]:
            if t.wide:
                def wr_lo(a: int, v: int, base: int = addr) -> None:
                    t.advance(self.cycles)
                    d[base] = v
                    d[base + 1] = t.latch
                    self.reschedule()

                def wr_hi(a: int, v: int) -> None:
                    t.latch = v
                self.write_hooks[addr], self.write_hooks[addr + 1] = wr_lo, wr_hi
            else:
                self.write_hooks[addr] = write_cfg
        if t.tcnt is not None:
            if t.wide:
                def rd_lo(a: int) -> int:
                    count = t.read_count()
                    t.latch = count >> 8
                    return count & 0xFF

                def wr_lo(a: int, v: int) -> None:
                    t.advance(self.cycles)
                    t.count = (t.latch << 8) | v
                    self.reschedule()

                def wr_hi(a: int, v: int) -> None:
                    t.latch = v
                self.read_hooks[t.tcnt] = rd_lo
                self.read_hooks[t.tcnt + 1] = lambda a: t.latch
                self.write_hooks[t.tcnt], self.write_hooks[t.tcnt + 1] = wr_lo, wr_hi
            else:
                def wr_cnt(a: int, v: int) -> None:
                    t.advance(self.cycles)
                    t.count = v
                    self.reschedule()
                self.read_hooks[t.tcnt] = lambda a: t.read_count()
                self.write_hooks[t.tcnt] = wr_cnt
        if t.tifr is not None:
            if t.tifr not in self.write_hooks:
                def wr_tifr(a: int, v: int) -> None:  # write 1 to clear
                    for timer in self.timers:
                        if timer.tifr == a:
                            timer.advance(self.cycles)
                    d[a] &= ~v & 0xFF
                self.write_hooks[t.tifr] = wr_tifr

                def rd_tifr(a: int) -> int:
                    for timer in self.timers:
                        if timer.tifr == a:
                            timer.advance(self.cycles)
                    return d[a]
                self.read_hooks[t.tifr] = rd_tifr
        if t.timsk is not None and t.timsk not in self.write_hooks:
            def wr_timsk(a: int, v: int) -> None:
                d[a] = v
                self.irq_check = True
            self.write_hooks[t.timsk] = wr_timsk
        for key, (mask, flag, vector) in t.bits.items():
            if mask is None or flag is None or t.timsk is None or t.tifr is None:
                continue
            m, f, msk, flg = 1 << mask, 1 << flag, t.timsk, t.tifr

            def pending(m: int = m, f: int = f, msk: int = msk, flg: int = flg) -> bool:
                return bool(d[msk] & m and d[flg] & f)

            def clear(f: int = f, flg: int = flg) -> None:
                d[flg] &= ~f & 0xFF
            self._irq(vector, pending, clear)

    def _add_usart(self, u: Usart) -> None:
        self.usarts.append(u)
        d = self.data
        d[u.ucsra] = u.UDRE
        self.write_hooks[u.udr] = lambda a, v: u.write_udr(v)
        self.read_hooks[u.udr] = lambda a: 0

        def rd_a(a: int) -> int:
            u.advance(self.cycles)
            return d[a]

        def wr_a(a: int, v: int) -> None:  # TXC: write 1 to clear; UDRE read-only
            u.advance(self.cycles)
            keep = d[a] & u.UDRE
            txc = d[a] & u.TXC and not v & u.TXC
            d[a] = (v & ~(u.UDRE | u.TXC) & 0xFF) | keep | (u.TXC if txc else 0)

        def wr_b(a: int, v: int) -> None:
            d[a] = v
            self.irq_check = True
        self.read_hooks[u.ucsra], self.write_hooks[u.ucsra] = rd_a, wr_a
        self.write_hooks[u.ucsrb] = wr_b
        self._irq(u.v_udre, lambda: bool(d[u.ucsrb] & u.UDRIE and d[u.ucsra] & u.UDRE), lambda: None)

        def clear_txc() -> None:
            d[u.ucsra] &= ~u.TXC & 0xFF
        self._irq(u.v_tx, lambda: bool(d[u.ucsrb] & u.TXCIE and d[u.ucsra] & u.TXC), clear_txc)

    def _add_gpio(self) -> None:
        d = self.data
        for letter in "ABCDEFGHJKL":
            port, ddr, pin = (self.part.addr(f"PORT{letter}"), self.part.addr(f"DDR{letter}"),
                              self.part.addr(f"PIN{letter}"))
            if port is None or ddr is None:
                continue

            def record(old: int, new: int, letter: str = letter, ddr: int = ddr) -> None:
                changed = (old ^ new) & d[ddr]
                for bit in range(8):
                    if changed >> bit & 1:
                        key = f"P{letter}{bit}"
                        self.gpio_changes[key] = self.gpio_changes.get(key, 0) + 1
                        if len(self.gpio_log) < 4000:
                            self.gpio_log.append((self.cycles, key, new >> bit & 1))

            def wr_port(a: int, v: int, record: Callable = record) -> None:
                record(d[a], v)
                d[a] = v
            self.write_hooks[port] = wr_port
            if pin is not None:
                def rd_pin(a: int, port: int = port, ddr: int = ddr) -> int:
                    # outputs read back what is driven; inputs read their pull-up (no outside input)
                    return d[port]

                def wr_pin(a: int, v: int, port: int = port, record: Callable = record) -> None:
                    new = d[port] ^ v  # writing 1 to PINx toggles PORTx
                    record(d[port], new)
                    d[port] = new
                self.read_hooks[pin], self.write_hooks[pin] = rd_pin, wr_pin

    def _add_adc(self) -> None:
        p, d = self.part, self.data
        adcsra, adcl, adch = p.addr("ADCSRA") or p.addr("ADCSR"), p.addr("ADCL"), p.addr("ADCH")
        if adcsra is None or adcl is None:
            return
        reg = "ADCSRA" if p.addr("ADCSRA") is not None else "ADCSR"
        adsc, adif, adie = 1 << p.bit(reg, "ADSC", 6), 1 << p.bit(reg, "ADIF", 4), 1 << p.bit(reg, "ADIE", 3)

        def wr(a: int, v: int) -> None:
            if v & adif:
                v &= ~adif
            else:
                v |= d[a] & adif
            if v & adsc:  # conversion finishes at once
                left = p.addr("ADMUX") is not None and d[p.addr("ADMUX")] & (1 << (p.bit("ADMUX", "ADLAR", 5) or 5))
                value = self.adc_value << 6 if left else self.adc_value
                d[adcl], d[adch] = value & 0xFF, (value >> 8) & 0xFF
                v = (v & ~adsc) | adif
                self.notes.add(f"analogRead/ADC returns {self.adc_value} (mid-scale): nothing is connected to the "
                               "inputs in simulation.")
            d[a] = v & 0xFF
            self.irq_check = True
        self.write_hooks[adcsra] = wr
        self._irq(p.vector("ADC_vect"), lambda: bool(d[adcsra] & adie and d[adcsra] & adif),
                  lambda: d.__setitem__(adcsra, d[adcsra] & ~adif & 0xFF))

    def _add_twi(self) -> None:
        p, d = self.part, self.data
        twcr, twsr, twdr = p.addr("TWCR"), p.addr("TWSR"), p.addr("TWDR")
        if twcr is None or twsr is None or twdr is None:
            return
        TWINT, TWSTA, TWSTO, TWEN, TWIE = (1 << p.bit("TWCR", n, b) for n, b in
                                           (("TWINT", 7), ("TWSTA", 5), ("TWSTO", 4), ("TWEN", 2), ("TWIE", 0)))
        state = {"status": 0xF8}

        def wr(a: int, v: int) -> None:
            if not v & TWEN:
                d[a] = v & ~TWINT & 0xFF
                return
            if v & TWINT:  # writing 1 clears TWINT and starts the action
                status = state["status"]
                if v & TWSTO:
                    d[a] = v & ~(TWINT | TWSTO) & 0xFF
                    state["status"] = 0xF8
                    d[twsr] = (d[twsr] & 3) | 0xF8
                    return
                if v & TWSTA:
                    new = 0x10 if status not in (0xF8, 0x00) else 0x08
                elif status in (0x08, 0x10):
                    address = d[twdr] >> 1
                    self.i2c_nacks[address] = self.i2c_nacks.get(address, 0) + 1
                    new = 0x48 if d[twdr] & 1 else 0x20  # SLA+R / SLA+W not acknowledged
                else:
                    new = 0x30
                state["status"] = new
                d[twsr] = (d[twsr] & 3) | new
                d[a] = v | TWINT
                self.irq_check = True
            else:
                d[a] = (v & ~TWINT) | (d[a] & TWINT)
        self.write_hooks[twcr] = wr
        self.write_hooks[twsr] = lambda a, v: d.__setitem__(a, (d[a] & 0xF8) | (v & 3))
        self._irq(p.vector("TWI_vect"), lambda: bool(d[twcr] & TWIE and d[twcr] & TWINT and d[twcr] & TWEN),
                  lambda: None)

    def _add_spi(self) -> None:
        p, d = self.part, self.data
        spcr, spsr, spdr = p.addr("SPCR") or p.addr("SPCR0"), p.addr("SPSR") or p.addr("SPSR0"), \
            p.addr("SPDR") or p.addr("SPDR0")
        if spcr is None or spsr is None or spdr is None:
            return
        spif = 1 << 7
        spie = 1 << 7

        def wr(a: int, v: int) -> None:
            d[spsr] |= spif
            self.irq_check = True
            self.notes.add("SPI: no device is attached in simulation; every byte read is 0xFF.")

        def rd(a: int) -> int:
            d[spsr] &= ~spif & 0xFF
            return 0xFF
        self.write_hooks[spdr], self.read_hooks[spdr] = wr, rd
        self._irq(p.vector("SPI_STC_vect"), lambda: bool(d[spcr] & spie and d[spsr] & spif),
                  lambda: d.__setitem__(spsr, d[spsr] & ~spif & 0xFF))

    def _add_eeprom(self) -> None:
        p, d = self.part, self.data
        eecr, eedr = p.addr("EECR"), p.addr("EEDR")
        eearl = p.addr("EEARL") if p.addr("EEARL") is not None else p.addr("EEAR")
        eearh = p.addr("EEARH")
        if eecr is None or eedr is None or eearl is None or not self.eeprom:
            return
        EERE = 1 << p.bit("EECR", "EERE", 0)
        EEPE = 1 << (p.bit("EECR", "EEPE") if p.bit("EECR", "EEPE") is not None else p.bit("EECR", "EEWE", 1))

        def addr() -> int:
            return ((d[eearl] | ((d[eearh] << 8) if eearh is not None else 0)) % len(self.eeprom))

        def wr(a: int, v: int) -> None:
            if v & EERE:
                d[eedr] = self.eeprom[addr()]
                v &= ~EERE
            if v & EEPE:
                self.eeprom[addr()] = d[eedr]
                v &= ~EEPE
            d[a] = v & 0xFF
        self.write_hooks[eecr] = wr

    def _add_watchdog(self) -> None:
        p, d = self.part, self.data
        name = "WDTCSR" if p.addr("WDTCSR") is not None else "WDTCR"
        wdt = p.addr(name)
        if wdt is None:
            return
        WDE, WDIE = 1 << p.bit(name, "WDE", 3), 1 << p.bit(name, "WDIE", 6)
        wdp = [p.bit(name, f"WDP{i}", i if i < 3 else 5) for i in range(4)]
        self.wdt_addr, self.wdt_deadline = wdt, 0

        def timeout() -> int:
            value = d[wdt]
            n = sum(1 << i for i, b in enumerate(wdp) if b is not None and value >> b & 1)
            return int(self.cpu_hz * 0.016 * (1 << min(n, 9)))

        def wr(a: int, v: int) -> None:
            d[a] = v
            self.wdt_timeout = timeout
            self.wdt_deadline = self.cycles + timeout() if v & (WDE | WDIE) else 0
            self.reschedule()
        self.write_hooks[wdt] = wr
        self.wdt_timeout = timeout
        self.wdt_flags = (WDE, WDIE)

    def watchdog_reset(self) -> None:  # WDR
        if getattr(self, "wdt_deadline", 0):
            self.wdt_deadline = self.cycles + self.wdt_timeout()
            self.reschedule()

    # -- scheduling and interrupts ---------------------------------------------------------------
    def reschedule(self) -> None:
        events = [t.next_event() for t in self.timers] + [u.next_event() for u in self.usarts]
        if getattr(self, "wdt_deadline", 0):
            events.append(self.wdt_deadline)
        events = [e for e in events if e is not None]
        self.next_event = max(min(events), self.cycles + 1) if events else 1 << 62

    def tick(self) -> None:
        now = self.cycles
        for t in self.timers:
            t.advance(now)
        for u in self.usarts:
            u.advance(now)
        if getattr(self, "wdt_deadline", 0) and now >= self.wdt_deadline:
            wde, wdie = self.wdt_flags
            if self.data[self.wdt_addr] & wdie:
                self.notes.add("The watchdog interrupt fired.")
                self.wdt_deadline = 0
            else:
                self.wdt_deadline = 0
                self.reset(reason=f"watchdog timeout at {self.cycles / self.cpu_hz:.3f} s")
        self.irq_check = True
        self.reschedule()

    def service_irq(self) -> bool:
        for vector, pending, clear in self.irq_sources:
            if pending():
                clear()
                self.push_pc(self.pc)
                self.data[SREG] &= ~I_ & 0xFF
                self.pc = vector * self.vec_words
                self.last_vector = vector
                self.cycles += 5 if self.pc22 else 4
                return True
        self.irq_check = False
        return False

    # -- run -------------------------------------------------------------------------------------
    def run(self, max_cycles: int, stop_on_break: bool = True) -> str:
        """Run until *max_cycles*, a breakpoint or a fault. Returns the reason."""
        dec = self.decoded
        data = self.data
        breakpoints = self.breakpoints
        self.max_cycles = max_cycles
        first = True
        while self.cycles < max_cycles:
            pc = self.pc
            if breakpoints and pc in breakpoints and not first and stop_on_break:
                return "breakpoint"
            first = False
            if pc >= self.words:
                self._fault_outside(pc)
                return "fault"
            op = dec[pc]
            if op is None:
                op = self.decode(pc)
            op()
            if self.cycles >= self.next_event:
                self.tick()
            if self.irq_check and data[SREG] & I_:
                if self.irq_hold:
                    self.irq_hold = False  # one instruction runs after SEI/RETI first
                else:
                    self.service_irq()
            if self.stop_reason:
                reason, self.stop_reason = self.stop_reason, ""
                return reason
        return "time"

    def step(self) -> str:
        """Execute one instruction (or enter one interrupt)."""
        return self.run(self.cycles + 1, stop_on_break=False)

    def _fault_outside(self, pc: int) -> None:
        self.fault = (f"The program counter left the flash (word 0x{pc:X}): a bad function pointer or a corrupted "
                      "return address on the stack.")
        self.fault_pc = pc

    # -- decoder ---------------------------------------------------------------------------------
    def fetch(self, pc: int) -> int:
        i = (pc % self.words) * 2
        return self.flash[i] | (self.flash[i + 1] << 8)

    @staticmethod
    def two_words(op: int) -> bool:
        return (op & 0xFC0F) == 0x9000 or (op & 0xFE0C) == 0x940C

    def decode(self, pc: int) -> Callable[[], None]:
        op = self.fetch(pc)
        fn = _decode(self, pc, op)
        target = _backward_target(pc, op)
        if target is not None:
            fn = self._watch_loop(fn, target)
        if pc in self.time_funcs:
            fn = self._watch_poll(fn)
        if pc == 0:
            fn = self._watch_restart(fn)
        elif pc == self.bad_interrupt:
            fn = self._watch_bad_interrupt(fn)
        self.decoded[pc] = fn
        return fn

    def _watch_loop(self, fn: Callable[[], None], target: int) -> Callable[[], None]:
        """A loop that comes back to its start with the same registers and no
        memory/IO writes made no progress: it can only be waiting for
        something an event changes (a timer or UART flag, a variable an ISR
        sets, millis()). Nothing it reads changes before the next timer/UART
        event, so jumping to just before that event is exact."""
        data = self.data
        loop = self.loop

        def looped() -> None:
            fn()
            if self.pc != target:
                return
            snap = bytes(data[0:32])
            now = self.cycles
            if loop[0] == target and loop[1] == snap and loop[2] == self.writes and now - loop[3] < 4000:
                end = min(self.next_event - 1, self.max_cycles)
                if end > now:
                    self.warped += end - now
                    self.cycles = end
            loop[0], loop[1], loop[2], loop[3] = target, snap, self.writes, self.cycles
        return looped

    def _watch_poll(self, fn: Callable[[], None]) -> Callable[[], None]:
        """micros()/millis() called again from the same place with no writes
        in between: the program is only waiting for time to pass (delay(),
        while (millis() - t < n)). Skip ahead -- at most 1/8 of the time
        already spent waiting, and never past the next timer/UART event, so
        interrupts still run on time and a wait overshoots by under 1/8."""
        poll = self.poll

        def timed() -> None:
            sp = self.sp()
            ret = (self.data[(sp + 1) & 0xFFFF] << 8) | self.data[(sp + 2) & 0xFFFF]
            now = self.cycles
            if ret == poll["ret"] and self.writes == poll["writes"] and now - poll["cycle"] < 4000:
                warp = min((now - poll["start"]) >> 3, self.next_event - now - 1, self.max_cycles - now - 1)
                if warp > 0:
                    self.cycles = now + warp
                    self.warped += warp
            else:
                poll["start"] = now
            poll["ret"], poll["cycle"], poll["writes"] = ret, self.cycles, self.writes
            fn()
        return timed

    def _watch_restart(self, fn: Callable[[], None]) -> Callable[[], None]:
        def at_zero() -> None:
            if self.restarting:
                self.restarting = False
            elif not self._bad_irq_pending:
                self.resets.append(f"jump to address 0 at {self.cycles / self.cpu_hz:.3f} s (a null function "
                                   "pointer or a corrupted return address; the program starts over without a "
                                   "real reset)")
            self._bad_irq_pending = False
            if len(self.resets) >= 20:
                self.stop_reason = "restart-loop"
            fn()
        return at_zero

    def _watch_bad_interrupt(self, fn: Callable[[], None]) -> Callable[[], None]:
        names = {num: name for name, num in self.part.vectors.items()}

        def bad() -> None:
            vector = self.last_vector
            self.resets.append(f"interrupt {names.get(vector, vector)} fired at {self.cycles / self.cpu_hz:.3f} s but "
                               "the firmware has no ISR for it; avr-libc's default handler restarts the program "
                               "(enable an interrupt only after defining its ISR)")
            self._bad_irq_pending = True
            fn()
        return bad


# -- instruction decoder ---------------------------------------------------------------------------

def _backward_target(pc: int, op: int) -> int | None:
    """Target of a backward RJMP or conditional branch (a loop), else None."""
    if (op & 0xF000) == 0xC000:
        k = op & 0xFFF
        if k & 0x800 and k != 0xFFF:  # rjmp .-2 is handled as a halt
            return pc + 1 + k - 0x1000
    elif (op & 0xF800) == 0xF000:
        k = (op >> 3) & 0x7F
        if k & 0x40:
            return pc + 1 + k - 0x80
    return None


def _decode(sim: AvrSim, pc: int, op: int) -> Callable[[], None]:  # noqa: C901 - one table
    d = sim.data
    nxt = pc + 1

    def flags(mask: int, value: int) -> None:
        d[SREG] = (d[SREG] & ~mask & 0xFF) | value

    def skip_len() -> int:
        return 2 if sim.two_words(sim.fetch(pc + 1)) else 1

    rd5 = (op >> 4) & 0x1F
    rr5 = (op & 0x0F) | ((op >> 5) & 0x10)
    rd4 = 16 + ((op >> 4) & 0x0F)
    k8 = ((op >> 4) & 0xF0) | (op & 0x0F)
    hi4 = op >> 12

    # ---- 0000 xxxx
    if op == 0:
        def nop() -> None:
            sim.pc = nxt
            sim.cycles += 1
        return nop
    if (op & 0xFF00) == 0x0100:  # MOVW
        dd, rr = ((op >> 4) & 0xF) * 2, (op & 0xF) * 2

        def movw() -> None:
            d[dd], d[dd + 1] = d[rr], d[rr + 1]
            sim.pc = nxt
            sim.cycles += 1
        return movw
    if (op & 0xFF00) == 0x0200 or (op & 0xFF00) == 0x0300 or (op & 0xFC00) == 0x9C00:
        return _mul(sim, op, pc)

    if hi4 in (0, 1, 2) and (op & 0xFC00) not in (0x0000,):
        kind = op & 0xFC00
        a_, b_ = rd5, rr5

        if kind == 0x0400 or kind == 0x0800 or kind == 0x1400 or kind == 0x1800:  # CPC SBC CP SUB
            carry_in = kind in (0x0400, 0x0800)
            store = kind in (0x0800, 0x1800)

            def sub() -> None:
                a, b = d[a_], d[b_]
                c = d[SREG] & 1 if carry_in else 0
                res = (a - b - c) & 0xFF
                h = ((~a & b) | (b & res) | (res & ~a)) >> 3 & 1
                v = ((a & ~b & ~res) | (~a & b & res)) >> 7 & 1
                cf = ((~a & b) | (b & res) | (res & ~a)) >> 7 & 1
                n = res >> 7
                z = (res == 0) and (not carry_in or d[SREG] & Z_)
                d[SREG] = (d[SREG] & 0xC0) | (h << 5) | ((n ^ v) << 4) | (v << 3) | (n << 2) | (2 if z else 0) | cf
                if store:
                    d[a_] = res
                sim.pc = nxt
                sim.cycles += 1
            return sub
        if kind in (0x0C00, 0x1C00):  # ADD ADC
            carry_in = kind == 0x1C00

            def add() -> None:
                a, b = d[a_], d[b_]
                total = a + b + (d[SREG] & 1 if carry_in else 0)
                res = total & 0xFF
                h = ((a & b) | (b & ~res) | (~res & a)) >> 3 & 1
                v = ((a & b & ~res) | (~a & ~b & res)) >> 7 & 1
                n = res >> 7
                d[SREG] = (d[SREG] & 0xC0) | (h << 5) | ((n ^ v) << 4) | (v << 3) | (n << 2) | \
                    (2 if res == 0 else 0) | (total >> 8)
                d[a_] = res
                sim.pc = nxt
                sim.cycles += 1
            return add
        if kind == 0x1000:  # CPSE
            def cpse() -> None:
                if d[a_] == d[b_]:
                    n = skip_len()
                    sim.pc = pc + 1 + n
                    sim.cycles += 1 + n
                else:
                    sim.pc = nxt
                    sim.cycles += 1
            return cpse
        if kind in (0x2000, 0x2400, 0x2800):  # AND EOR OR
            fn = {0x2000: lambda a, b: a & b, 0x2400: lambda a, b: a ^ b, 0x2800: lambda a, b: a | b}[kind]

            def logic() -> None:
                res = fn(d[a_], d[b_])
                d[a_] = res
                n = res >> 7
                d[SREG] = (d[SREG] & 0xE1) | (n << 4) | (n << 2) | (2 if res == 0 else 0)
                sim.pc = nxt
                sim.cycles += 1
            return logic
        if kind == 0x2C00:  # MOV
            def mov() -> None:
                d[a_] = d[b_]
                sim.pc = nxt
                sim.cycles += 1
            return mov

    if hi4 in (3, 4, 5):  # CPI SBCI SUBI
        carry_in, store = hi4 == 4, hi4 != 3
        a_, b = rd4, k8

        def subi() -> None:
            a = d[a_]
            c = d[SREG] & 1 if carry_in else 0
            res = (a - b - c) & 0xFF
            h = ((~a & b) | (b & res) | (res & ~a)) >> 3 & 1
            v = ((a & ~b & ~res) | (~a & b & res)) >> 7 & 1
            cf = ((~a & b) | (b & res) | (res & ~a)) >> 7 & 1
            n = res >> 7
            z = (res == 0) and (not carry_in or d[SREG] & Z_)
            d[SREG] = (d[SREG] & 0xC0) | (h << 5) | ((n ^ v) << 4) | (v << 3) | (n << 2) | (2 if z else 0) | cf
            if store:
                d[a_] = res
            sim.pc = nxt
            sim.cycles += 1
        return subi
    if hi4 in (6, 7):  # ORI ANDI
        a_, k, is_or = rd4, k8, hi4 == 6

        def logi() -> None:
            res = (d[a_] | k) if is_or else (d[a_] & k)
            d[a_] = res
            n = res >> 7
            d[SREG] = (d[SREG] & 0xE1) | (n << 4) | (n << 2) | (2 if res == 0 else 0)
            sim.pc = nxt
            sim.cycles += 1
        return logi
    if (op & 0xD000) == 0x8000:  # LDD/STD Y+q, Z+q (and LD/ST Y, Z)
        q = (op & 7) | ((op >> 7) & 0x18) | ((op >> 8) & 0x20)
        base = 28 if op & 8 else 30
        reg = rd5
        if op & 0x0200:
            def std() -> None:
                sim.wr(((d[base] | (d[base + 1] << 8)) + q) & 0xFFFF, d[reg])
                sim.pc = nxt
                sim.cycles += 2
            return std

        def ldd() -> None:
            d[reg] = sim.rd(((d[base] | (d[base + 1] << 8)) + q) & 0xFFFF)
            sim.pc = nxt
            sim.cycles += 2
        return ldd
    if (op & 0xFC00) == 0x9000:
        return _load_store(sim, op, pc)
    if (op & 0xFE00) == 0x9400 or (op & 0xFE00) == 0x9500:
        return _one_operand(sim, op, pc)
    if (op & 0xFE00) in (0x9600,):  # ADIW SBIW
        return _adiw(sim, op, pc)
    if (op & 0xFC00) == 0x9800:  # CBI SBIC SBI SBIS
        addr = ((op >> 3) & 0x1F) + 0x20
        bit = op & 7
        kind = (op >> 8) & 3
        if kind in (0, 2):
            def sbi() -> None:
                value = sim.rd(addr)
                sim.wr(addr, (value | (1 << bit)) if kind == 2 else (value & ~(1 << bit)))
                sim.pc = nxt
                sim.cycles += 2
            if addr in sim.w1_regs:  # PINx / interrupt flags: only the one bit is written
                def sbi_w1() -> None:
                    sim.wr(addr, (1 << bit) if kind == 2 else 0)
                    sim.pc = nxt
                    sim.cycles += 2
                return sbi_w1
            return sbi
        want = kind == 3

        def sbic() -> None:
            if bool(sim.rd(addr) >> bit & 1) == want:
                n = skip_len()
                sim.pc = pc + 1 + n
                sim.cycles += 1 + n
            else:
                sim.pc = nxt
                sim.cycles += 1
        return sbic
    if (op & 0xF800) == 0xB000:  # IN
        addr = (((op >> 5) & 0x30) | (op & 0xF)) + 0x20
        reg = rd5

        def in_() -> None:
            d[reg] = sim.rd(addr)
            sim.pc = nxt
            sim.cycles += 1
        return in_
    if (op & 0xF800) == 0xB800:  # OUT
        addr = (((op >> 5) & 0x30) | (op & 0xF)) + 0x20
        reg = rd5

        def out() -> None:
            sim.wr(addr, d[reg])
            sim.pc = nxt
            sim.cycles += 1
        return out
    if hi4 in (0xC, 0xD):  # RJMP RCALL
        k = op & 0xFFF
        if k & 0x800:
            k -= 0x1000
        target = (pc + 1 + k) % sim.words
        if hi4 == 0xC:
            if k == -1:
                def halt() -> None:  # rjmp .-2: the program stopped on purpose
                    sim.cycles += 2
                    target = min(sim.next_event - 1, sim.max_cycles)
                    if target > sim.cycles:
                        sim.cycles = target  # nothing changes until the next event
                return halt

            def rjmp() -> None:
                sim.pc = target
                sim.cycles += 2
            return rjmp

        def rcall() -> None:
            sim.push_pc(nxt)
            sim.pc = target
            sim.cycles += 4 if sim.pc22 else 3
        return rcall
    if hi4 == 0xE:  # LDI
        reg, k = rd4, k8

        def ldi() -> None:
            d[reg] = k
            sim.pc = nxt
            sim.cycles += 1
        return ldi
    if (op & 0xF800) == 0xF000:  # BRBS / BRBC
        bit = op & 7
        k = (op >> 3) & 0x7F
        if k & 0x40:
            k -= 0x80
        target = pc + 1 + k
        want = not (op & 0x0400)
        mask = 1 << bit

        def branch() -> None:
            if bool(d[SREG] & mask) == want:
                sim.pc = target
                sim.cycles += 2
            else:
                sim.pc = nxt
                sim.cycles += 1
        return branch
    if (op & 0xFC08) == 0xF800:  # BLD BST
        reg, bit = rd5, op & 7
        if op & 0x0200:
            def bst() -> None:
                d[SREG] = (d[SREG] & ~T_ & 0xFF) | (T_ if d[reg] >> bit & 1 else 0)
                sim.pc = nxt
                sim.cycles += 1
            return bst

        def bld() -> None:
            d[reg] = (d[reg] | (1 << bit)) if d[SREG] & T_ else (d[reg] & ~(1 << bit) & 0xFF)
            sim.pc = nxt
            sim.cycles += 1
        return bld
    if (op & 0xFC08) == 0xFC00:  # SBRC SBRS
        reg, bit, want = rd5, op & 7, bool(op & 0x0200)

        def sbrc() -> None:
            if bool(d[reg] >> bit & 1) == want:
                n = skip_len()
                sim.pc = pc + 1 + n
                sim.cycles += 1 + n
            else:
                sim.pc = nxt
                sim.cycles += 1
        return sbrc
    return _illegal(sim, op, pc)


def _illegal(sim: AvrSim, op: int, pc: int) -> Callable[[], None]:
    def illegal() -> None:
        sim.fault = f"Illegal instruction 0x{op:04X} at 0x{pc * 2:X}: the program ran into data or erased flash."
        sim.fault_pc = pc
        sim.stop_reason = "fault"
        sim.cycles += 1
    return illegal


def _mul(sim: AvrSim, op: int, pc: int) -> Callable[[], None]:
    d = sim.data
    nxt = pc + 1
    if (op & 0xFC00) == 0x9C00:  # MUL
        a_, b_ = (op >> 4) & 0x1F, (op & 0x0F) | ((op >> 5) & 0x10)
        sa = sb = False
        shift = 0
    elif (op & 0xFF00) == 0x0200:  # MULS
        a_, b_ = 16 + ((op >> 4) & 0xF), 16 + (op & 0xF)
        sa = sb = True
        shift = 0
    else:
        a_, b_ = 16 + ((op >> 4) & 7), 16 + (op & 7)
        kind = op & 0x88
        sa, sb, shift = {0x00: (True, False, 0), 0x08: (False, False, 1), 0x80: (True, True, 1),
                         0x88: (True, False, 1)}[kind]

    def mul() -> None:
        a, b = d[a_], d[b_]
        if sa and a & 0x80:
            a -= 0x100
        if sb and b & 0x80:
            b -= 0x100
        full = (a * b) & 0xFFFF
        res = (full << shift) & 0xFFFF
        d[0], d[1] = res & 0xFF, res >> 8
        d[SREG] = (d[SREG] & 0xFC) | (2 if res == 0 else 0) | (full >> 15 & 1)
        sim.pc = nxt
        sim.cycles += 2
    return mul


def _load_store(sim: AvrSim, op: int, pc: int) -> Callable[[], None]:
    d = sim.data
    nxt = pc + 1
    reg = (op >> 4) & 0x1F
    store = bool(op & 0x0200)
    low = op & 0xF
    if low == 0:  # LDS / STS (two words)
        k = sim.fetch(pc + 1)
        if store:
            def sts() -> None:
                sim.wr(k, d[reg])
                sim.pc = pc + 2
                sim.cycles += 2
            return sts

        def lds() -> None:
            d[reg] = sim.rd(k)
            sim.pc = pc + 2
            sim.cycles += 2
        return lds
    if low == 0xF:  # PUSH / POP
        if store:
            def push() -> None:
                sim.push(d[reg])
                sim.pc = nxt
                sim.cycles += 2
            return push

        def pop() -> None:
            d[reg] = sim.pop()
            sim.pc = nxt
            sim.cycles += 2
        return pop
    if not store and low in (4, 5, 6, 7):  # LPM Z / Z+ ; ELPM Z / Z+
        extended, post = low in (6, 7), low in (5, 7)

        def lpm() -> None:
            z = d[30] | (d[31] << 8) | ((d[RAMPZ] << 16) if extended else 0)
            d[reg] = sim.flash[z % len(sim.flash)]
            if post:
                z += 1
                d[30], d[31] = z & 0xFF, (z >> 8) & 0xFF
                if extended:
                    d[RAMPZ] = (z >> 16) & 0xFF
            sim.pc = nxt
            sim.cycles += 3
        return lpm
    pointer = {1: 30, 2: 30, 9: 28, 0xA: 28, 0xC: 26, 0xD: 26, 0xE: 26}.get(low)
    if pointer is None:
        if store and low in (4, 5, 6, 7):  # XCH LAS LAC LAT (XMEGA only)
            return _illegal(sim, op, pc)
        return _illegal(sim, op, pc)
    post = low in (1, 9, 0xD)
    pre = low in (2, 0xA, 0xE)

    def ldst() -> None:
        ptr = d[pointer] | (d[pointer + 1] << 8)
        if pre:
            ptr = (ptr - 1) & 0xFFFF
        if store:
            sim.wr(ptr, d[reg])
        else:
            d[reg] = sim.rd(ptr)
        if post:
            ptr = (ptr + 1) & 0xFFFF
        if pre or post:
            d[pointer], d[pointer + 1] = ptr & 0xFF, ptr >> 8
        sim.pc = nxt
        sim.cycles += 2
    return ldst


def _one_operand(sim: AvrSim, op: int, pc: int) -> Callable[[], None]:  # noqa: C901
    d = sim.data
    nxt = pc + 1
    reg = (op >> 4) & 0x1F
    low = op & 0xF
    if (op & 0xFE0C) == 0x940C:  # JMP / CALL
        k = ((((op >> 3) & 0x3E) | (op & 1)) << 16) | sim.fetch(pc + 1)
        if op & 2:
            def call() -> None:
                sim.push_pc(pc + 2)
                sim.pc = k
                sim.cycles += 5 if sim.pc22 else 4
            return call

        def jmp() -> None:
            sim.pc = k
            sim.cycles += 3
        return jmp
    if (op & 0xFF8F) == 0x9408:  # BSET
        mask = 1 << ((op >> 4) & 7)

        def bset() -> None:
            d[SREG] |= mask
            if mask == I_:
                sim.irq_check = True
                sim.irq_hold = True
            sim.pc = nxt
            sim.cycles += 1
        return bset
    if (op & 0xFF8F) == 0x9488:  # BCLR
        mask = 1 << ((op >> 4) & 7)

        def bclr() -> None:
            d[SREG] &= ~mask & 0xFF
            sim.pc = nxt
            sim.cycles += 1
        return bclr
    special = {0x9508: "ret", 0x9518: "reti", 0x9588: "sleep", 0x9598: "break", 0x95A8: "wdr",
               0x95C8: "lpm", 0x95D8: "elpm", 0x95E8: "spm", 0x95F8: "spm", 0x9409: "ijmp", 0x9419: "eijmp",
               0x9509: "icall", 0x9519: "eicall"}
    name = special.get(op)
    if name in ("ret", "reti"):
        is_reti = name == "reti"

        def ret() -> None:
            sim.pc = sim.pop_pc()
            if is_reti:
                d[SREG] |= I_
                sim.irq_check = True
                sim.irq_hold = True
            sim.cycles += 5 if sim.pc22 else 4
        return ret
    if name == "sleep":
        def sleep() -> None:
            sim.pc = nxt
            sim.cycles += 1
            if not d[SREG] & I_:
                sim.fault = ("SLEEP with interrupts disabled: nothing can wake the chip, so it stops here for good.")
                sim.fault_pc = pc
                sim.stop_reason = "fault"
            elif sim.next_event > sim.cycles:
                sim.cycles = min(sim.next_event, sim.max_cycles)  # sleep until the next event
        return sleep
    if name == "break":
        def brk() -> None:
            sim.pc = nxt
            sim.cycles += 1
            sim.stop_reason = "break"
        return brk
    if name == "wdr":
        def wdr() -> None:
            sim.watchdog_reset()
            sim.pc = nxt
            sim.cycles += 1
        return wdr
    if name in ("lpm", "elpm"):
        extended = name == "elpm"

        def lpm0() -> None:
            z = d[30] | (d[31] << 8) | ((d[RAMPZ] << 16) if extended else 0)
            d[0] = sim.flash[z % len(sim.flash)]
            sim.pc = nxt
            sim.cycles += 3
        return lpm0
    if name == "spm":
        def spm() -> None:
            sim.notes.add("The firmware writes its own flash (SPM); that is not simulated.")
            sim.pc = nxt
            sim.cycles += 4
        return spm
    if name in ("ijmp", "eijmp", "icall", "eicall"):
        extended, is_call = name.startswith("e"), name.endswith("call")

        def indirect() -> None:
            target = d[30] | (d[31] << 8) | ((d[EIND] << 16) if extended else 0)
            if is_call:
                sim.push_pc(nxt)
            sim.pc = target
            sim.cycles += (4 if sim.pc22 else 3) if is_call else 2
        return indirect
    if (op & 0xFF0F) == 0x940B:  # DES
        return _illegal(sim, op, pc)
    if low in (0, 1, 2, 3, 5, 6, 7, 0xA):
        def one() -> None:
            a = d[reg]
            sreg = d[SREG]
            if low == 0:  # COM
                res = (~a) & 0xFF
                n = res >> 7
                sreg = (sreg & 0xE0) | (n << 4) | (n << 2) | (2 if res == 0 else 0) | 1
            elif low == 1:  # NEG
                res = (-a) & 0xFF
                h = ((res | a) >> 3) & 1
                v = 1 if res == 0x80 else 0
                n = res >> 7
                sreg = (sreg & 0xC0) | (h << 5) | ((n ^ v) << 4) | (v << 3) | (n << 2) | \
                    (2 if res == 0 else 0) | (1 if res else 0)
            elif low == 2:  # SWAP
                res = ((a << 4) | (a >> 4)) & 0xFF
            elif low == 3 or low == 0xA:  # INC DEC
                res = (a + (1 if low == 3 else -1)) & 0xFF
                v = 1 if res == (0x80 if low == 3 else 0x7F) else 0
                n = res >> 7
                sreg = (sreg & 0xE1) | ((n ^ v) << 4) | (v << 3) | (n << 2) | (2 if res == 0 else 0)
            else:  # ASR LSR ROR
                c = a & 1
                if low == 5:
                    res = (a >> 1) | (a & 0x80)
                elif low == 6:
                    res = a >> 1
                else:
                    res = (a >> 1) | ((sreg & 1) << 7)
                n = res >> 7
                v = n ^ c
                sreg = (sreg & 0xE0) | ((n ^ v) << 4) | (v << 3) | (n << 2) | (2 if res == 0 else 0) | c
            d[reg] = res
            d[SREG] = sreg
            sim.pc = nxt
            sim.cycles += 1
        return one
    return _illegal(sim, op, pc)


def _adiw(sim: AvrSim, op: int, pc: int) -> Callable[[], None]:
    d = sim.data
    nxt = pc + 1
    reg = 24 + ((op >> 4) & 3) * 2
    k = ((op >> 2) & 0x30) | (op & 0xF)
    sub = bool(op & 0x0100)

    def adiw() -> None:
        value = d[reg] | (d[reg + 1] << 8)
        res = (value - k if sub else value + k) & 0xFFFF
        r15, h7 = res >> 15, value >> 15
        if sub:
            v, c = h7 & (r15 ^ 1), r15 & (h7 ^ 1)
        else:
            v, c = (h7 ^ 1) & r15, (r15 ^ 1) & h7
        d[SREG] = (d[SREG] & 0xE0) | ((r15 ^ v) << 4) | (v << 3) | (r15 << 2) | (2 if res == 0 else 0) | c
        d[reg], d[reg + 1] = res & 0xFF, res >> 8
        sim.pc = nxt
        sim.cycles += 2
    return adiw


# -- running a firmware -------------------------------------------------------------------------

@dataclass
class AvrRun:
    reason: str
    uart: dict[str, str]
    cycles: int
    seconds: float
    pc_symbol: str
    fault: str = ""
    fault_symbol: str = ""
    resets: list[str] = field(default_factory=list)
    gpio: list[str] = field(default_factory=list)
    unmodelled: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def gpio_summary(sim: AvrSim) -> list[str]:
    lines = []
    for pin, count in sorted(sim.gpio_changes.items(), key=lambda kv: -kv[1])[:8]:
        times = [c for c, key, _v in sim.gpio_log if key == pin]
        period = ""
        if len(times) >= 3:
            gaps = [b - a for a, b in zip(times, times[1:])]
            gaps.sort()
            period = f", about every {gaps[len(gaps) // 2] / sim.cpu_hz * 1000:.0f} ms"
        last = next((v for c, key, v in reversed(sim.gpio_log) if key == pin), None)
        lines.append(f"{pin}: {count} change{'s' if count != 1 else ''}{period}"
                     + (f", now {'HIGH' if last else 'LOW'}" if last is not None else ""))
    return lines


def unmodelled(sim: AvrSim) -> list[str]:
    names = {reg["address"]: name for name, reg in sim.part.registers.items()}
    out = []
    for addr, count in sorted(sim.accessed.items(), key=lambda kv: -kv[1])[:12]:
        out.append(f"{names.get(addr, f'0x{addr:02X}')} ({count} access{'es' if count > 1 else ''})")
    return out


def run_elf(elf: Path, mcu: str, seconds: float, cpu_hz: int = 16_000_000,
            max_wall: float = 120.0) -> AvrRun:
    import time

    chunks, symbols = load_elf(elf)
    sim = AvrSim(part_for(mcu), chunks, symbols, cpu_hz=cpu_hz)
    limit = int(seconds * cpu_hz)
    started = time.perf_counter()
    reason = "time"
    while sim.cycles < limit:
        # run in slices so a wall-clock limit can stop a slow run
        reason = sim.run(min(limit, sim.cycles + cpu_hz // 20))
        if reason != "time":
            break
        if time.perf_counter() - started > max_wall:
            reason = "wall"
            break
    if sim.fault and reason == "time":
        reason = "fault"
    uart = {u.name: u.out.decode("utf-8", "replace") for u in sim.usarts if u.out}
    fault_symbol = sim.symbols.at(sim.fault_pc * 2) if sim.fault_pc >= 0 else ""
    notes = sorted(sim.notes)
    if sim.i2c_nacks:
        notes.append("I2C: no device answered at " + ", ".join(f"0x{a:02X}" for a in sorted(sim.i2c_nacks))
                     + " (nothing is attached in simulation, so Wire reports an error there).")
    return AvrRun(
        reason=reason, uart=uart, cycles=sim.cycles, seconds=sim.cycles / cpu_hz,
        pc_symbol=sim.symbols.at(sim.pc * 2), fault=sim.fault, fault_symbol=fault_symbol,
        resets=sim.resets, gpio=gpio_summary(sim), unmodelled=unmodelled(sim), notes=notes,
    )
