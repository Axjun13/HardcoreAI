"""Per-family support: profiles, clock/pin checks, simulators, AVR registers,
packs, the code-block fix and cited Chat-tab answers."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from boards import avr_regs
from boards.families import PROFILES, family_key, profile_for
from services import simulation as sim
from services.config_checks import run_config_checks


# -- profiles -------------------------------------------------------------------------------------

def test_every_registry_board_has_a_family_profile():
    from boards.registry import registry

    boards = registry.all() if hasattr(registry, "all") else list(registry.list())
    assert len(boards) > 1000
    generic = [b.id for b in boards if profile_for(b).key == "GENERIC"]
    assert generic == []


@pytest.mark.parametrize("family, mcu, platform, key", [
    ("AVR-Mega", "ATMEGA328P", "atmelavr", "AVR-Mega"),
    ("ATMELMEGAAVR", "ATMEGA4809", "atmelmegaavr", "megaAVR-0"),
    ("", "ATMEGA8515", "", "AVR-Mega"),
    ("ESP32", "ESP32", "espressif32", "ESP32"),
    ("ESP32-S3", "ESP32S3", "espressif32", "ESP32-S3"),
    ("", "ESP32-PICO-D4", "", "ESP32"),
    ("NORDICNRF52", "NRF52840", "nordicnrf52", "NRF52"),
    ("STM32F4", "STM32F411CEU6", "ststm32", "STM32F4"),
    ("", "", "libretiny", "LIBRETINY"),
])
def test_family_key(family, mcu, platform, key):
    assert family_key(family, mcu, platform) == key


def test_stm32_sublines_have_their_own_limits():
    assert profile_for(mcu="STM32F411CEU6").max_cpu_hz == 100_000_000
    assert profile_for(mcu="STM32F407VGT6").bus_limits["apb1"] == 42_000_000
    assert profile_for(mcu="STM32F429ZIT6").max_cpu_hz == 180_000_000
    assert PROFILES["STM32F4"].max_cpu_hz == 180_000_000  # the family entry is unchanged


# -- clock, pin and serial checks ----------------------------------------------------------------

F4_CLOCK = """#define HSE_VALUE 25000000
void SystemClock_Config(void) {
  o.PLL.PLLState = RCC_PLL_ON; o.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  o.PLL.PLLM = 25; o.PLL.PLLN = 336; o.PLL.PLLP = RCC_PLLP_DIV2; HAL_RCC_OscConfig(&o);
  c.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK; c.AHBCLKDivider = RCC_SYSCLK_DIV1;
  c.APB1CLKDivider = RCC_HCLK_DIV4; c.APB2CLKDivider = RCC_HCLK_DIV2; HAL_RCC_ClockConfig(&c, FLASH_LATENCY_5);
}"""


def _check(code: str, **board):
    return run_config_checks({"src/main.c": {"content": code}}, board)


def test_f4_pll_clock_tree_against_the_exact_part():
    ok = _check(F4_CLOCK, mcu="STM32F407VGT6", family="STM32F4")
    assert ok["status"] == "passed" and any("SYSCLK 168 MHz" in c for c in ok["checked"])
    slow = _check(F4_CLOCK, mcu="STM32F411CEU6", family="STM32F4")
    assert [i["code"] for i in slow["issues"]] == ["sysclk_too_high"]
    assert "STM32F411CEU6 allows at most 100 MHz" in slow["issues"][0]["message"]


def test_g0_pll_r_and_unknown_hse_is_skipped():
    g0 = """void SystemClock_Config(void){ o.PLL.PLLState = RCC_PLL_ON; o.PLL.PLLSource = RCC_PLLSOURCE_HSI;
      o.PLL.PLLM = RCC_PLLM_DIV1; o.PLL.PLLN = 16; o.PLL.PLLR = RCC_PLLR_DIV2;
      c.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK; c.APB1CLKDivider = RCC_HCLK_DIV1; HAL_RCC_ClockConfig(&c, FLASH_LATENCY_2);}"""
    result = _check(g0, mcu="STM32G071RBT6", family="STM32G0")
    assert result["status"] == "failed" and "128 MHz" in result["issues"][0]["message"]
    no_hse = F4_CLOCK.replace("#define HSE_VALUE 25000000", "")
    assert not any(i["code"].endswith("too_high") for i in _check(no_hse, mcu="STM32F411CEU6")["issues"])


def test_avr_checks():
    code = """#define F_CPU 8000000UL
