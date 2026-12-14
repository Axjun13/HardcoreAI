"""Phase 2: verification ledger, configuration checks, SVD, static analysis."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.verification import (
    VerificationLedger,
    confirm_hardware,
    guard_final_text,
    load_report,
    save_report,
)
from services.config_checks import f1_clock_tree, pins_in_code, run_config_checks
from services.static_analysis import parse_cppcheck


# -- ledger ----------------------------------------------------------------------


def test_levels_need_a_successful_build():
    ledger = VerificationLedger("run1", "7")
    assert ledger.verified_level() == ""
    ledger.set_files(["src/main.c"])
    assert ledger.verified_level() == "generated"
    assert "not compiled" in ledger.summary()
    # Static checks mean nothing without a build.
    ledger.record("static_checked", "passed")
    assert ledger.verified_level() == "generated"
    ledger.record("compiled", "passed")
    assert ledger.verified_level() == "static_checked"
    ledger.record("config_checked", "warnings")
    assert ledger.verified_level() == "config_checked"
    assert "Not tested on hardware" in ledger.summary()


def test_failed_build_and_stale_checks():
    ledger = VerificationLedger("run1", "7")
    ledger.set_files(["src/main.c"])
    ledger.record("compiled", "failed", "exit 1")
    assert "build failed" in ledger.summary()
    ledger.record("compiled", "passed")
    ledger.invalidate_after_edit()
    assert ledger.status("compiled") == "not_run"


def test_final_text_claims_are_corrected():
    ledger = VerificationLedger("run1", "7")
    ledger.set_files(["src/main.c"])
    text = guard_final_text("Done! The firmware has been tested and compiles successfully.", ledger)
    assert "**Correction:**" in text
    assert "not been tested on hardware" in text and "not been compiled" in text
    ledger.record("compiled", "passed")
    text = guard_final_text("It compiles successfully.", ledger)
    assert "Correction" not in text and "**Verification:**" in text
    # A run with no code changes is left alone.
    assert guard_final_text("SPI is a bus.", VerificationLedger()) == "SPI is a bus."


def test_only_the_user_confirms_hardware(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIFICATION_DIR", str(tmp_path))
    ledger = VerificationLedger("run-1", "42")
    ledger.set_files(["src/main.c"])
    ledger.record("compiled", "passed")
    save_report(ledger)
    report = confirm_hardware("42", "run-1", True, "LED blinks at 1 Hz")
    assert report["verified_level"] == "hardware_confirmed"
    assert load_report("42", "run-1")["checks"][-1]["detail"].startswith("Confirmed by the user")
    assert confirm_hardware("42", "missing", True) is None
    # Path tricks in the run id are stripped, never followed.
    assert load_report("42", "../../etc") is None
    assert load_report("42", "../..") is None


# -- configuration checks ------------------------------------------------------------

F1_GOOD = """
  osc.PLL.PLLState = RCC_PLL_ON; osc.PLL.PLLSource = RCC_PLLSOURCE_HSE; osc.PLL.PLLMUL = RCC_PLL_MUL9;
  HAL_RCC_OscConfig(&osc);
  clk.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK; clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
  clk.APB1CLKDivider = RCC_HCLK_DIV2; clk.APB2CLKDivider = RCC_HCLK_DIV1;
  HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_2);
