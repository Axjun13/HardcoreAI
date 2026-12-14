import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from backend.llm import core


@pytest.fixture(autouse=True)
def _gateway_mode(monkeypatch):
    """These tests cover the proxy path; a developer's local GEMINI_API_KEY
    must not switch them to direct Gemini (or make real network calls)."""
    monkeypatch.setattr(core, "USE_LOCAL_GEMINI", False)


def _provider(provider_id: str) -> dict:
    return next(item for item in core.available_providers() if item["id"] == provider_id)


def test_cloud_provider_metadata_uses_server_owned_model():
    provider = _provider("deepseek")

    assert provider["available"] is True
    assert provider["model"] == "server-selected"
    assert provider["local"] is False
    assert provider["context_window"] > 0


def test_openai_usage_is_normalised_for_agent_tracking():
    assert core._normalise_openai_usage({
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    }) == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }


def test_gateway_payload_rejects_agent_call_without_stable_run_id():
    with pytest.raises(core.LLMError, match="stable agent run ID"):
        core._gateway_payload(
            [{"role": "user", "content": "Hello"}],
            mode="agent",
            project_id="42",
            agent_run_id=None,
        )


def test_gateway_payload_uses_strict_proxy_contract():
    payload = core._gateway_payload(
        [
            {"role": "system", "content": "Use the project board."},
            {"role": "user", "content": "Blink the LED."},
        ],
        mode="agent",
        project_id="42",
        agent_run_id="fd15bb17-19a3-4745-baca-4ab6982db74b",
    )

    assert set(payload) == {"mode", "messages", "projectId", "agentRunId"}
    assert all(message["role"] in {"user", "assistant"} for message in payload["messages"])
    assert payload["projectId"] == "42"
    assert payload["agentRunId"] == "fd15bb17-19a3-4745-baca-4ab6982db74b"


def test_legacy_cloud_selection_routes_through_gateway(monkeypatch):
    gateway = AsyncMock(return_value=core.CompletionText("Cloud response"))
    monkeypatch.setattr(core, "_gateway_complete", gateway)
    messages = [{"role": "user", "content": "Hello"}]

    result = asyncio.run(
        core.complete(
            "deepseek",
            messages,
            mode="research",
            project_id="42",
            access_token="user-access-token",
        )
    )

    assert result == "Cloud response"
    gateway.assert_awaited_once_with(
        messages,
        mode="research",
        project_id="42",
        agent_run_id=None,
        access_token="user-access-token",
    )


def test_gateway_error_uses_sanitized_message_and_body_request_id():
    request = httpx.Request("POST", "https://cloud.example/api/llm")
    response = httpx.Response(
        500,
        request=request,
        json={
            "error": {
                "code": "provider_unavailable",
                "message": "The configured model is temporarily unavailable",
                "requestId": "req-123",
            }
        },
    )

    error = asyncio.run(core._gateway_response_error(response))

    assert str(error) == (
        "HardcoreAI Cloud: The configured model is temporarily unavailable "
        "(request req-123)."
    )


def test_gateway_complete_retries_a_transient_500(monkeypatch):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                500,
                json={
                    "error": {
                        "code": "internal_error",
                        "message": "Temporary provider failure",
                        "requestId": "req-retry",
                    }
                },
            )
        event = {
            "choices": [{"delta": {"content": "Recovered"}}],
            "model": "test-model",
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 1,
                "total_tokens": 11,
            },
        }
        return httpx.Response(
            200,
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
            headers={
                "content-type": "text/event-stream",
                "x-hardcoreai-quota": json.dumps({
                    "tier": "default",
                    "agentLlmCallLimit": 200,
                    "agentLlmCallsRemaining": 198,
                }),
            },
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        core.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )
    monkeypatch.setattr(core.asyncio, "sleep", AsyncMock())

    result = asyncio.run(
        core._gateway_complete(
            [{"role": "user", "content": "Hello"}],
            mode="agent",
            project_id="42",
            agent_run_id="fd15bb17-19a3-4745-baca-4ab6982db74b",
            access_token="user-access-token",
        )
    )

    assert result == "Recovered"
    assert result.model == "test-model"
    assert result.quota["tier"] == "default"
    assert result.quota["agentLlmCallsRemaining"] == 198
    assert calls == 2


