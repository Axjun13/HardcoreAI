"""Contract tests for the conversational agent loop and its SSE streaming.

These lock down the behaviour that broke in production:

  * The agent loop (`run_phase`) must, for a well-specified request, run the
    THINK/CALL/write_file flow to completion and produce firmware — NOT stall on
    a clarifying question. (The "I need more information" regression.)
  * When streaming, `run_phase` must emit ordered events through its `on_event`
    callback: think → call → code (for write_file) → result → final.
  * The SSE frame formatter must produce a parseable `data: <json>\\n\\n` frame.
  * `_strip_duplicate_turn` must drop the echoed current message but keep prior
    history (so the model never sees the same turn twice).

They run in-process against the backend package (no Supabase, no live LLM): the
LLM is a deterministic fake, and write_file mutates the toolbox's in-memory
files dict. This keeps the suite fast and CI-safe while still exercising the
real parser + loop.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"


def _import_agent():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    try:
        from agent.parser import run_phase
        from agent.tools import CodingToolbox
    except Exception as exc:  # pragma: no cover - environment guard
        pytest.skip(f"backend agent package not importable: {exc}")
    return run_phase, CodingToolbox


def _toolbox(CodingToolbox):
    """A minimal toolbox: empty catalogue/workbench, in-memory files only."""
    return CodingToolbox(
        project_name="test",
        problem="Init USART2 on PA2/PA3 for an STM32F405",
        catalogue={"by_slug": {}, "by_id": {}},
        workbench={"placed_components": [], "wires": []},
        files={},
        user_id=None,
        project_id=None,
    )


def _esp32_toolbox(CodingToolbox):
    return CodingToolbox(
        project_name="esp-test",
        problem="Build the researched ESP32 firmware",
        catalogue={},
        workbench={"placed_components": [], "wires": []},
        files={},
        user_id=None,
        project_id=None,
        target_board_id="esp32dev",
    )


# A canned STM32F405 USART2 firmware body the fake model "writes". Mirrors the
# real production case from the bug report.
_FIRMWARE = '''```c
#include "stm32f4xx_hal.h"
UART_HandleTypeDef huart2;
int main(void) {
    HAL_Init();
    __HAL_RCC_USART2_CLK_ENABLE();
    while (1) {}
}
```'''


_ARDUINO_FIRMWARE = '''```cpp
#include <Arduino.h>
void setup() {
    pinMode(2, OUTPUT);
}
void loop() {
    digitalWrite(2, HIGH);
}
```'''


def test_esp32_target_rejects_stm32_codegen_and_source():
    """Act mode cannot execute a model's board-family drift."""
    _, CodingToolbox = _import_agent()
    tb = _esp32_toolbox(CodingToolbox)

    result = tb.generate_hal("bluepill_f103c8", "rcc, gpio")
    assert "refused code generation" in result
    assert "esp32dev" in result

    tb.call_body = _FIRMWARE
    result = tb.write_file("src/main.c")
    assert "refused STM32 HAL code" in result
    assert "src/main.c" not in tb.files

    tb.call_body = _ARDUINO_FIRMWARE
    result = tb.write_file("src/main.cpp")
    assert result.startswith("Successfully wrote")
    assert tb.files["src/main.cpp"]["language"] == "cpp"
    assert "setup()" in tb.files["src/main.cpp"]["content"]


def test_esp32_prompt_contract_uses_arduino_entrypoint():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from agent.solver import _entrypoint_for, _framework_guard
    from boards.registry import registry

    device = registry.get("esp32dev")
    assert _entrypoint_for(device) == ("src/main.cpp", "cpp")
    guard = _framework_guard(device)
    assert "AUTHORITATIVE FRAMEWORK CONTRACT — ARDUINO" in guard
    assert "never generate for an STM32 board" in guard
    assert "src/main.cpp" in guard


def _fake_llm_factory(responses):
    """Return an async complete_fn yielding each canned response in order."""
    it = iter(responses)

    async def complete_fn(messages):
        try:
            return next(it)
        except StopIteration:
            return "All done."  # no CALL -> ends the phase

    return complete_fn


