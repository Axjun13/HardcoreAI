"""The simulators and rules added for all boards: the AVR simulator and its GDB
server, the generated Cortex-M platform, and the family pin rules.

AVR programs here are hand-assembled, and the part data is written out, so the
tests need neither avr-gcc nor avr-libc."""

from __future__ import annotations

import socket
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from services.sim import avr  # noqa: E402
from services.sim.avr_gdb import GdbServer  # noqa: E402


def _reg(address: int, size: int = 8, **bits: int) -> dict:
    return {"address": address, "size": size, "bits": bits}


def _part() -> avr.Part:
    """The ATmega328P registers the tests touch (data-space addresses)."""
    registers = {
        "PINB": _reg(0x23), "DDRB": _reg(0x24), "PORTB": _reg(0x25, PORTB5=5),
        "TIFR0": _reg(0x35, TOV0=0, OCF0A=1, OCF0B=2),
        "TCCR0A": _reg(0x44, WGM00=0, WGM01=1), "TCCR0B": _reg(0x45, CS00=0, WGM02=3),
        "TCNT0": _reg(0x46), "OCR0A": _reg(0x47), "OCR0B": _reg(0x48),
        "TIMSK0": _reg(0x6E, TOIE0=0, OCIE0A=1, OCIE0B=2),
        "UCSR0A": _reg(0xC0, U2X0=1, TXC0=6, UDRE0=5), "UCSR0B": _reg(0xC1, TXEN0=3, UDRIE0=5, TXCIE0=6),
        "UBRR0L": _reg(0xC4), "UBRR0H": _reg(0xC5), "UDR0": _reg(0xC6),
    }
    vectors = {"TIMER0_OVF_vect": 16, "USART_UDRE_vect": 19, "USART_TX_vect": 20}
    return avr.Part("ATMEGA328P", registers, vectors, 0x8000, 0x100, 0x8FF, 1024)


def _program(words: dict[int, int]) -> dict[int, bytes]:
    top = max(words) + 1
    blob = bytearray(b"\xff\xff" * top)
    for at, word in words.items():
        struct.pack_into("<H", blob, at * 2, word)
    return {0: bytes(blob)}


UART_OK = {  # print "OK" on USART0 with UDRE polling, then halt
    0: 0xE008, 1: 0x9300, 2: 0x00C1,          # ldi r16,0x08 ; sts UCSR0B,r16 (TXEN0)
    3: 0xE40F, 4: 0x9300, 5: 0x00C6,          # ldi r16,'O'  ; sts UDR0,r16
    6: 0x9110, 7: 0x00C0, 8: 0xFF15, 9: 0xCFFC,  # wait: lds r17,UCSR0A ; sbrs r17,5 ; rjmp wait
    10: 0xE40B, 11: 0x9300, 12: 0x00C6,       # ldi r16,'K'  ; sts UDR0,r16
    13: 0xCFFF,                               # rjmp .-2
}
TIMER_IRQ = {  # Timer0 overflow interrupt counts in r20
    0: 0xC027,                                # rjmp main (word 40)
    32: 0x9543, 33: 0x9518,                   # TIMER0_OVF (vector 16 x 2 words): inc r20 ; reti
    40: 0xE003, 41: 0xBD05,                   # main: ldi r16,3 ; out TCCR0B,r16 (clk/64)
    42: 0xE001, 43: 0x9300, 44: 0x006E,       # ldi r16,1 ; sts TIMSK0,r16 (TOIE0)
    45: 0x9478, 46: 0xCFFF,                   # sei ; rjmp .-2
}


def test_avr_uart_output_with_frame_timing():
    sim = avr.AvrSim(_part(), _program(UART_OK), {})
    assert sim.run(5000) == "time"
    assert bytes(sim.usarts[0].out) == b"OK"
    # UBRR0 = 0 at 16x: 160 cycles per frame, so 'K' could only follow after the first frame
    assert sim.cycles >= 160


def test_avr_timer0_overflow_interrupts():
    sim = avr.AvrSim(_part(), _program(TIMER_IRQ), {})
    sim.run(64 * 256 * 10 + 200)
    assert sim.data[20] == 10  # one overflow every 64 * 256 cycles


def test_avr_stack_overflow_is_reported():
    recurse = {0: 0xC000, 1: 0xDFFF}  # rjmp .+0 ; f: rcall f (calls itself forever)
    sim = avr.AvrSim(_part(), _program(recurse), {"__heap_start": (0x800200, 0)})
    assert sim.run(100_000) == "fault"
    assert "Stack overflow" in sim.fault