def test_gateway_complete_does_not_retry_configuration_errors(monkeypatch):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            503,
            json={
                "error": {
                    "code": "configuration_error",
                    "message": "HardcoreAI Cloud is not fully configured",
                    "requestId": "req-config",
                }
            },
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        core.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    with pytest.raises(core.LLMError, match="not fully configured"):
        asyncio.run(
            core._gateway_complete(
                [{"role": "user", "content": "Hello"}],
                mode="agent",
                project_id="42",
                agent_run_id="fd15bb17-19a3-4745-baca-4ab6982db74b",
                access_token="user-access-token",
            )
        )

    assert calls == 1


def test_local_gemini_routes_cloud_selection_directly(monkeypatch):
    monkeypatch.setattr(core, "USE_LOCAL_GEMINI", True)
    monkeypatch.setattr(core, "GEMINI_MODEL", "gemini-test-model")
    monkeypatch.setattr(core, "GEMINI_API_KEY", "test-key")
    gateway = AsyncMock(side_effect=AssertionError("proxy must not be used"))
    monkeypatch.setattr(core, "_gateway_complete", gateway)
    monkeypatch.setattr(core, "record_usage", lambda **_: None)
    captured = {}

    async def fake_post(self, url, headers=None, json=None):
        captured.update(url=url, auth=headers["Authorization"], body=json)
        return httpx.Response(200, json={"model": "gemini-test-model", "choices": [{"message": {"content": "Gemini says hi"}}], "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    result = asyncio.run(core.complete("cloud", [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]))

    assert result == "Gemini says hi"
    assert captured["url"].endswith("/chat/completions")
    assert captured["auth"] == "Bearer test-key"
    assert captured["body"]["model"] == "gemini-test-model"
    assert captured["body"]["messages"][0] == {"role": "system", "content": "be brief"}
    assert _provider("cloud")["model"] == "gemini-test-model"
    gateway.assert_not_called()


def _gemini_on(monkeypatch):
    monkeypatch.setattr(core, "USE_LOCAL_GEMINI", True)
    monkeypatch.setattr(core, "GEMINI_MODEL", "gemini-test-model")
    monkeypatch.setattr(core, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(core, "record_usage", lambda **_: None)


def _quota_response():
    return httpx.Response(429, json={"error": {"message": "You exceeded your current quota. Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20"}})


def test_gemini_daily_quota_is_not_retried_and_says_so(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_FALLBACK_TO_PROXY", False)
    calls = []

    async def fake_post(self, url, headers=None, json=None):
        calls.append(url)
        return _quota_response()

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    with pytest.raises(core.LLMError, match="quota .* is used up") as info:
        asyncio.run(core.complete("cloud", [{"role": "user", "content": "hi"}]))
    assert info.value.quota_exhausted is True
    assert len(calls) == 1  # no pointless retries against an exhausted quota


def test_gemini_quota_can_fall_back_to_proxy(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_FALLBACK_TO_PROXY", True)

    async def fake_post(self, url, headers=None, json=None):
        return _quota_response()

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    gateway = AsyncMock(return_value=core.CompletionText("from proxy", model="server-selected"))
    monkeypatch.setattr(core, "_gateway_complete", gateway)
    assert asyncio.run(core.complete("cloud", [{"role": "user", "content": "hi"}])) == "from proxy"
    gateway.assert_awaited_once()


def _overloaded_response():
    return httpx.Response(503, json=[{"error": {"code": 503, "message": "This model is currently experiencing high demand.", "status": "UNAVAILABLE"}}])


def test_overloaded_gemini_model_falls_back_to_the_backup_model(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_FALLBACK_MODEL", "gemini-backup")
    monkeypatch.setattr(core.asyncio, "sleep", AsyncMock())
    models = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        if json["model"] == "gemini-test-model":
            return _overloaded_response()
        return httpx.Response(200, json={"model": "gemini-backup", "choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    result = asyncio.run(core.complete("cloud", [{"role": "user", "content": "hi"}]))

    assert result == "ok"
    assert models == ["gemini-test-model"] * core.CLOUD_MAX_ATTEMPTS + ["gemini-backup"]


def test_quota_error_does_not_switch_to_the_backup_model(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_FALLBACK_MODEL", "gemini-backup")
    monkeypatch.setattr(core, "GEMINI_FALLBACK_TO_PROXY", False)
    models = []

    async def fake_post(self, url, headers=None, json=None):
        models.append(json["model"])
        return _quota_response()

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    with pytest.raises(core.LLMError):
        asyncio.run(core.complete("cloud", [{"role": "user", "content": "hi"}]))
    assert models == ["gemini-test-model"]


def test_daily_quota_with_a_retry_hint_is_still_treated_as_used_up(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_FALLBACK_TO_PROXY", False)
    calls = []

    async def fake_post(self, url, headers=None, json=None):
        calls.append(url)
        return httpx.Response(429, json=[{"error": {"message": (
            "You exceeded your current quota. * Quota exceeded for metric: "
            "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, "
            "description: Generate content requests per day limit exceeded on Free Tier. Please retry in 13h31m28.5s.")}}])

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    with pytest.raises(core.LLMError, match="used up") as info:
        asyncio.run(core.complete("cloud", [{"role": "user", "content": "hi"}]))
    assert info.value.quota_exhausted is True
    assert len(calls) == 1


def test_short_per_minute_limit_is_retried(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core.asyncio, "sleep", AsyncMock())
    responses = [
        httpx.Response(429, json={"error": {"message": "Quota exceeded for metric: generate_content_free_tier_requests per minute. Please retry in 12.3s."}}),
        httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}),
    ]

    async def fake_post(self, url, headers=None, json=None):
        return responses.pop(0)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    assert asyncio.run(core.complete("cloud", [{"role": "user", "content": "hi"}])) == "ok"


def _tool_response(captured):
    arguments = json.dumps({"path": "src/main.cpp", "body": "```cpp\nvoid setup(){}\n```"})

    async def fake_post(self, url, headers=None, json=None):
        captured["body"] = json
        message = {
            "content": "Need the config first.",
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "write_file", "arguments": arguments,
            }}],
        }
        return httpx.Response(200, json={"model": "gemini-test-model", "choices": [{"message": message}]})
    return fake_post


def test_native_tools_are_off_by_default(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_NATIVE_TOOLS", False)
    captured = {}
    monkeypatch.setattr(httpx.AsyncClient, "post", _tool_response(captured))
    tools = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}]
    result = asyncio.run(core.complete("cloud", [{"role": "user", "content": "go"}], mode="research", tools=tools))
    assert "tools" not in captured["body"]
    assert result.tool_call is None
    assert result == "Need the config first."


def test_native_tool_call_is_returned_structured(monkeypatch):
    _gemini_on(monkeypatch)
    monkeypatch.setattr(core, "GEMINI_NATIVE_TOOLS", True)
    captured = {}
    monkeypatch.setattr(httpx.AsyncClient, "post", _tool_response(captured))
    tools = [{"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}]
    result = asyncio.run(core.complete("cloud", [{"role": "user", "content": "go"}], mode="research", tools=tools))
    assert captured["body"]["tools"] == tools
    assert captured["body"]["tool_choice"] == "auto"
    assert result.tool_call == {
        "name": "write_file",
        "arguments": {"path": "src/main.cpp", "body": "```cpp\nvoid setup(){}\n```"},
        "thought": "Need the config first.",
    }
    # The history keeps a readable THINK/CALL rendering.
    assert result.startswith('THINK: Need the config first.\nCALL write_file("src/main.cpp")')


def test_native_tools_need_the_direct_gemini_path(monkeypatch):
    monkeypatch.setattr(core, "GEMINI_NATIVE_TOOLS", True)
    monkeypatch.setattr(core, "USE_LOCAL_GEMINI", False)
    assert core.native_tools_enabled("cloud") is False
    monkeypatch.setattr(core, "USE_LOCAL_GEMINI", True)
    assert core.native_tools_enabled("cloud") is True
    # Local servers send tool schemas unless turned off (they fall back to
    # THINK/CALL text when the server rejects them).
    monkeypatch.setattr(core, "LOCAL_NATIVE_TOOLS", True)
    assert core.native_tools_enabled("ollama") is True
    monkeypatch.setattr(core, "LOCAL_NATIVE_TOOLS", False)
    assert core.native_tools_enabled("llamacpp") is False


def test_every_llm_attribute_used_by_the_backend_is_exported():
    """`import llm` only re-exports a fixed list; a missing name crashes at runtime."""
    import re
    import sys
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1] / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    import llm

    used = set()
    for folder in ("agent", "api", "services"):
        for path in (backend / folder).rglob("*.py"):
            used.update(re.findall(r"\bllm\.([A-Za-z_]\w*)", path.read_text(encoding="utf-8")))
    used.discard("core")
    missing = sorted(name for name in used if not hasattr(llm, name))
    assert not missing, f"llm package does not export: {missing}"