def test_well_specified_request_produces_code(tmp_path):
    """A clear request runs THINK/CALL write_file and yields firmware, not a question."""
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)

    responses = [
        f'THINK: Small, well-specified task; I have the board and pins.\n'
        f'CALL write_file("src/main.c")\n{_FIRMWARE}',
        "I wrote a complete USART2 init for the STM32F405.",
    ]

    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="usr",
        toolbox=tb,
        complete_fn=_fake_llm_factory(responses),
    ))

    # The agent finished normally (not waiting on the user).
    assert trace.status == "completed"
    # It actually wrote the file.
    assert "src/main.c" in tb.files
    assert "USART2" in tb.files["src/main.c"]["content"]
    # And produced a real summary — never the "I need more information" stall.
    assert trace.final.strip()
    assert "i need more information" not in trace.final.lower()


def test_streaming_emits_ordered_events():
    """run_phase must push think -> call -> code -> result -> final via on_event."""
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)

    responses = [
        f'THINK: Writing the firmware now.\nCALL write_file("src/main.c")\n{_FIRMWARE}',
        "Done.",
    ]

    events: list[dict] = []

    async def on_event(ev):
        events.append(ev)

    asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="usr",
        toolbox=tb,
        complete_fn=_fake_llm_factory(responses),
        on_event=on_event,
    ))

    types = [e["type"] for e in events]
    # The write_file turn must surface, in order, the reasoning, the call, the
    # tool result, the staged file proposal, and a terminal final. The file
    # change is a *proposal* (Allow/Reject in the UI), not an auto-applied write.
    assert "think" in types
    assert "call" in types
    assert "proposal" in types
    assert "result" in types
    assert types[-1] == "final"
    assert types.index("think") < types.index("call") < types.index("proposal")

    # The proposal event carries the target path and the fenced source,
    # fence-stripped, plus the pre-edit baseline for the diff.
    prop_ev = next(e for e in events if e["type"] == "proposal")
    assert prop_ev["path"] == "src/main.c"
    assert "USART2" in prop_ev["code"]
    assert not prop_ev["code"].startswith("```")
    assert "old" in prop_ev  # baseline for the diff (empty string for a new file)


def test_agent_is_not_stopped_by_an_arbitrary_step_count():
    """A long valid tool run continues past the old sixteen-step cutoff."""
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)
    responses = [
        f"THINK: inspection {index}\nCALL read_project_config()"
        for index in range(18)
    ] + ["Finished after all required inspections."]

    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="usr",
        toolbox=tb,
        complete_fn=_fake_llm_factory(responses),
    ))

    assert trace.status == "completed"
    assert trace.final == "Finished after all required inspections."
    assert len(trace.steps) == 18
    assert "step limit" not in trace.final.lower()


def test_agent_stops_at_low_context_and_streams_usage():
    """Provider token usage, rather than a step count, controls handoff."""
    run_phase, CodingToolbox = _import_agent()

    tb = _toolbox(CodingToolbox)
    calls = 0

    class CompletionWithUsage(str):
        def __new__(cls, value: str):
            obj = super().__new__(cls, value)
            obj.usage = {"prompt_tokens": 85, "completion_tokens": 3, "total_tokens": 88}
            obj.model = "test-model"
            obj.context_window = 100
            obj.quota = {
                "tier": "default",
                "agentLlmCallLimit": 200,
                "agentLlmCallsRemaining": 199,
            }
            return obj

    async def complete_fn(messages):
        nonlocal calls
        calls += 1
        return CompletionWithUsage("THINK: inspect config\nCALL read_project_config()")

    events: list[dict] = []

    async def on_event(event):
        events.append(event)

    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="usr",
        toolbox=tb,
        complete_fn=complete_fn,
        on_event=on_event,
        provider="test-provider",
        model="test-model",
        context_window=100,
    ))

    assert calls == 1
    assert trace.status == "context_low"
    assert "context left" in trace.final.lower()
    assert "another session" in trace.final.lower()
    context_events = [event for event in events if event["type"] == "context"]
    assert context_events
    assert context_events[-1]["low"] is True
    assert context_events[-1]["total_input_tokens"] == 85
    assert context_events[-1]["total_output_tokens"] == 3
    assert context_events[-1]["quota"]["tier"] == "default"
    assert context_events[-1]["quota"]["agentLlmCallsRemaining"] == 199