def test_avr_interrupt_without_handler_restarts():
    words = dict(TIMER_IRQ)
    words[32], words[33] = 0xC000 | ((0 - 33) & 0xFFF), 0xFFFF  # vector 16: jump to 0 (like __bad_interrupt)
    sim = avr.AvrSim(_part(), _program(words), {"__bad_interrupt": (64, 2)})
    sim.run(64 * 256 * 3)
    assert sim.resets and "TIMER0_OVF_vect" in sim.resets[0] and "no ISR" in sim.resets[0]


def test_demangle():
    assert avr.demangle("_ZN14HardwareSerial5writeEh+4") == "HardwareSerial::write+4"
    assert avr.demangle("_Z5depthh") == "depth"
    assert avr.demangle("micros+2") == "micros+2"


def _packet(sock: socket.socket, payload: str) -> str:
    data = payload.encode()
    sock.sendall(b"$" + data + b"#" + b"%02x" % (sum(data) & 0xFF))
    buffer = b""
    while b"#" not in buffer.lstrip(b"+") or len(buffer.split(b"#", 1)[1]) < 2:
        buffer += sock.recv(4096)
    body = buffer.lstrip(b"+")
    return body[body.index(b"$") + 1:body.index(b"#")].decode()


def test_avr_gdb_server_breakpoint_and_memory():
    sim = avr.AvrSim(_part(), _program(UART_OK), {})
    server = GdbServer(sim, max_cycles=100_000)
    port = server.start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            assert "PacketSize" in _packet(sock, "qSupported")
            assert _packet(sock, "Z0,14,2") == "OK"  # word 10 = byte 0x14: ldi r16,'K'
            assert _packet(sock, "c") == "S05"
            assert server.hit_breakpoint and sim.pc == 10
            regs = bytes.fromhex(_packet(sock, "g"))
            assert len(regs) == 39 and int.from_bytes(regs[35:39], "little") == 0x14
            assert regs[16] == ord("O")  # r16 still holds 'O'
            assert bytes.fromhex(_packet(sock, "m8000c1,1")) == b"\x08"  # UCSR0B = TXEN0
            assert _packet(sock, "k") == "OK"
    finally:
        server.stop()


# -- generic Cortex-M platform ------------------------------------------------------------------

def _elf(load: list[tuple[int, int, bytes]], initial_sp: int) -> bytes:
    """A 32-bit ARM ELF with PT_LOAD segments (paddr, vaddr, data)."""
    header_size, ph_size = 52, 32
    offset = header_size + ph_size * len(load)
    phdrs, blobs = b"", b""
    for paddr, vaddr, data in load:
        if not blobs:
            data = struct.pack("<I", initial_sp) + data[4:]
        phdrs += struct.pack("<8I", 1, offset + len(blobs), vaddr, paddr, len(data), len(data), 5, 4)
        blobs += data
    ident = b"\x7fELF" + bytes([1, 1, 1]) + bytes(9)
    header = ident + struct.pack("<HHIIIIIHHHHHH", 2, 40, 1, 0x08000009, header_size, 0, 0, header_size,
                                 ph_size, len(load), 40, 0, 0)
    return header + phdrs + blobs


def test_generic_arm_memory_from_elf(tmp_path):
    from services.sim import generic_arm

    elf = tmp_path / "fw.elf"
    elf.write_bytes(_elf([(0x08000000, 0x08000000, bytes(0x400)), (0x08000400, 0x20000000, bytes(0x40))],
                         initial_sp=0x20018000))
    layout = generic_arm.elf_layout(elf)
    assert layout["initial_sp"] == 0x20018000
    regions = generic_arm.memory_regions(layout)
    assert any(base <= 0x08000000 and base + size >= 0x08000440 for base, size in regions)  # flash + .data image
    assert any(base <= 0x20000000 and base + size >= 0x20018000 for base, size in regions)  # RAM up to the stack


def test_generic_arm_clock_stub_reports_ready_and_mirrors_sws():
    from services.sim import generic_arm

    stub = generic_arm._clock_stub("RCC", 0x40021000, [
        ("CR", 0x0, [("HSION", 8, 1), ("HSIRDY", 10, 1), ("PLLRDY", 25, 1)]),
        ("CFGR", 0x8, [("SW", 0, 2), ("SWS", 2, 2)]),
    ])
    assert "0x40021000" in stub
    assert str((1 << 10) | (1 << 25)) in stub  # HSIRDY + PLLRDY read as set
    assert "request.Offset == 8" in stub  # SWS follows SW


def test_generic_arm_backend(monkeypatch):
    from services import simulation as sim

    monkeypatch.setattr("boards.svd.find_svd", lambda mcu: Path("x.svd") if mcu.startswith("STM32L4") else None)
    assert sim.generic_arm_core("STM32L476RG").startswith("cortex-m4")
    assert sim.backend_for("STM32L476RG") == "renode-generic"
    assert sim.generic_arm_core("ESP32") == ""