void setup(){ Serial.begin(9600); Serial1.begin(9600); pinMode(1, OUTPUT); analogWrite(7, 128);
  digitalWrite(25, HIGH); analogWrite(9, 10); }"""
    result = _check(code, mcu="ATMEGA328P", family="AVR-Mega", f_cpu_hz="16000000")
    codes = sorted(i["code"] for i in result["issues"])
    assert codes == ["f_cpu_mismatch", "missing_serial_port", "no_pwm", "pin_not_on_board", "serial_pin"]
    mega = _check("void setup(){ Serial3.begin(9600); analogWrite(44, 1); digitalWrite(60, HIGH); }",
                  mcu="ATMEGA2560", family="AVR-Mega")
    assert mega["issues"] == []


def test_esp32_checks():
    code = """#define LED 34
const int FLASHPIN = 7;
void setup(){ Serial2.begin(9600); pinMode(LED, OUTPUT); digitalWrite(FLASHPIN, HIGH); pinMode(12, OUTPUT);
  pinMode(LED_BUILTIN, OUTPUT); setCpuFrequencyMhz(200); }"""
    esp32 = sorted(i["code"] for i in _check(code, mcu="ESP32", family="ESP32")["issues"])
    assert esp32 == ["cpu_frequency", "flash_pin", "input_only_pin", "strapping_pin"]
    c3 = sorted(i["code"] for i in _check(code, mcu="ESP32C3", family="ESP32-C3")["issues"])
    assert c3 == ["cpu_frequency", "flash_pin", "missing_serial_port", "pin_not_on_chip"]
    good = "void setup(){ pinMode(2, OUTPUT); setCpuFrequencyMhz(80); Serial1.begin(9600); }"
    assert _check(good, mcu="ESP32S3", family="ESP32-S3")["status"] == "passed"


# -- simulators ------------------------------------------------------------------------------------

@pytest.mark.parametrize("mcu, backend", [
    ("STM32F103C8T6", "renode"), ("STM32F411CEU6", "renode"), ("STM32F072RB", "renode"),
    ("NRF52840", "renode"), ("SAMD21G18A", "renode"), ("R7FA4M1AB3CFM", "renode"),
    ("ATMEGA328P", "qemu-avr"), ("ATMEGA2560", "qemu-avr"),
    ("ESP32", "qemu-esp"), ("ESP32-PICO-D4", "qemu-esp"), ("ESP32S3", "qemu-esp"), ("ESP32-C3", "qemu-esp"),
    ("ESP32-S2", ""), ("ESP32-C6", ""), ("ATMEGA32U4", ""), ("STM32L476RG", ""),
])
def test_backend_for(mcu, backend, monkeypatch):
    # without avr-libc headers or SVD files installed: Renode/QEMU models only
    monkeypatch.setattr(sim, "avr_sim_part", lambda mcu: False)
    monkeypatch.setattr("boards.svd.find_svd", lambda mcu: None)
    assert sim.backend_for(mcu) == backend


@pytest.mark.parametrize("mcu, backend", [
    ("ATMEGA328P", "avr-sim"), ("ATMEGA32U4", "avr-sim"), ("STM32L476RG", "renode-generic"),
    ("STM32F103C8T6", "renode"), ("ESP32-S2", ""),
])
def test_backend_with_data_files(mcu, backend, monkeypatch):
    # with the AVR headers and SVD files: the built-in AVR simulator and the generated Cortex-M model
    monkeypatch.setattr(sim, "avr_sim_part", lambda mcu: mcu.startswith("ATMEGA"))
    monkeypatch.setattr("boards.svd.find_svd", lambda mcu: Path("part.svd"))
    assert sim.backend_for(mcu) == backend


def test_uarts_come_from_the_renode_model_file(tmp_path, monkeypatch):
    cpus = tmp_path / "platforms" / "cpus"
    cpus.mkdir(parents=True)
    (cpus / "base.repl").write_text("usart1: UART.STM32_UART @ sysbus 0x40011000\nnvic: IRQControllers.NVIC\n")
    (cpus / "stm32f4.repl").write_text('using "./base.repl"\nuart4: UART.STM32_UART @ sysbus 0x40004C00\n')
    exe = tmp_path / "renode.exe"
    exe.write_text("")
    monkeypatch.setenv("RENODE_BIN", str(exe))
    assert sim.platform_for("STM32F401CC")[2] == ["uart4", "usart1"]


def test_unsupported_part_names_the_simulated_families(monkeypatch):
    monkeypatch.setattr("boards.svd.find_svd", lambda mcu: None)
    reason = sim.availability("STM32L476RG")
    assert "no simulator model" in reason and "ATmega" in reason and "ESP32" in reason and "SVD" in reason


def test_sim_debugger_availability(monkeypatch):
    monkeypatch.setattr(sim, "availability", lambda mcu: "")
    monkeypatch.setattr(sim, "avr_sim_part", lambda mcu: mcu == "ATMEGA328P")
    assert sim.debug_availability("ATMEGA328P") == ""  # built-in AVR simulator + GDB server
    assert sim.debug_availability("STM32F103C8") == ""
    assert "without a debugger" in sim.debug_availability("ATMEGA2560")  # QEMU only
    monkeypatch.setattr(sim, "esp_gdb", lambda mcu: None)
    assert "ESP-IDF GDB" in sim.debug_availability("ESP32")


def test_esp_flash_image_layout(tmp_path):
    for name, size in (("bootloader.bin", 100), ("partitions.bin", 50), ("firmware.bin", 300)):
        (tmp_path / name).write_bytes(bytes([len(name)]) * size)
    elf = tmp_path / "firmware.elf"
    elf.write_bytes(b"x")
    image = sim.esp_flash_image(elf, 0x1000)
    assert len(image) == 4 * 1024 * 1024
    assert image[0] == 0xFF and image[0x1000] == len("bootloader.bin")
    assert image[0x8000] == len("partitions.bin") and image[0x10000] == len("firmware.bin")
    (tmp_path / "partitions.bin").unlink()
    with pytest.raises(FileNotFoundError):
        sim.esp_flash_image(elf, 0x0)


class _FakePopen:
    """Writes the guest's serial output to stdout (-serial stdio), then 'runs' until killed."""

    serial_text = ""
    debug_log = ""
    seen: list = []

    def __init__(self, cmd, **kwargs):
        _FakePopen.seen.append(cmd)
        assert cmd[cmd.index("-serial") + 1] == "stdio"
        kwargs["stdout"].write(_FakePopen.serial_text.encode())
        if "-D" in cmd:
            Path(cmd[cmd.index("-D") + 1]).write_text(_FakePopen.debug_log, encoding="utf-8")

    killed = False

    def wait(self, timeout=None):
        if not self.killed:
            raise subprocess.TimeoutExpired("qemu", timeout)

    def kill(self):
        self.killed = True