def test_ask_user_streams_question_event():
    """An ambiguous turn (ask_user) must stream a `question` event and wait."""
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)

    responses = [
        'THINK: The board is unknown, so I must ask.\n'
        'CALL ask_user("Which STM32 board?", "F407 Discovery, Blue Pill, Other - I will describe it")',
    ]

    events: list[dict] = []

    async def on_event(ev):
        events.append(ev)

    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="usr",
        toolbox=tb,
        complete_fn=_fake_llm_factory(responses),
        on_event=on_event,
    ))

    assert trace.status == "waiting_for_user"
    assert trace.question == "Which STM32 board?"
    # The "Other" escape hatch survives into the options the user sees.
    assert any("Other" in o for o in trace.options)

    q = next((e for e in events if e["type"] == "question"), None)
    assert q is not None
    assert q["question"] == "Which STM32 board?"


def test_sse_frame_is_parseable():
    """The SSE formatter must produce a `data: <json>` frame ending in a blank line."""
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    try:
        from api.routers.agent import _sse
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"agent router not importable: {exc}")

    frame = _sse({"type": "think", "text": "hello"})
    assert frame.endswith("\n\n")
    assert frame.startswith("data: ")
    payload = json.loads(frame[len("data: "):].strip())
    assert payload == {"type": "think", "text": "hello"}


def test_strip_duplicate_turn():
    """The echoed current user message is dropped; prior history is preserved."""
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    try:
        from api.routers.agent import _strip_duplicate_turn
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"agent router not importable: {exc}")

    # Trailing entry duplicates the problem -> dropped.
    hist = [
        {"role": "user", "content": "old question"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "the new problem"},
    ]
    assert _strip_duplicate_turn(hist, "the new problem") == hist[:-1]

    # No duplication -> history kept as-is.
    hist2 = [{"role": "assistant", "content": "answer"}]
    assert _strip_duplicate_turn(hist2, "the new problem") == hist2

    # Empty / None -> None.
    assert _strip_duplicate_turn(None, "x") is None
    assert _strip_duplicate_turn([], "x") is None


def test_new_filesystem_and_search_tools():
    """Verify list_files, view_file, create_file, copy_file, move_file, grep_search, and sed_replace."""
    _, CodingToolbox = _import_agent()
    
    # Initialize with default files
    tb = CodingToolbox(
        project_name="test",
        problem="Test",
        catalogue={},
        workbench={"placed_components": [], "wires": []},
        files={
            "src/main.c": {"language": "c", "content": "line 1\nline 2\nline 3\n"},
            "README.md": {"language": "markdown", "content": "# README\nThis is a test project.\n"}
        },
        user_id=None,
        project_id="test_proj",
    )
    
    # Test list_files
    files_list = tb.list_files()
    assert "src/main.c" in files_list
    assert "README.md" in files_list
    
    # Test view_file (full and range)
    view_full = tb.view_file("src/main.c")
    assert "line 1" in view_full
    assert "line 3" in view_full
    assert "3: line 3" in view_full
    
    view_range = tb.view_file("src/main.c", start_line=2, end_line=3)
    assert "line 1" not in view_range
    assert "2: line 2" in view_range
    assert "3: line 3" in view_range
    
    # Test create_file
    create_res = tb.create_file("src/utils.h", "#define UTILS_H")
    assert "src/utils.h" in tb.files
    assert tb.files["src/utils.h"]["content"] == "#define UTILS_H"
    
    # Test copy_file
    copy_res = tb.copy_file("src/utils.h", "src/utils_backup.h")
    assert "src/utils_backup.h" in tb.files
    assert tb.files["src/utils_backup.h"]["content"] == "#define UTILS_H"
    
    # Test move_file
    move_res = tb.move_file("src/utils_backup.h", "src/utils_backup_final.h")
    assert "src/utils_backup.h" not in tb.files
    assert "src/utils_backup_final.h" in tb.files
    assert tb.files["src/utils_backup_final.h"]["content"] == "#define UTILS_H"
    
    # Test grep_search
    grep_res = tb.grep_search("line 2")
    assert "src/main.c:2: line 2" in grep_res
    
    # Test sed_replace
    sed_res = tb.sed_replace("src/main.c", "line 2", "modified line 2")
    assert tb.files["src/main.c"]["content"] == "line 1\nmodified line 2\nline 3\n"
    assert "=== Unified Diff ===" in sed_res
    assert "-line 2" in sed_res
    assert "+modified line 2" in sed_res
    
    # Test delete_file (safeguard unconfirmed)
    from agent.tools import AskUserException
    with pytest.raises(AskUserException) as excinfo:
        tb.delete_file("src/utils.h", confirmed=False)
    assert "Are you sure you want to delete" in str(excinfo.value)
    assert "src/utils.h" in tb.files # still exists
    
    # Model-supplied confirmed=True is not permission.
    with pytest.raises(AskUserException):
        tb.delete_file("src/utils.h", confirmed=True)
    assert "src/utils.h" in tb.files

    # Session auto-approve covers staged file edits/deletions.
    tb.auto_approve = True
    delete_res = tb.delete_file("src/utils.h")
    assert "src/utils.h" not in tb.files # deleted!