# -- pin rules ---------------------------------------------------------------------------------

def _rules(family_mcu: str, code: str, board_id: str = "") -> list[str]:
    from boards.families import profile_for
    from services import pin_rules

    return [i["code"] for i in pin_rules.issues(code, profile_for(mcu=family_mcu), family_mcu, board_id)]


def test_pin_rules_esp8266():
    found = _rules("ESP8266", "#define LED D8\nvoid setup(){ pinMode(LED, OUTPUT); pinMode(7, OUTPUT);"
                              " analogRead(D5); attachInterrupt(digitalPinToInterrupt(16), f, RISING); }")
    assert {"strapping_pin", "flash_pin", "no_adc", "no_interrupt"} <= set(found)
    assert _rules("ESP8266", "void setup(){ pinMode(D1, OUTPUT); analogRead(A0); }") == []


def test_pin_rules_rp2040():
    found = _rules("RP2040", "void setup(){ pinMode(30, OUTPUT); analogRead(5); digitalWrite(24, 1); }", "pico")
    assert {"pin_not_on_chip", "no_adc", "board_internal_pin"} <= set(found)
    assert _rules("RP2040", "void setup(){ analogRead(26); pinMode(15, OUTPUT); }", "pico") == []


def test_pin_rules_avr_tiny_and_mega0(monkeypatch):
    from services import pin_rules

    monkeypatch.setattr(pin_rules, "classic_io_count", lambda mcu: 6)
    found = _rules("ATTINY85", "void setup(){ pinMode(6, OUTPUT); pinMode(5, INPUT); analogWrite(3, 1); }")
    assert {"pin_not_on_chip", "reset_pin", "no_pwm"} <= set(found)
    assert set(_rules("ATTINY1604", "void setup(){ pinMode(11, OUTPUT); pinMode(12, OUTPUT); }")) == \
        {"updi_pin", "pin_not_on_chip"}
    assert _rules("ATMEGA4809", "void setup(){ pinMode(22, OUTPUT); }", "nano_every") == ["pin_not_on_board"]


def test_pin_rules_samd_and_nrf52():
    found = _rules("SAMD21E18A", "void setup(){ Serial.begin(9600); } uint32_t a = PORT_PA24, b = PORT_PB08;")
    assert {"usb_pin", "pin_not_on_package"} <= set(found)
    assert _rules("SAMD21G18A", "uint32_t a = PORT_PB08;") == []
    assert set(_rules("NRF52832", "x(NRF_GPIO_PIN_MAP(1, 3)); y(NRF_GPIO_PIN_MAP(0, 9));")) == \
        {"pin_not_on_chip", "nfc_pin"}
    assert _rules("NRF52840", "x(NRF_GPIO_PIN_MAP(1, 3));") == []


# -- avr-libc header constants ---------------------------------------------------------------------

def test_avr_header_vectors_and_constants(tmp_path):
    from boards import avr_regs

    header = tmp_path / "iomtest.h"
    header.write_text(
        "#define TIMER0_OVF_vect _VECTOR(16)\n#define RAMSTART (0x100)\n#define RAMSIZE 2048\n"
        "#define RAMEND (RAMSTART + RAMSIZE - 1)  /* last */\n#define FLASHEND 0x7FFF\n#define E2END 0x3FF\n")
    parsed = avr_regs.parse_header(str(header))
    assert parsed["vectors"] == {"TIMER0_OVF_vect": 16}
    assert parsed["constants"]["RAMEND"] == 0x8FF and parsed["constants"]["FLASHEND"] == 0x7FFF


def test_avr_sim_result_mapping(monkeypatch, tmp_path):
    from services import simulation as sim

    elf = tmp_path / "fw.elf"
    elf.write_bytes(b"x")
    monkeypatch.setattr(sim, "backend_for", lambda mcu: "avr-sim")
    monkeypatch.setattr(avr, "run_elf", lambda *a, **k: avr.AvrRun(
        reason="time", uart={"usart0": "hi\n"}, cycles=8_000_000, seconds=1.0, pc_symbol="_Z4loopv+4",
        gpio=["PB5: 9 changes"], notes=["n"]))
    result = sim.run_firmware(elf, "ATMEGA328P", 1.0, cpu_hz=8_000_000)
    assert result.status == "passed" and result.pc_symbol == "loop+4" and "8 MHz" in result.detail
    text = sim.render_result(result)
    assert "Pin activity" in text and "PB5" in text
    monkeypatch.setattr(avr, "run_elf", lambda *a, **k: avr.AvrRun(
        reason="fault", uart={}, cycles=10, seconds=0.0, pc_symbol="", fault="Stack overflow: ...",
        fault_symbol="", resets=[]))
    assert sim.run_firmware(elf, "ATMEGA328P", 1.0).status == "failed"