"""


def test_f1_clock_tree():
    tree = f1_clock_tree(F1_GOOD)
    assert (tree["sysclk"], tree["apb1"], tree["apb2"], tree["flash_latency"]) == (72e6, 36e6, 72e6, 2)
    bad = F1_GOOD.replace("RCC_PLL_MUL9", "RCC_PLL_MUL16").replace("RCC_HCLK_DIV2", "RCC_HCLK_DIV1").replace(
        "FLASH_LATENCY_2", "FLASH_LATENCY_0")
    device = SimpleNamespace(model_dump=lambda: {"id": "bluepill_f103c8", "mcu": "STM32F103C8Tx", "family": "STM32F1"})
    result = run_config_checks({"src/main.c": {"content": bad}}, device)
    codes = {i["code"] for i in result["issues"]}
    assert result["status"] == "failed"
    assert {"sysclk_too_high", "apb1_too_high", "flash_latency"} <= codes


def test_pins_in_code_and_reserved_pins():
    code = """
      g.Pin = GPIO_PIN_13 | GPIO_PIN_14; g.Mode = GPIO_MODE_OUTPUT_PP;
      HAL_GPIO_Init(GPIOA, &g);
      HAL_GPIO_TogglePin(GPIOC, GPIO_PIN_13);
    """
    assert pins_in_code(code) == {"PA13", "PA14", "PC13"}
    from boards.registry import registry

    result = run_config_checks({"src/main.c": {"content": code}}, registry.get("bluepill_f103c8"))
    messages = " ".join(i["message"] for i in result["issues"])
    assert "PA13" in messages and "SWD" in messages
    assert result["status"] == "warnings"


def test_no_board_skips_checks():
    assert run_config_checks({}, None)["status"] == "skipped"


# -- SVD register database -------------------------------------------------------------


def _svd_available() -> bool:
    try:
        from boards.svd import find_svd

        return find_svd("STM32F103C8Tx") is not None
    except Exception:
        return False


@pytest.mark.skipif(not _svd_available(), reason="PlatformIO ststm32 SVD files not installed")
def test_svd_lookup_and_code_check(tmp_path, monkeypatch):
    monkeypatch.setenv("SVD_CACHE_DIR", str(tmp_path))
    from boards.svd import check_code, lookup, peripheral_instances

    assert "0x40013808" in lookup("STM32F103C8Tx", "USART1->BRR")
    assert "UE (bit 13)" in lookup("STM32F103C8Tx", "USART_CR1_UE")
    assert {"USART1", "SPI2", "I2C2"} <= peripheral_instances("STM32F103C8Tx")
    good = "RCC->APB2ENR |= RCC_APB2ENR_IOPCEN; RCC->CFGR |= RCC_CFGR_PLLMULL9; g.Mode = GPIO_MODE_OUTPUT_PP;"
    assert check_code("STM32F103C8Tx", good)["status"] == "passed"
    bad = check_code("STM32F103C8Tx", "USART1->BRRX = 1; x = USART_CR1_FOO;")
    assert bad["status"] == "failed"
    assert {i["code"] for i in bad["issues"]} == {"unknown_register", "unknown_bit"}


# -- static analysis ----------------------------------------------------------------------


def test_parse_cppcheck_output(tmp_path):
    out = (
        f"{tmp_path / 'src' / 'main.c'}\t4\terror\tarrayIndexOutOfBounds\tArray 'buf[4]' accessed at index 4\n"
        f"{tmp_path / 'src' / 'main.c'}\t9\tstyle\tvariableScope\tThe scope can be reduced\n"
        "nofile\t0\tinformation\tmissingInclude\tInclude not found\n"
    )
    issues = parse_cppcheck(out, tmp_path)
    assert [i["severity"] for i in issues] == ["error", "info"]
    assert issues[0]["file"] == "src/main.c" and issues[0]["line"] == 4


# -- end of run --------------------------------------------------------------------------------


def _toolbox(monkeypatch, success=True):
    from agent.tools import CodingToolbox
    from services import hardware

    tb = CodingToolbox(project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []},
                       files={"src/main.c": {"language": "c", "content": "int main(void){return 0;}"}},
                       project_id="55")
    tb.ledger.run_id = "run-55"
    builds = []
    monkeypatch.setattr(hardware, "prepare_shadow_workspace", lambda project_id, staged: Path("."))
    monkeypatch.setattr(hardware, "build_project", lambda project_id, workspace=None: builds.append(1) or SimpleNamespace(
        output="ok" if success else "src/main.c:1:1: error: boom", success=success,
        returncode=0 if success else 1, duration_s=0.1, firmware_path="fw.bin"))
    monkeypatch.setattr("services.static_analysis.run_cppcheck", lambda ws, paths, defines=None: {
        "status": "passed", "issues": [], "detail": "cppcheck on 1 file(s)."})
    return tb, builds


def test_run_end_compiles_changed_code_once(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIFICATION_DIR", str(tmp_path))
    from agent.parser import AgentTrace
    from agent.solver import finish_verification

    tb, builds = _toolbox(monkeypatch)
    tb.files["src/main.c"] = {"language": "c", "content": "int main(void){for(;;);}"}
    trace = AgentTrace(phase="coding", final="All done, fully tested firmware.")
    events = []

    async def on_event(e):
        events.append(e)

    data = asyncio.run(finish_verification(trace, tb, on_event))
    assert builds == [1]
    assert data["verified_level"] in {"compiled", "static_checked"}
    assert "**Correction:**" in trace.final
    assert events[-1]["type"] == "verification"
    assert load_report("55", "run-55")["files"] == ["src/main.c"]

    # Already built: no second build.
    asyncio.run(finish_verification(trace, tb, on_event))
    assert builds == [1]


def test_run_waiting_for_user_is_not_compiled(monkeypatch, tmp_path):
    monkeypatch.setenv("VERIFICATION_DIR", str(tmp_path))
    from agent.parser import AgentTrace
    from agent.solver import finish_verification

    tb, builds = _toolbox(monkeypatch)
    tb.files["src/main.c"] = {"language": "c", "content": "int x;"}
    trace = AgentTrace(phase="coding", status="waiting_for_user", question="Which pin?")
    data = asyncio.run(finish_verification(trace, tb))
    assert builds == [] and data["verified_level"] == "generated"


def test_unchanged_code_produces_no_report(monkeypatch):
    from agent.parser import AgentTrace
    from agent.solver import finish_verification

    tb, builds = _toolbox(monkeypatch)
    assert asyncio.run(finish_verification(AgentTrace(phase="coding", final="SPI is a bus."), tb)) is None
    assert builds == []


def test_simulation_claims_without_a_simulation_get_a_correction():
    from agent.verification import VerificationLedger, guard_final_text

    ledger = VerificationLedger()
    ledger.set_files(["src/main.c"])
    ledger.record("compiled", "passed", "ok")
    text = "Crash Location: main() at line 48. It crashes at the store to 0xFFFFFFFF."
    out = guard_final_text(text, ledger)
    assert "not run in simulation" in out and "prediction" in out
    ledger.record("simulated", "failed", "HardFault at src/main.c:48")
    assert "not run in simulation" not in guard_final_text(text, ledger)
    # Ordinary wording is left alone.
    assert "Correction" not in guard_final_text("Added a write to 0xFFFFFFFF after tick 3.", VerificationLedger())


@pytest.mark.asyncio
async def test_requested_simulation_is_run_when_the_agent_skips_it(monkeypatch):
    from types import SimpleNamespace

    from agent.solver import finish_verification
    from agent.verification import VerificationLedger

    ledger = VerificationLedger()
    calls = []

    def fake_simulate(seconds=1.0, expect=""):
        calls.append(seconds)
        ledger.record("simulated", "failed", "HardFault in simulation at src/main.c:48.")
        return "Simulation FAILED: HardFault at main (src/main.c:48)."

    toolbox = SimpleNamespace(
        problem="Add a bug, build, run it in simulation and tell me where it crashes.",
        project_id="1", ledger=ledger, simulate=fake_simulate,
        changed_source_paths=lambda: ["src/main.c"], needs_build=lambda: False,
    )
    ledger.record("compiled", "passed", "ok")
    trace = SimpleNamespace(status="completed", final="It crashes at line 48.", verification=None)
    await finish_verification(trace, toolbox)
    assert calls == [2.0]
    assert "Automatic simulation" in trace.final and "src/main.c:48" in trace.final
    assert "not run in simulation" not in trace.final
    # No simulation asked for: none is run.
    calls.clear()
    toolbox.problem = "Add a bug at tick 3."
    ledger2 = VerificationLedger(); ledger2.record("compiled", "passed", "ok"); toolbox.ledger = ledger2
    await finish_verification(SimpleNamespace(status="completed", final="Done.", verification=None), toolbox)
    assert calls == []