def test_builds_need_no_approval_but_flash_always_does(monkeypatch):
    """Builds run in the shadow workspace without approval; flashing a board
    always asks, even with auto-approve."""
    from types import SimpleNamespace

    _, CodingToolbox = _import_agent()
    from agent.tools import ConfirmActionException, ProposePlanException
    from services import hardware

    tb = CodingToolbox(
        project_name="test",
        problem="Test permissions",
        catalogue={},
        workbench={"placed_components": [], "wires": []},
        files={},
        project_id="test_proj",
        auto_approve=False,
    )

    # A model cannot grant itself flash permission through its tool arguments.
    with pytest.raises(ConfirmActionException):
        tb.flash(confirmed=True)

    with pytest.raises(ProposePlanException):
        tb.propose_plan("1. Edit firmware")

    build_calls = []
    monkeypatch.setattr(
        hardware,
        "build_project",
        lambda project_id, workspace=None: (
            build_calls.append(project_id)
            or SimpleNamespace(
                output="ok",
                success=True,
                returncode=0,
                duration_s=0.1,
                firmware_path="firmware.bin",
            )
        ),
    )

    monkeypatch.setattr(hardware, "prepare_shadow_workspace", lambda project_id, staged: Path("."))
    # Without auto-approve, a build still runs: it only touches the shadow copy.
    assert "Build SUCCESS" in tb.build()
    assert build_calls == ["test_proj"]
    tb.auto_approve = True
    assert "auto-approved" in tb.propose_plan("1. Edit firmware")

    # Even auto-approve plus confirmed=True cannot flash a board.
    with pytest.raises(ConfirmActionException) as excinfo:
        tb.flash(confirmed=True)
    assert excinfo.value.action == "flash"


def test_flash_runs_only_after_matching_user_prompt(monkeypatch):
    """A yes to the flash gate authorizes one agent flash path."""
    from types import SimpleNamespace

    run_phase, CodingToolbox = _import_agent()
    from services import hardware

    tb = CodingToolbox(
        project_name="test",
        problem="Yes",
        catalogue={},
        workbench={"placed_components": [], "wires": []},
        files={},
        project_id="test_proj",
        auto_approve=True,
    )
    flash_calls = []
    monkeypatch.setattr(
        hardware,
        "flash_project",
        lambda project_id, probe=None: (
            flash_calls.append(project_id)
            or SimpleNamespace(flashed=True, output="ok", reason="", returncode=0)
        ),
    )

    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt='The user answered: "Yes"',
        messages=[{
            "role": "assistant",
            "content": "The agent wants to flash firmware to the connected board. Allow the flash to run?",
        }],
        toolbox=tb,
        complete_fn=_fake_llm_factory([
            "THINK: permission received\nCALL flash()",
            "Flash complete.",
        ]),
    ))

    assert trace.status == "completed"
    assert flash_calls == ["test_proj"]

    # The approval was consumed by that hardware write.
    from agent.tools import ConfirmActionException
    with pytest.raises(ConfirmActionException):
        tb.flash()
    assert flash_calls == ["test_proj"]


