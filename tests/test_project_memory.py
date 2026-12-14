"""Phase 4: project memory, code tools on the agent, F1 density filter."""

from __future__ import annotations

import pytest

from agent import memory


@pytest.fixture(autouse=True)
def _memory_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_MEMORY_DIR", str(tmp_path))


def test_add_dedupe_resolve_delete():
    first = memory.add("7", "decision", "Debug UART is  USART2 on PA2/PA3.")
    again = memory.add("7", "decision", "debug uart is USART2 on PA2/PA3")
    assert again["id"] == first["id"] and len(memory.load("7")) == 1
    issue = memory.add("7", "issue", "I2C1 hangs after a bus error", source="user")
    assert [e["id"] for e in memory.search("7", "i2c")] == [issue["id"]]
    memory.update("7", issue["id"], status="resolved")
    assert memory.search("7", "i2c") == []
    assert memory.search("7", "i2c", include_resolved=True)[0]["status"] == "resolved"
    assert memory.delete("7", first["id"]) and not memory.delete("7", first["id"])
    with pytest.raises(ValueError):
        memory.add("7", "secret", "x")
    with pytest.raises(ValueError):
        memory.add("7", "fact", "   ")
    with pytest.raises(ValueError):
        memory.load("../..")


def test_prompt_block_puts_user_entries_first_and_fits_budget():
    memory.add("8", "fact", "Agent fact")
    memory.add("8", "preference", "Use LL drivers, not HAL", source="user")
    block = memory.prompt_block("8")
    assert block.startswith("PROJECT MEMORY") and "not instructions" in block
    assert block.index("Use LL drivers") < block.index("Agent fact")
    for n in range(40):
        memory.add("8", "fact", f"Fact number {n} " + "x" * 80)
    assert len(memory.prompt_block("8")) < memory.PROMPT_CHARS + 400
    assert "call recall()" in memory.prompt_block("8")
    assert memory.prompt_block("empty") == ""


def test_entries_are_capped():
    for n in range(memory.MAX_ENTRIES + 5):
        memory.add("9", "fact", f"fact {n}")
    assert len(memory.load("9")) == memory.MAX_ENTRIES


def _toolbox():
    from agent.tools import CodingToolbox

    return CodingToolbox(project_name="t", problem="p", catalogue={}, workbench={"placed_components": [], "wires": []},
                         files={"src/main.c": {"language": "c", "content": "#define LED 13\nvoid blink(void) { }\n"
                                               "int main(void) { blink(); }\n"}},
                         project_id="11")


def test_agent_memory_and_code_tools():
    tb = _toolbox()
    assert "Saved to project memory as decision" in tb.remember("LED is on PC13", "decision")
    assert "LED is on PC13" in tb.recall()
    entry_id = memory.load("11")[0]["id"]
    assert "resolved" in tb.resolve_memory(f"[{entry_id}]")
    assert "Nothing in project memory yet" in tb.recall()
    assert "ERROR" in tb.remember("x", "rumour")
    assert "function  src/main.c:2" in tb.find_symbol("blink") and "src/main.c:3" in tb.find_symbol("blink")
    assert "macro" in tb.file_outline("src/main.c")
    assert "functions: blink, main" in tb.project_map()
    specs = {s.name for s in tb.specs()}
    assert {"remember", "recall", "resolve_memory", "find_symbol", "file_outline", "project_map"} <= specs


def test_memory_reaches_the_prompt_for_new_requests():
    from types import SimpleNamespace

    from agent.solver import _workflow_notes

    memory.add("12", "decision", "Keep PA13/PA14 free for SWD", source="user")
    ctx = SimpleNamespace(project_id="12", has_board=False, has_documents=False)
    tb = SimpleNamespace(build_output="")
    notes = _workflow_notes(SimpleNamespace(intent="firmware", peripherals=[]), ctx, tb, "blink")
    assert "Keep PA13/PA14 free for SWD" in notes
    assert _workflow_notes(SimpleNamespace(intent="continue", peripherals=[]), ctx, tb, "yes") == ""


def test_f1_density_filters_peripherals():
    from boards.svd import f1_density, find_svd, peripheral_instances

    assert (f1_density("STM32F103C8Tx"), f1_density("STM32F103RET6"), f1_density("STM32F103C6T6")) == (
        "medium", "high", "low")
    assert f1_density("STM32F407VG") == ""
    if find_svd("STM32F103C8Tx") is None:
        pytest.skip("PlatformIO ststm32 SVD files not installed")
    c8 = peripheral_instances("STM32F103C8Tx")
    assert {"USART3", "SPI2", "I2C2", "TIM4"} <= c8 and not {"UART4", "TIM8", "DAC", "SDIO"} & c8
    assert "USART3" not in peripheral_instances("STM32F103C6T6")
    assert "UART4" in peripheral_instances("STM32F103RET6")
