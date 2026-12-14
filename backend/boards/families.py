"""Chip-family profiles: what the checks, simulator and docs know per family.

Every board in the registry maps to one profile (by its ``family`` field,
then its MCU name, then its PlatformIO platform). A profile holds the facts
the deterministic checks need, so supporting a new family means adding data
here, not new code paths:

* clock limits (``max_cpu_hz``, APB limits for STM32, valid ESP32 CPU
  frequencies),
* how its pins are named in code (``pin_style``) and which pins are unsafe,
* where its register descriptions come from (``registers``: ``svd`` files
  from PlatformIO, or ``avr-header`` from avr-libc),
* how a debugger connects (``debugger``),
* which knowledge pack covers it (``pack``).

Simulation support is decided by ``services.simulation`` from the MCU name,
because it depends on which simulator models exist for the exact part.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MHZ = 1_000_000


@dataclass(frozen=True)
class FamilyProfile:
    key: str  # canonical family name, e.g. STM32F4, ESP32-S3, AVR-Mega
    title: str
    vendor: str
    core: str  # cortex-m3, xtensa-lx6, riscv, avr8, ...
    max_cpu_hz: int | None = None
    # STM32: bus limits (HAL clock tree check). Keys: apb1, apb2.
    bus_limits: dict[str, int] = field(default_factory=dict)
    # ESP32: the CPU frequencies setCpuFrequencyMhz accepts (MHz).
    cpu_mhz_choices: tuple[int, ...] = ()
    pin_style: str = "generic"  # stm32-hal | arduino-avr | esp32 | arduino | generic
    registers: str = ""  # svd | avr-header | ""
    debugger: str = ""  # openocd-swd | openocd-jtag | avr-debugwire | "" (none)
    pack: str = ""  # knowledge pack id
    hal_clock: str = ""  # f1 | pllmnp | pllmnr | "" : which HAL clock code to parse
    hsi_hz: int | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in self.__dict__.items()}


def _stm32(key: str, title: str, core: str, max_mhz: int, apb1: int | None, apb2: int | None,
           hal_clock: str, hsi_mhz: int = 16, svd: bool = True) -> FamilyProfile:
    limits = {}
    if apb1:
        limits["apb1"] = apb1 * MHZ
    if apb2:
        limits["apb2"] = apb2 * MHZ
    return FamilyProfile(
        key=key, title=title, vendor="ST", core=core, max_cpu_hz=max_mhz * MHZ, bus_limits=limits,
        pin_style="stm32-hal", registers="svd" if svd else "", debugger="openocd-swd",
        pack=key.lower(), hal_clock=hal_clock, hsi_hz=hsi_mhz * MHZ,
    )


# Datasheet maximums (the fastest part of each line; sub-lines are refined by
# _STM32_SUBLINES below).
PROFILES: dict[str, FamilyProfile] = {p.key: p for p in [
    _stm32("STM32F0", "STM32F0 (Cortex-M0)", "cortex-m0", 48, 48, None, "f1", 8),
    _stm32("STM32F1", "STM32F1 (Cortex-M3)", "cortex-m3", 72, 36, 72, "f1", 8),
    _stm32("STM32F2", "STM32F2 (Cortex-M3)", "cortex-m3", 120, 30, 60, "pllmnp"),
    _stm32("STM32F3", "STM32F3 (Cortex-M4F)", "cortex-m4", 72, 36, 72, "f1", 8),
    _stm32("STM32F4", "STM32F4 (Cortex-M4F)", "cortex-m4", 180, 45, 90, "pllmnp"),
    _stm32("STM32F7", "STM32F7 (Cortex-M7)", "cortex-m7", 216, 54, 108, "pllmnp"),
    _stm32("STM32G0", "STM32G0 (Cortex-M0+)", "cortex-m0plus", 64, 64, None, "pllmnr"),
    _stm32("STM32G4", "STM32G4 (Cortex-M4F)", "cortex-m4", 170, 170, 170, "pllmnr"),
    _stm32("STM32H7", "STM32H7 (Cortex-M7)", "cortex-m7", 550, None, None, ""),
    _stm32("STM32L0", "STM32L0 (Cortex-M0+)", "cortex-m0plus", 32, 32, 32, ""),
    _stm32("STM32L1", "STM32L1 (Cortex-M3)", "cortex-m3", 32, 32, 32, ""),
    _stm32("STM32L4", "STM32L4 (Cortex-M4F)", "cortex-m4", 120, 120, 120, "pllmnr"),
    _stm32("STM32L5", "STM32L5 (Cortex-M33)", "cortex-m33", 110, 110, 110, "pllmnr"),
    _stm32("STM32U5", "STM32U5 (Cortex-M33)", "cortex-m33", 160, 160, 160, ""),
    _stm32("STM32WB", "STM32WB (Cortex-M4F + M0+)", "cortex-m4", 64, 64, 64, ""),
    _stm32("STM32WL", "STM32WL (Cortex-M4 + M0+)", "cortex-m4", 48, 48, 48, ""),
    _stm32("STM32C0", "STM32C0 (Cortex-M0+)", "cortex-m0plus", 48, 48, None, ""),
    _stm32("STM32C5", "STM32C5 (Cortex-M33)", "cortex-m33", 144, 144, 144, ""),
    _stm32("STM32H5", "STM32H5 (Cortex-M33)", "cortex-m33", 250, 250, 250, ""),
    _stm32("STM32U0", "STM32U0 (Cortex-M0+)", "cortex-m0plus", 56, 56, None, ""),
    _stm32("STM32U3", "STM32U3 (Cortex-M33)", "cortex-m33", 96, 96, 96, ""),
    _stm32("STM32N6", "STM32N6 (Cortex-M55)", "cortex-m55", 800, None, None, ""),
    FamilyProfile("RA", "Renesas RA (other Cortex-M)", "Renesas", "cortex-m", None, pin_style="arduino",
                  registers="svd", debugger="openocd-swd", pack="ra"),
    FamilyProfile("RL78", "Renesas RL78 (16-bit)", "Renesas", "rl78", 32 * MHZ, pack="rl78"),
    FamilyProfile("RX", "Renesas RX (32-bit)", "Renesas", "rx", 240 * MHZ, pack="rx"),
    FamilyProfile("SITARA", "TI Sitara AM6x (application processor)", "TI", "cortex-a53", None, pack="sitara"),
    FamilyProfile("STM8", "STM8 (8-bit)", "ST", "stm8", 24 * MHZ, debugger="openocd-swim", pack="stm8"),
    FamilyProfile("ESP32", "ESP32 (Xtensa LX6, dual core)", "Espressif", "xtensa-lx6", 240 * MHZ,
                  cpu_mhz_choices=(240, 160, 80, 40, 20, 10), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32"),
    FamilyProfile("ESP32-S2", "ESP32-S2 (Xtensa LX7)", "Espressif", "xtensa-lx7", 240 * MHZ,
                  cpu_mhz_choices=(240, 160, 80, 40, 20, 10), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32-s2"),
    FamilyProfile("ESP32-S3", "ESP32-S3 (Xtensa LX7, dual core)", "Espressif", "xtensa-lx7", 240 * MHZ,
                  cpu_mhz_choices=(240, 160, 80, 40, 20, 10), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32-s3"),
    FamilyProfile("ESP32-C3", "ESP32-C3 (RISC-V)", "Espressif", "riscv", 160 * MHZ,
                  cpu_mhz_choices=(160, 80, 40, 20, 10), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32-c3"),
    FamilyProfile("ESP32-C6", "ESP32-C6 (RISC-V)", "Espressif", "riscv", 160 * MHZ,
                  cpu_mhz_choices=(160, 80, 40, 20, 10), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32-c6"),
    FamilyProfile("ESP32-C2", "ESP32-C2 (RISC-V)", "Espressif", "riscv", 120 * MHZ,
                  cpu_mhz_choices=(120, 80, 40, 26), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32-c2"),
    FamilyProfile("ESP32-H2", "ESP32-H2 (RISC-V)", "Espressif", "riscv", 96 * MHZ,
                  cpu_mhz_choices=(96, 64, 48, 32, 16), pin_style="esp32", registers="svd",
                  debugger="openocd-jtag", pack="esp32-h2"),
    FamilyProfile("ESP8266", "ESP8266 (Xtensa L106)", "Espressif", "xtensa-l106", 160 * MHZ,
                  cpu_mhz_choices=(160, 80), pin_style="arduino", pack="esp8266"),
    FamilyProfile("AVR-Mega", "AVR ATmega (8-bit)", "Microchip", "avr8", 20 * MHZ,
                  pin_style="arduino-avr", registers="avr-header", debugger="avr-debugwire", pack="avr-mega"),
    FamilyProfile("AVR-Tiny", "AVR ATtiny (8-bit)", "Microchip", "avr8", 20 * MHZ,
                  pin_style="arduino", registers="avr-header", debugger="avr-debugwire", pack="avr-tiny"),
    FamilyProfile("megaAVR-0", "megaAVR 0-series / AVR Dx (8-bit, UPDI)", "Microchip", "avr8", 24 * MHZ,
                  pin_style="arduino", registers="avr-header", debugger="avr-updi", pack="megaavr"),
    FamilyProfile("SAMD21", "SAM D21 (Cortex-M0+)", "Microchip", "cortex-m0plus", 48 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="samd21"),
    FamilyProfile("SAMD51", "SAM D51 (Cortex-M4F)", "Microchip", "cortex-m4", 120 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="samd51"),
    FamilyProfile("SAM", "SAM (other Cortex-M)", "Microchip", "cortex-m", None,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="sam"),
    FamilyProfile("PIC32", "PIC32 (MIPS)", "Microchip", "mips", 200 * MHZ, pin_style="arduino", pack="pic32"),
    FamilyProfile("PIC", "PIC 8/16-bit", "Microchip", "pic", 64 * MHZ, pack="pic"),
    FamilyProfile("NRF52", "nRF52 (Cortex-M4F)", "Nordic", "cortex-m4", 64 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="nrf52"),
    FamilyProfile("NRF51", "nRF51 (Cortex-M0)", "Nordic", "cortex-m0", 16 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="nrf51"),
    FamilyProfile("RP2040", "RP2040 (dual Cortex-M0+)", "Raspberry Pi", "cortex-m0plus", 133 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="rp2040"),
    FamilyProfile("RA4M1", "Renesas RA4M1 (Cortex-M4F)", "Renesas", "cortex-m4", 48 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="ra4m1"),
    FamilyProfile("RA6", "Renesas RA6 (Cortex-M4F/M33)", "Renesas", "cortex-m4", 200 * MHZ,
                  pin_style="arduino", registers="svd", debugger="openocd-swd", pack="ra6"),
    FamilyProfile("MSP430", "TI MSP430 (16-bit)", "TI", "msp430", 25 * MHZ, pin_style="arduino", pack="msp430"),
    FamilyProfile("MSP432", "TI MSP432 (Cortex-M4F)", "TI", "cortex-m4", 48 * MHZ, pin_style="arduino",
                  registers="svd", debugger="openocd-swd", pack="msp432"),
    FamilyProfile("MSPM0", "TI MSPM0 (Cortex-M0+)", "TI", "cortex-m0plus", 80 * MHZ, registers="svd",
                  debugger="openocd-swd", pack="mspm0"),
    FamilyProfile("TIVA", "TI Tiva C / TM4C (Cortex-M4F)", "TI", "cortex-m4", 120 * MHZ, pin_style="arduino",
                  registers="svd", debugger="openocd-swd", pack="tiva"),
    FamilyProfile("C2000", "TI C2000 (C28x DSP)", "TI", "c28x", 200 * MHZ, pack="c2000"),
    FamilyProfile("TEENSY", "Teensy (NXP Kinetis / i.MX RT)", "NXP", "cortex-m", 600 * MHZ,
                  pin_style="arduino", registers="svd", pack="teensy"),
    FamilyProfile("IMXRT", "NXP i.MX RT (Cortex-M7)", "NXP", "cortex-m7", 600 * MHZ, registers="svd",
                  debugger="openocd-swd", pack="imxrt"),
    FamilyProfile("KINETIS", "NXP Kinetis (Cortex-M)", "NXP", "cortex-m4", 180 * MHZ, registers="svd",
                  debugger="openocd-swd", pack="kinetis"),
    FamilyProfile("XMC", "Infineon XMC (Cortex-M)", "Infineon", "cortex-m", 144 * MHZ, pin_style="arduino",
                  registers="svd", debugger="openocd-swd", pack="xmc"),
    FamilyProfile("LIBRETINY", "LibreTiny Wi-Fi SoCs (Beken, Realtek, ...)", "various", "cortex-m", None,
                  pin_style="arduino", pack="libretiny"),
    FamilyProfile("CUBECELL", "Heltec CubeCell (ASR650x, Cortex-M0+)", "ASR", "cortex-m0plus", 48 * MHZ,
                  pin_style="arduino", pack="cubecell"),
    FamilyProfile("LOGICROM", "Logicrom (MediaTek / RDA cellular)", "various", "arm", None, pack="logicrom"),
    FamilyProfile("K210", "Kendryte K210 (dual RISC-V)", "Canaan", "riscv64", 400 * MHZ, pin_style="arduino",
                  pack="k210"),
    FamilyProfile("LGT8F", "LGT8F328P (AVR-compatible)", "LogicGreen", "avr8", 32 * MHZ, pin_style="arduino-avr",
                  pack="lgt8f"),
    FamilyProfile("K1921VK", "K1921VK (Cortex-M4F)", "NIIET", "cortex-m4", 100 * MHZ, registers="svd", pack="k1921vk"),
    FamilyProfile("ARC32", "Intel Curie (ARC)", "Intel", "arc", 32 * MHZ, pin_style="arduino", pack="arc32"),
    FamilyProfile("GENERIC", "Other microcontroller", "", "", None),
]}

# Board ``family`` field (normalised: upper case, letters and digits) -> profile key.
_FAMILY_ALIASES = {
    "AVRMEGA": "AVR-Mega", "AVR": "AVR-Mega", "AVRTINY": "AVR-Tiny", "ATTINY": "AVR-Tiny",
    "ATMELMEGAAVR": "megaAVR-0", "AVRDA": "megaAVR-0",
    "ESP32S2": "ESP32-S2", "ESP32S3": "ESP32-S3", "ESP32C3": "ESP32-C3", "ESP32C6": "ESP32-C6",
    "ESP32C2": "ESP32-C2", "ESP32H2": "ESP32-H2",
    "SAMD": "SAMD21", "SAMD21": "SAMD21", "SAMD51": "SAMD51", "SAME": "SAM", "SAM": "SAM",
    "NORDICNRF52": "NRF52", "NRF52": "NRF52", "NORDICNRF51": "NRF51", "NRF51": "NRF51",
    "MICROCHIPPIC32": "PIC32", "PIC32": "PIC32", "PIC16": "PIC", "PIC18": "PIC", "PIC24DSPIC": "PIC",
    "RASPBERRYPI": "RP2040", "RP2040": "RP2040", "RA4M1": "RA4M1", "RA6": "RA6",
    "TIMSP430": "MSP430", "MSP430": "MSP430", "TIMSP432": "MSP432", "MSPM0": "MSPM0",
    "TITIVA": "TIVA", "TM4C": "TIVA", "C2000": "C2000", "TEENSY": "TEENSY",
    "INFINEONXMC": "XMC", "HELTECCUBECELL": "CUBECELL", "KENDRYTE210": "K210",
    "STSTM8": "STM8", "INTELARC32": "ARC32",
}
_PLATFORM_FAMILY = {
    "atmelavr": "AVR-Mega", "atmelmegaavr": "megaAVR-0", "espressif32": "ESP32", "espressif8266": "ESP8266",
    "nordicnrf52": "NRF52", "nordicnrf51": "NRF51", "microchippic32": "PIC32", "timsp430": "MSP430",
    "teensy": "TEENSY", "infineonxmc": "XMC", "lgt8f": "LGT8F", "ststm8": "STM8", "kendryte210": "K210",
    "raspberrypi": "RP2040", "titiva": "TIVA", "timsp432": "MSP432", "libretiny": "LIBRETINY",
    "logicrom": "LOGICROM", "heltec-cubecell": "CUBECELL", "k1921vk": "K1921VK", "intel_arc32": "ARC32",
    "renesas-ra": "RA4M1", "atmelsam": "SAMD21",
}
# MCU name patterns, most specific first.
_MCU_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^STM32(F0|F1|F2|F3|F4|F7|G0|G4|H5|H7|L0|L1|L4|L5|U0|U3|U5|WB|WL|C0|C5|N6)"), "STM32{0}"),
    (re.compile(r"^R7FA[02378]"), "RA"),
    (re.compile(r"^R7F1"), "RL78"),
    (re.compile(r"^R5F5"), "RX"),
    (re.compile(r"^AM6"), "SITARA"),
    (re.compile(r"^STM8"), "STM8"),
    (re.compile(r"^ESP32-?(S2|S3|C2|C3|C6|H2)"), "ESP32-{0}"),
    (re.compile(r"^ESP32"), "ESP32"),
    (re.compile(r"^ESP8266|^ESP8285"), "ESP8266"),
    (re.compile(r"^ATMEGA(80|160|320|480)[89]$"), "megaAVR-0"),  # ATmega4809, 3208, 1609, 808 (0-series)
    (re.compile(r"^ATMEGA|^AT90"), "AVR-Mega"),
    (re.compile(r"^ATTINY"), "AVR-Tiny"),
    (re.compile(r"^AVR\d+D[ABDU]"), "megaAVR-0"),
    (re.compile(r"^(AT)?SAMD21|^SAMD2"), "SAMD21"),
    (re.compile(r"^(AT)?SAMD5|^(AT)?SAME5"), "SAMD51"),
    (re.compile(r"^(AT)?SAM"), "SAM"),
    (re.compile(r"^NRF52"), "NRF52"),
    (re.compile(r"^NRF51"), "NRF51"),
    (re.compile(r"^RP2040|^RP2350"), "RP2040"),
    (re.compile(r"^R7FA4M1"), "RA4M1"),
    (re.compile(r"^R7FA6"), "RA6"),
    (re.compile(r"^MSP430"), "MSP430"),
    (re.compile(r"^MSP432"), "MSP432"),
    (re.compile(r"^MSPM0"), "MSPM0"),
    (re.compile(r"^TM4C|^LM4F"), "TIVA"),
    (re.compile(r"^MIMXRT|^IMXRT"), "IMXRT"),
    (re.compile(r"^MK\d"), "KINETIS"),
    (re.compile(r"^XMC"), "XMC"),
    (re.compile(r"^PIC32"), "PIC32"),
    (re.compile(r"^PIC|^DSPIC"), "PIC"),
    (re.compile(r"^LGT8F"), "LGT8F"),
    (re.compile(r"^K210"), "K210"),
]

# STM32 sub-lines with lower limits than their family's fastest part.
# (MCU prefix, max SYSCLK MHz, max APB1 MHz, max APB2 MHz) — from each datasheet.
_STM32_SUBLINES: list[tuple[str, int, int, int]] = [
    ("STM32F401", 84, 42, 84), ("STM32F410", 100, 50, 100), ("STM32F411", 100, 50, 100),
    ("STM32F412", 100, 50, 100), ("STM32F413", 100, 50, 100), ("STM32F423", 100, 50, 100),
    ("STM32F405", 168, 42, 84), ("STM32F407", 168, 42, 84), ("STM32F415", 168, 42, 84),
    ("STM32F417", 168, 42, 84),
    ("STM32L4R", 120, 120, 120), ("STM32L4S", 120, 120, 120), ("STM32L4P", 120, 120, 120),
    ("STM32L4Q", 120, 120, 120), ("STM32L4", 80, 80, 80),
    ("STM32H72", 550, 0, 0), ("STM32H73", 550, 0, 0), ("STM32H7", 480, 0, 0),
]


def _norm(text: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def family_key(family: str | None = "", mcu: str | None = "", platform: str | None = "") -> str:
    """Profile key for a board's family field, MCU name and PlatformIO platform."""
    mcu_up = re.sub(r"[^A-Z0-9-]", "", (mcu or "").upper())
    for pattern, key in _MCU_PATTERNS:
        match = pattern.match(mcu_up)
        if match:
            return key.format(*match.groups()) if match.groups() else key
    fam = _norm(family)
    if fam in _FAMILY_ALIASES:
        return _FAMILY_ALIASES[fam]
    for key in PROFILES:
        if _norm(key) == fam:
            return key
    if (platform or "").lower() in _PLATFORM_FAMILY:
        return _PLATFORM_FAMILY[(platform or "").lower()]
    return "GENERIC"


def _board_fields(board: Any) -> dict[str, Any]:
    if board is None:
        return {}
    if isinstance(board, dict):
        return board
    if hasattr(board, "model_dump"):
        return board.model_dump()
    return dict(getattr(board, "__dict__", {}))


def profile_for(board: Any = None, *, mcu: str = "", family: str = "", platform: str = "") -> FamilyProfile:
    """The profile for a board record (dict or model) or for loose fields.

    STM32 sub-lines get their own clock limits (an STM32F401 is not an
    STM32F429).
    """
    fields = _board_fields(board)
    mcu = mcu or str(fields.get("mcu") or "")
    family = family or str(fields.get("family") or "")
    platform = platform or str(fields.get("pio_platform") or fields.get("platform") or "")
    profile = PROFILES[family_key(family, mcu, platform)]
    part = _norm(mcu)
    for prefix, sysclk, apb1, apb2 in _STM32_SUBLINES:
        if part.startswith(prefix):
            limits = {k: v * MHZ for k, v in (("apb1", apb1), ("apb2", apb2)) if v}
            return FamilyProfile(**{**profile.__dict__, "max_cpu_hz": sysclk * MHZ, "bus_limits": limits})
    return profile