def test_git_tools_with_gitmanager(tmp_path, monkeypatch):
    """Verify git_log, git_diff, and git_show using real GitManager redirected to tmp_path."""
    _, CodingToolbox = _import_agent()
    from agent.git_manager import GitManager
    
    # Redirect GitManager storage to the pytest tmp_path
    def mock_init(self, project_id):
        self.project_id = project_id
        self.workspace_dir = tmp_path / "workspaces" / str(project_id)
        self.using_real_path = True
        
    monkeypatch.setattr(GitManager, "__init__", mock_init)
    
    tb = CodingToolbox(
        project_name="test",
        problem="Test",
        catalogue={},
        workbench={"placed_components": [], "wires": []},
        files={
            "src/main.c": {"language": "c", "content": "int main() { return 0; }\n"}
        },
        user_id=None,
        project_id="test_proj",
    )
    
    # Instantiate GitManager directly to sync files initially
    git_mgr = GitManager("test_proj")
    git_mgr.sync_db_to_disk(tb.files)
    git_mgr.commit_changes("Initial commit")
    
    # Make a change and commit it
    tb.files["src/main.c"]["content"] = "int main() { return 1; }\n"
    git_mgr.sync_db_to_disk(tb.files)
    git_mgr.commit_changes("Update main return value")
    
    # Test git_log tool
    log_output = tb.git_log()
    assert "Initial commit" in log_output
    assert "Update main return value" in log_output
    
    # Test git_diff tool (diff between HEAD~1 and HEAD)
    diff_output = tb.git_diff("HEAD~1", "HEAD")
    assert "return 0;" in diff_output
    assert "return 1;" in diff_output
    
    # Test git_show tool
    show_output = tb.git_show("HEAD")
    assert "Update main return value" in show_output
    assert "+int main() { return 1; }" in show_output


def test_busy_model_is_retried_instead_of_ending_the_run(monkeypatch):
    """A 503-style 'model busy' error waits and retries the same step."""
    run_phase, CodingToolbox = _import_agent()
    import agent.parser as parser_module

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(parser_module.asyncio, "sleep", no_sleep)
    tb = _toolbox(CodingToolbox)

    class Busy(Exception):
        retryable = True
        quota_exhausted = False

    calls = {"n": 0}

    async def flaky(messages):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise Busy("Gemini returned HTTP 503")
        return "All done."

    events: list[dict] = []

    async def on_event(ev):
        events.append(ev)

    trace = asyncio.run(run_phase(
        phase="coding", system_prompt="sys", user_prompt="usr",
        toolbox=tb, complete_fn=flaky, on_event=on_event,
    ))

    assert trace.final == "All done."
    assert calls["n"] == 3
    assert sum(1 for e in events if e["type"] == "note" and "retrying" in e["message"]) == 2


def test_quota_errors_are_not_retried_by_the_agent_loop():
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)

    class Quota(Exception):
        retryable = False
        quota_exhausted = True

    async def out_of_quota(messages):
        raise Quota("quota used up")

    with pytest.raises(Quota):
        asyncio.run(run_phase(phase="coding", system_prompt="sys", user_prompt="usr", toolbox=tb, complete_fn=out_of_quota))


def test_low_context_summarises_old_steps_and_keeps_going():
    """A long run in a small window compacts old steps instead of stopping."""
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)
    filler = "checking the configuration carefully " * 12
    responses = [f"THINK: {filler} step {i}\nCALL read_project_config()" for i in range(12)]
    seen_prompts: list[list[dict]] = []

    replies = iter(responses)

    async def complete_fn(messages):
        seen_prompts.append([dict(m) for m in messages])
        try:
            return next(replies)
        except StopIteration:
            return "All done."

    events: list[dict] = []

    async def on_event(ev):
        events.append(ev)

    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="Write the firmware",
        toolbox=tb,
        complete_fn=complete_fn,
        on_event=on_event,
        provider="test",
        model="test",
        context_window=1200,
    ))

    notes = [e for e in events if e["type"] == "note" and "summarised" in e["message"]]
    assert notes, "expected at least one compaction"
    assert trace.status == "completed"
    assert trace.final == "All done."
    last = seen_prompts[-1]
    prompt = next(m for m in last if m["role"] == "user" and m["content"].startswith("Write the firmware"))
    assert "SUMMARY OF EARLIER STEPS" in prompt["content"]
    assert "read_project_config()" in prompt["content"]
    assert last[0] == {"role": "system", "content": "sys"}