def test_qemu_avr_run(tmp_path, monkeypatch):
    exe = tmp_path / "qemu-system-avr.exe"
    exe.write_text("")
    monkeypatch.setenv("QEMU_AVR_BIN", str(exe))
    monkeypatch.setenv("SIM_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(sim.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(sim, "avr_sim_part", lambda mcu: False)  # the QEMU path (no avr-libc headers)
    _FakePopen.serial_text, _FakePopen.seen = "BOOT ok\ntick 0\n", []
    elf = tmp_path / "firmware.elf"
    elf.write_bytes(b"\x7fELF")
    _FakePopen.debug_log = ""
    result = sim.run_firmware(elf, "ATMEGA328P", 0.5)
    assert result.status == "passed" and result.uart == {"usart0": "BOOT ok\ntick 0\n"} and not result.limited
    cmd = _FakePopen.seen[0]
    assert cmd[cmd.index("-machine") + 1] == "uno" and cmd[cmd.index("-bios") + 1] == str(elf.resolve())
    # Timer0 is not modelled: delay() never returns, and the result says so.
    _FakePopen.debug_log = "avr-timer8: unimplemented device write (size 1, offset 0x0, value 0x02)\n"
    result = sim.run_firmware(elf, "ATMEGA328P", 0.5)
    assert result.limited and "delay() and millis()" in result.detail
    assert result.unmodelled == ["avr-timer8 (1 access)"]
    _FakePopen.debug_log = ""


def test_qemu_esp_panic_is_a_failure(tmp_path, monkeypatch):
    build = tmp_path / ".pio" / "build" / "esp32dev"
    build.mkdir(parents=True)
    for name in ("bootloader.bin", "partitions.bin", "firmware.bin"):
        (build / name).write_bytes(b"\x00" * 64)
    elf = build / "firmware.elf"
    elf.write_bytes(b"\x7fELF")
    exe = tmp_path / "qemu-system-xtensa.exe"
    exe.write_text("")
    monkeypatch.setenv("QEMU_ESP_XTENSA_BIN", str(exe))
    monkeypatch.setenv("SIM_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(sim, "_qemu_machines", lambda binary: {"esp32", "esp32s3"})
    monkeypatch.setattr(sim.subprocess, "Popen", _FakePopen)
    _FakePopen.serial_text = ("rst:0x1 (POWERON_RESET)\nhello\nGuru Meditation Error: Core  1 panic'ed (StoreProhibited)\n"
                              "PC      : 0x400d1234  PS      : 0x00060030\n")
    result = sim.run_firmware(elf, "ESP32", 1.0)
    assert result.status == "failed" and result.fault
    assert "StoreProhibited" in result.detail and result.pc_symbol == "0x400d1234"
    _FakePopen.serial_text = "rst:0x1 (POWERON_RESET)\nhello\n"
    assert sim.run_firmware(elf, "ESP32", 1.0).status == "passed"
    _FakePopen.serial_text = "E (54) boot: No bootable app partitions in the partition table\n"
    assert sim.run_firmware(elf, "ESP32", 1.0).status == "error"


def test_esp_machine_missing_from_qemu_build(monkeypatch, tmp_path):
    exe = tmp_path / "qemu-system-xtensa.exe"
    exe.write_text("")
    monkeypatch.setenv("QEMU_ESP_XTENSA_BIN", str(exe))
    monkeypatch.setattr(sim, "_qemu_machines", lambda binary: {"lx200", "kc705"})
    assert "has no esp32 machine" in sim.availability("ESP32")


# -- AVR registers -----------------------------------------------------------------------------------

@pytest.fixture
def avr_include(tmp_path, monkeypatch):
    avr = tmp_path / "include" / "avr"
    avr.mkdir(parents=True)
    (avr / "io.h").write_text(
        "#if defined (__AVR_ATmega328P__)\n#  include <avr/iom328p.h>\n"
        "#elif defined (__AVR_ATmega2560__)\n#  include <avr/iom2560.h>\n#endif\n")
    (avr / "iom328p.h").write_text(
        "#define PORTB _SFR_IO8(0x05)\n#define PORTB5 5\n"
        "#define UCSR0A _SFR_MEM8(0xC0)\n#define UDRE0 5\n#define TXC0 6\n")
    # Like avr-libc: the part header only includes a shared family header.
    (avr / "iom2560.h").write_text("#include <avr/iomxx0_1.h>\n")
    (avr / "iomxx0_1.h").write_text(
        "#define PORTB _SFR_IO8(0x05)\n#define UCSR0A _SFR_MEM8(0xC0)\n#define UDRE0 5\n"
        "#define UCSR1A _SFR_MEM8(0xC8)\n#define UDRE1 5\n")
    monkeypatch.setenv("AVR_INCLUDE_DIR", str(tmp_path / "include"))
    monkeypatch.setenv("SVD_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr("services.hardware.platformio_packages_dir", lambda: tmp_path / "none")
    avr_regs._io_map.cache_clear()
    avr_regs.parse_header.cache_clear()
    return tmp_path


def test_avr_register_lookup_and_check(avr_include):
    from boards import registers

    assert "data address 0x25 (I/O 0x05" in registers.lookup("ATmega328P", "PORTB")
    assert "bit 5 of UCSR0A" in registers.lookup("ATmega328P", "UDRE0")
    result = registers.check_code("ATmega328P", "UCSR1A |= (1 << UDRE1); PORTB |= _BV(PORTB5); // UCSR1A in a comment")
    assert result["status"] == "failed"
    assert sorted(i["code"] for i in result["issues"]) == ["unknown_bit", "unknown_register"]
    assert registers.check_code("ATmega2560", "UCSR1A |= 1;")["status"] == "passed"
    assert registers.source("ATmega328P") == "avr-libc iom328p.h"


def test_svd_check_skips_register_clusters():
    from boards import svd

    db = SimpleNamespace(peripherals=lambda: ["SERCOM0"], groups=lambda: set(), source="x.svd",
                         registers=lambda name: [("CTRLA", 0, 32, 0, "")])
    original = svd.register_db
    svd.register_db = lambda mcu: db
    try:
        assert svd.check_code("ATSAMD21G18A", "SERCOM0->USART.CTRLA.reg = 1;")["issues"] == []
        assert svd.check_code("ATSAMD21G18A", "SERCOM0->BAUD = 1;")["issues"][0]["code"] == "unknown_register"
    finally:
        svd.register_db = original


# -- packs ---------------------------------------------------------------------------------------------

def test_pack_recipes_serve_real_profiles():
    from rag.packs import pack_sources

    recipes = pack_sources()
    assert len(recipes) >= 25
    for recipe in recipes:
        assert recipe["id"] == recipe["id"].lower()
        for family in recipe["families"]:
            assert family_key(family=family) != "GENERIC", family
        for doc in recipe["documents"]:
            assert doc["url"].startswith("https://") and doc["filename"].endswith(".pdf")


def test_packs_match_boards_through_profiles(monkeypatch):
    from rag import packs

    installed = [{"id": "nrf52", "families": ["NRF52"], "compatible": True},
                 {"id": "avr-mega", "families": ["AVRMEGA"], "compatible": True}]
    monkeypatch.setattr(packs, "installed_packs", lambda root=None, embed_model=None: installed)
    assert [p["id"] for p in packs.packs_for(None, "NORDICNRF52")] == ["nrf52"]
    assert [p["id"] for p in packs.packs_for(None, "AVR-Mega")] == ["avr-mega"]
    assert packs.packs_for(None, "ESP32") == []


def test_manual_documents_are_never_downloaded(tmp_path, monkeypatch):
    from rag import packs

    recipe = {"id": "avr-mega", "documents": [{"filename": "a.pdf", "url": "https://example.invalid/a.pdf",
                                                "manual": True}]}
    files, problems = packs.fetch_documents(recipe, tmp_path)
    assert files == [] and "download https://example.invalid/a.pdf in a browser" in problems[0]
    (tmp_path / "avr-mega" / "a.pdf").write_bytes(b"%PDF-1.7 saved by the user")
    files, problems = packs.fetch_documents(recipe, tmp_path)
    assert files == [tmp_path / "avr-mega" / "a.pdf"] and problems == []


# -- code blocks without a CALL ---------------------------------------------------------------------------

def test_code_block_intent():
    from agent.parser import code_block_intent

    files = {"src/main.c": {"content": "int main(void) {\n  init();\n  while (1) { loop(); }\n}\n"}}
    tools = {"write_file", "build"}
    quote = "The loop is here:\n```c\nwhile (1) { loop(); }\n```\nIt runs forever."
    assert code_block_intent(quote, files, tools)[0] == "final"
    named = "Here is the new `src/main.c`:\n```c\nint main(void) {\n  setup();\n  for (;;) { step(); }\n}\n```"
    intent, path, block = code_block_intent(named, files, tools)
    assert (intent, path) == ("write", "src/main.c") and block.startswith("```c\n")
    commented = "```cpp\n// File: src/sensor.cpp\n#include <Arduino.h>\nvoid readSensor() { analogRead(A0); }\n```"
    assert code_block_intent(commented, files, tools)[:2] == ("write", "src/sensor.cpp")
    unnamed = "Try this:\n```c\nvoid f(void) { g(); h(); }\n```"
    assert code_block_intent(unnamed, files, tools)[0] == "nudge"
    snippet = "In `src/main.c` change:\n```c\nsetup();\n```"
    assert code_block_intent(snippet, files, tools)[0] == "nudge"  # too short to be the whole file


# -- cited answers in the Chat tab --------------------------------------------------------------------------

def test_research_chat_uses_cited_answers_for_datasheet_questions(monkeypatch):
    from api.routers import research
    from agent.workflows import question

    calls = []

    async def fake_workflow(**kwargs):
        calls.append(kwargs["problem"])
        return SimpleNamespace(final="USART1 TX is PA9 [S1].")

    monkeypatch.setattr(question, "run_question_workflow", fake_workflow)
    project = SimpleNamespace(board_id="bluepill_f103c8", name="p")
    payload = SimpleNamespace(idea="Which pins can USART1 TX use?", provider="gemini")

    answer = asyncio.run(research._cited_datasheet_answer(project, "p1", "u1", {}, payload, []))
    assert answer == "USART1 TX is PA9 [S1]." and calls == ["Which pins can USART1 TX use?"]
    design = SimpleNamespace(idea="Which temperature sensor should I use for a greenhouse?", provider="gemini")
    assert asyncio.run(research._cited_datasheet_answer(project, "p1", "u1", {}, design, [])) == ""
    no_board = SimpleNamespace(board_id=None, name="p")
    assert asyncio.run(research._cited_datasheet_answer(no_board, "p1", "u1", {}, payload, [])) == ""
