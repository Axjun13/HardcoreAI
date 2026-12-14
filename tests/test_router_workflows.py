"""Phase 2: task router and the cited question workflow."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from agent.router import parse_router_reply, peripherals_in, route, route_by_rules
from agent.workflows.question import check_citations, compose_final, run_question_workflow


def test_rules_cover_the_common_cases():
    assert route_by_rules("What is the max SYSCLK of the STM32F103?").intent == "question"
    assert route_by_rules("Write firmware to blink the LED on PC13").intent == "firmware"
    assert route_by_rules("flash it").intent == "hardware"
    assert route_by_rules("fix this", build_output="src/main.c:3: error: 'x' undeclared").intent == "build_fix"
    hist = [{"role": "assistant", "content": "Which UART should I use?"}]
    assert route_by_rules("USART2", history=hist).intent == "continue"
    # A question about the user's own code goes to the agent, not the doc workflow.
    assert route_by_rules("Why does my code hang in main.c?").intent == "project"
    assert peripherals_in("set up USART1 and a timer with DMA") == ["USART1", "TIM", "DMA"]


def test_llm_decides_only_when_rules_do_not():
    calls = []

    async def fake(messages):
        calls.append(messages)
        return '```json\n{"intent": "hardware", "peripherals": ["uart"], "needs_build": true}\n```'

    decided = asyncio.run(route("nothing happens on the board anymore", complete_fn=fake))
    assert decided.intent == "hardware" and decided.source == "llm" and decided.peripherals == ["UART"]
    asyncio.run(route("What is SPI?", complete_fn=fake))
    assert len(calls) == 1
    assert parse_router_reply("no json") is None
    assert parse_router_reply('{"intent": "dance"}') is None


def test_router_falls_back_when_the_model_fails():
    async def broken(messages):
        raise RuntimeError("offline")

    decided = asyncio.run(route("nothing happens on the board anymore", complete_fn=broken))
    assert decided.intent == "firmware" and decided.source == "default"


SOURCES = [
    {"kind": "document", "label": "DS5319.pdf, page 29", "text": "PA9 USART1_TX / TIM1_CH2. PA10 USART1_RX."},
    {"kind": "svd", "label": "SVD USART1", "text": "USART1 base 0x40013800\nBRR @ 0x40013808"},
]


def test_citation_check_flags_unbacked_values():
    good = "USART1_TX is on PA9 [S1]. The BRR register is at 0x40013808 [S2]."
    check = check_citations(good, SOURCES)
    assert check["cited"] and not check["unsupported"] and not check["uncited"]

    bad = "USART1_TX is on PB6 [S1]. CR3 sits at 0x40013814. See [S9]."
    check = check_citations(bad, SOURCES)
    assert "PB6" in check["unsupported"]
    assert {"0x40013814"} <= set(check["uncited"])
    assert check["invalid_citations"] == [9]
    final = compose_final(bad, SOURCES, check)
    assert "**Unverified:**" in final and "PB6" in final and "[S1] DS5319.pdf, page 29" in final

    general = "It is on PA9 [S1].\n\nGeneral knowledge (not from the sources): USART2 is usually on PA2."
    assert not check_citations(general, SOURCES)["uncited"]


def test_question_workflow_answers_with_sources(monkeypatch):
    import agent.workflows.question as q

    monkeypatch.setattr(q, "doc_sources", lambda ctx, question: SOURCES[:1])
    monkeypatch.setattr(q, "svd_sources", lambda ctx, question: [])
    ctx = SimpleNamespace(has_board=False)

    async def answer(messages):
        assert "[S1] DS5319.pdf" in messages[-1]["content"]
        return "USART1_TX is on PA9 [S1]."

    trace = asyncio.run(run_question_workflow(problem="Where is USART1 TX?", ctx=ctx, complete_fn=answer))
    assert trace.final.startswith("USART1_TX is on PA9 [S1].") and "**Sources**" in trace.final
    assert trace.status == "completed"

    monkeypatch.setattr(q, "doc_sources", lambda ctx, question: [])
    assert asyncio.run(run_question_workflow(problem="x?", ctx=ctx, complete_fn=answer)) is None


# -- native tool calls on local servers -----------------------------------------------


class _Resp:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


def _fake_client(responses, sent):
    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json):
            sent.append(dict(json))
            return responses.pop(0)

    return Client


def test_local_native_tool_call(monkeypatch):
    import llm.core as core

    sent = []
    reply = {"model": "qwen", "choices": [{"message": {"content": "Need the file.", "tool_calls": [
        {"function": {"name": "read_file", "arguments": '{"path": "src/main.c"}'}}]}}]}
    monkeypatch.setattr(core.httpx, "AsyncClient", _fake_client([_Resp(200, reply)], sent))
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
    out = asyncio.run(core._openai_style_complete("http://local-a/v1/chat/completions", "qwen", [], tools=tools))
    assert sent[0]["tools"] == tools
    assert out.tool_call["name"] == "read_file"
    assert 'CALL read_file("src/main.c")' in str(out) and str(out).startswith("THINK: Need the file.")


def test_local_server_without_tool_support_falls_back(monkeypatch):
    import llm.core as core

    sent = []
    text = {"choices": [{"message": {"content": 'THINK: x\nCALL read_file("a.c")'}}]}
    monkeypatch.setattr(core.httpx, "AsyncClient", _fake_client([_Resp(500), _Resp(200, text), _Resp(200, text)], sent))
    tools = [{"type": "function", "function": {"name": "read_file", "parameters": {}}}]
    url = "http://local-b/v1/chat/completions"
    out = asyncio.run(core._openai_style_complete(url, "m", [], tools=tools))
    assert "tools" in sent[0] and "tools" not in sent[1]
    assert out.tool_call is None and "CALL read_file" in str(out)
    # Remembered: the next request goes straight to text calls.
    asyncio.run(core._openai_style_complete(url, "m", [], tools=tools))
    assert "tools" not in sent[2]
    core._TEXT_ONLY_SERVERS.discard(url)


def test_identifier_query_finds_datasheet_signal_names():
    from agent.workflows.question import identifier_query

    assert identifier_query("Which pins carry USART1 TX and RX?") == "USART1_TX USART1_RX"
    assert identifier_query("SPI1 SCK and MOSI pins?") == "SPI1_SCK SPI1_MOSI"
    assert identifier_query("What is the max SYSCLK?") == ""


def test_project_code_questions_and_memory_requests_use_the_agent():
    from agent.router import route_by_rules

    for text in [
        "Where in this project is the UART set up? Also remember this decision: we use USART1 for logs only.",
        "Remember that we use USART1 for logs only",
        "How does our code debounce the button?",
        "From now on, keep all pins on port B.",
    ]:
        assert route_by_rules(text).intent == "project", text
    # Datasheet questions still go to the cited question workflow.
    assert route_by_rules("Which pins can USART1 TX use on the STM32F103C8?").intent == "question"
    assert route_by_rules("Write a blink program for PC13").intent == "firmware"