def test_low_context_still_stops_when_nothing_can_be_summarised():
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)
    trace = asyncio.run(run_phase(
        phase="coding",
        system_prompt="s" * 4000,
        user_prompt="usr",
        toolbox=tb,
        complete_fn=_fake_llm_factory([]),
        context_window=1000,
    ))
    assert trace.status == "context_low"


def test_native_tool_call_runs_without_text_parsing():
    """A structured function call from the provider drives the tool directly."""
    run_phase, CodingToolbox = _import_agent()
    from agent.parser import tool_schemas
    tb = _toolbox(CodingToolbox)

    class Native(str):
        def __new__(cls, text, call):
            obj = super().__new__(cls, text)
            obj.tool_call = call
            return obj

    replies = iter([
        # The text is deliberately unparsable: only the structured call is used.
        Native("(native call)", {"name": "write_file", "thought": "write it",
                                 "arguments": {"path": "src/main.c", "body": "```c\nint main(void){return 0;}\n```"}}),
    ])

    async def complete_fn(messages):
        return next(replies, "Done.")

    events = []

    async def on_event(ev):
        events.append(ev)

    trace = asyncio.run(run_phase(
        phase="coding", system_prompt="sys", user_prompt="usr",
        toolbox=tb, complete_fn=complete_fn, on_event=on_event,
    ))
    assert trace.final == "Done."
    assert "int main(void)" in tb.files["src/main.c"]["content"]
    assert any(e["type"] == "proposal" and e["path"] == "src/main.c" for e in events)
    assert any(e["type"] == "think" and e["text"] == "write it" for e in events)

    schemas = {s["function"]["name"]: s["function"] for s in tool_schemas(tb.specs())}
    assert "body" in schemas["write_file"]["parameters"]["required"]
    assert schemas["write_file"]["parameters"]["properties"]["path"]["type"] == "string"


def test_native_call_to_unknown_tool_is_a_parse_error():
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)

    class Native(str):
        def __new__(cls, text, call):
            obj = super().__new__(cls, text)
            obj.tool_call = call
            return obj

    replies = iter([Native("x", {"name": "rm_rf", "arguments": {}})])

    async def complete_fn(messages):
        return next(replies, "Done.")

    trace = asyncio.run(run_phase(phase="coding", system_prompt="sys", user_prompt="usr",
                                  toolbox=tb, complete_fn=complete_fn))
    assert trace.final == "Done."
    assert any(s.get("call") == "parse_error" and "unknown tool" in s.get("result", "") for s in trace.steps)


def test_yes_to_build_question_runs_the_build_first():
    """Answering "Yes" to "Allow the build to run?" builds right away; the model
    only reports the result instead of starting an open-ended run."""
    run_phase, CodingToolbox = _import_agent()
    tb = _toolbox(CodingToolbox)
    events: list[dict] = []
    seen_prompts: list[str] = []

    async def fake(messages):
        seen_prompts.append(str(messages[-1]["content"]))
        return "The build could not run: no project is attached."

    async def on_event(event):
        events.append(event)

    asyncio.run(run_phase(
        phase="coding",
        system_prompt="sys",
        user_prompt="Yes",
        messages=[{"role": "assistant", "content": "The agent wants to build (compile) the firmware. Allow the build to run?"}],
        toolbox=tb,
        complete_fn=fake,
        on_event=on_event,
    ))

    assert events[0] == {"type": "call", "step": 1, "name": "build", "args": {}}
    assert events[1]["type"] == "result" and events[1]["name"] == "build"
    assert "already run" in seen_prompts[0]
