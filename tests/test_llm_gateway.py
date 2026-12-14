"""The /api/llm and /api/search gateway served from Render (no real provider calls)."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import llm_gateway
from core.security import get_current_user
from llm import core

USER = {"id": "11111111-1111-1111-1111-111111111111", "email": ""}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(core, "GEMINI_API_KEY", "server-key")
    monkeypatch.delenv("HARDCOREAI_GATEWAY", raising=False)
    llm_gateway._rate_log.clear()
    app = FastAPI()
    app.include_router(llm_gateway.router)
    app.dependency_overrides[get_current_user] = lambda: USER
    return TestClient(app)


def _fake_stream(chunks=("Hello", " world"), error: Exception | None = None):
    async def stream(messages, *, provider, mode, project_id):
        if error is not None:
            raise error
        for chunk in chunks:
            yield chunk
    return stream


def _body(mode="research"):
    return {"mode": mode, "messages": [{"role": "user", "content": "hi"}]}


def _events(text: str) -> list[str]:
    return [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]


def test_streams_openai_style_events_the_desktop_client_parses(client, monkeypatch):
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream())
    resp = client.post("/api/llm", json=_body())
    assert resp.status_code == 200
    assert resp.headers["x-request-id"]
    events = _events(resp.text)
    assert events[-1] == "[DONE]"
    text = "".join(core._parse_sse_data(f"data: {e}")[0] for e in events)
    assert text == "Hello world"


def test_requires_sign_in():
    app = FastAPI()
    app.include_router(llm_gateway.router)
    resp = TestClient(app).post("/api/llm", json=_body())
    assert resp.status_code == 401


def test_unconfigured_server_says_so_and_is_final(client, monkeypatch):
    monkeypatch.setattr(core, "GEMINI_API_KEY", "")
    resp = client.post("/api/llm", json=_body())
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "configuration_error"


@pytest.mark.parametrize("status, code", [(401, "provider_rejected"), (404, "provider_rejected"), (400, "provider_failed")])
def test_provider_refusal_is_reported_without_the_key_or_details(client, monkeypatch, status, code):
    err = core.LLMError("Gemini rejected the API key in backend/.env (GEMINI_API_KEY): secret detail.")
    err.status_code = status
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream(error=err))
    resp = client.post("/api/llm", json=_body())
    assert resp.status_code == 502
    payload = resp.json()["error"]
    assert payload["code"] == code
    assert "GEMINI_API_KEY" not in payload["message"] and "secret" not in payload["message"]
    assert payload["requestId"] == resp.headers["x-request-id"]


def test_quota_and_overload_map_to_429_and_503(client, monkeypatch):
    quota = core.LLMError("quota"); quota.quota_exhausted = True; quota.status_code = 429
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream(error=quota))
    assert client.post("/api/llm", json=_body()).status_code == 429
    busy = core.LLMError("busy"); busy.retryable = True; busy.status_code = 503
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream(error=busy))
    assert client.post("/api/llm", json=_body()).status_code == 503


def test_rejects_empty_and_oversized_requests(client, monkeypatch):
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream())
    assert client.post("/api/llm", json={"mode": "research", "messages": []}).status_code == 400
    huge = {"mode": "research", "messages": [{"role": "user", "content": "x" * (llm_gateway.MAX_TOTAL_CHARS + 1)}]}
    assert client.post("/api/llm", json=huge).status_code == 413
    assert client.post("/api/llm", json={"mode": "other", "messages": [{"role": "user", "content": "hi"}]}).status_code == 422


def test_per_user_rate_limit(client, monkeypatch):
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream())
    monkeypatch.setattr(llm_gateway, "RATE_PER_MINUTE", 2)
    codes = [client.post("/api/llm", json=_body()).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_agent_mode_enforces_the_daily_allowance(client, monkeypatch):
    from services.free_tier import FreeTierLimitError

    def refuse(*args, **kwargs):
        raise FreeTierLimitError(500_000, 0)
    monkeypatch.setattr(llm_gateway, "action_allowance", refuse)
    monkeypatch.setattr(core, "_gemini_stream", _fake_stream())
    resp = client.post("/api/llm", json=_body("agent"))
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "quota_exhausted"


def test_search_uses_local_search_never_the_cloud(client, monkeypatch):
    import rag.web_search as ws
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    monkeypatch.setattr(ws, "_search_cloud", lambda *a, **k: pytest.fail("gateway must not call itself"))
    monkeypatch.setattr(ws, "_search_ddg", lambda q, n: [{"title": "T", "url": "https://x", "snippet": "S"}])
    resp = client.post("/api/search", json={"query": "stm32", "count": 3})
    assert resp.status_code == 200
    assert resp.json() == {"results": [{"title": "T", "url": "https://x", "description": "S"}]}


@pytest.mark.parametrize("code, retryable", [("provider_rejected", False), ("provider_failed", False), ("configuration_error", False), ("provider_unavailable", True)])
def test_desktop_client_retries_only_outages(code, retryable):
    import asyncio
    response = httpx.Response(502, json={"error": {"message": "m", "code": code, "requestId": "r"}})
    error = asyncio.run(core._gateway_response_error(response))
    assert error.retryable is retryable


def test_desktop_defaults_to_the_render_gateway(monkeypatch):
    import importlib
    monkeypatch.delenv("HARDCOREAI_PROXY_URL", raising=False)
    import rag.web_search as ws
    assert core.DEFAULT_CLOUD_URL == "https://hardcoreai.onrender.com"
    assert importlib.reload(ws).CLOUD_PROXY_URL == "https://hardcoreai.onrender.com"
