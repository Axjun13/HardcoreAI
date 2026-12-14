"""HardcoreAI AI gateway: /api/llm and /api/search for the desktop app.

Deployed as part of this backend on Render. The installed desktop app runs its
own local backend (builds, flashing, serial, debugging need the user's PC) and
sends only the model call here, with the user's Supabase access token. The
provider key (GEMINI_API_KEY) lives in this server's environment and never
reaches the desktop.

Contract (what llm/core.py's _gateway_* client expects):

* ``POST /api/llm`` ``{"mode": "research"|"agent", "messages": [...],
  "projectId"?, "agentRunId"?}`` streams OpenAI-style server-sent events
  (``data: {"choices":[{"delta":{"content":...}}],"model":...}`` then
  ``data: [DONE]``). Failures before the first token are a JSON envelope
  ``{"error": {"message", "code", "requestId"}}`` with an ``x-request-id``
  header; ``code`` tells the client whether a retry can help.
* ``POST /api/search`` ``{"query", "count"}`` returns
  ``{"results": [{"title", "url", "description"}]}``.

The gateway always calls the provider directly: it never forwards to another
gateway, so a misconfigured server cannot loop on itself.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from typing import AsyncIterator, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from core.security import get_current_user
from services.free_tier import FreeTierLimitError, action_allowance

log = logging.getLogger("hardcoreai.gateway")
router = APIRouter(tags=["AI gateway"])

MAX_MESSAGES = 400
MAX_TOTAL_CHARS = 2_000_000
RATE_PER_MINUTE = int(os.environ.get("GATEWAY_RATE_PER_MINUTE", "40"))

_rate_lock = threading.Lock()
_rate_log: dict[str, deque] = {}


def gateway_enabled() -> bool:
    if os.environ.get("HARDCOREAI_GATEWAY", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    from llm import core
    return bool(core.GEMINI_API_KEY)


def _rate_limited(user_id: str, bucket: str) -> bool:
    """Sliding one-minute window per user, so one account cannot drain the key."""
    now = time.monotonic()
    key = f"{bucket}:{user_id}"
    with _rate_lock:
        window = _rate_log.setdefault(key, deque())
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= RATE_PER_MINUTE:
            return True
        window.append(now)
        return False


def _error(status: int, code: str, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "code": code, "requestId": request_id}},
        headers={"x-request-id": request_id},
    )


def _provider_error(exc: Exception, request_id: str) -> JSONResponse:
    """Map a provider failure to a short public message and a retry hint."""
    log.warning("gateway %s provider error: %s", request_id, exc)
    status = int(getattr(exc, "status_code", 0) or 0)
    if getattr(exc, "quota_exhausted", False):
        return _error(429, "quota_exhausted", "HardcoreAI's AI quota is used up for now; try again later", request_id)
    if status in (401, 403):
        return _error(502, "provider_rejected", "The AI provider rejected the server's API key", request_id)
    if status == 404:
        return _error(502, "provider_rejected", "The server's AI model is not available", request_id)
    if getattr(exc, "retryable", False):
        return _error(503, "provider_unavailable", "The AI provider is busy; try again shortly", request_id)
    return _error(502, "provider_failed", "The AI provider could not complete the request", request_id)


class GatewayMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = ""


class LLMRequest(BaseModel):
    mode: Literal["research", "agent"] = "research"
    messages: list[GatewayMessage] = Field(default_factory=list)
    projectId: str | None = Field(default=None, max_length=64)
    agentRunId: str | None = Field(default=None, max_length=64)


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/api/llm")
async def gateway_llm(req: LLMRequest, user: dict = Depends(get_current_user)):
    from llm import core

    request_id = str(uuid.uuid4())
    user_id = str(user.get("id") or "")
    if not gateway_enabled():
        return _error(503, "configuration_error", "The AI gateway is not configured on this server", request_id)
    messages = [m.model_dump() for m in req.messages if m.content]
    if not messages or not any(m["role"] == "user" for m in messages):
        return _error(400, "invalid_request", "The request has no user message", request_id)
    if len(messages) > MAX_MESSAGES or sum(len(m["content"]) for m in messages) > MAX_TOTAL_CHARS:
        return _error(413, "request_too_large", "The conversation is too long for one request", request_id)
    if _rate_limited(user_id, "llm"):
        return _error(429, "rate_limited", "Too many AI requests in a minute; wait a moment", request_id)
    if req.mode == "agent":
        try:
            action_allowance(
                user_id,
                requested_tokens=core.MAX_TOKENS + sum(len(m["content"]) // 4 for m in messages),
            )
        except FreeTierLimitError:
            return _error(429, "quota_exhausted", "The daily free Action Mode limit is reached", request_id)

    # The desktop's project id means nothing here, so usage is kept per user.
    stream = core._gemini_stream(messages, provider="gemini", mode=req.mode, project_id=None)
    try:
        first = await stream.__anext__()
    except StopAsyncIteration:
        return _error(502, "provider_failed", "The AI provider returned an empty response", request_id)
    except core.LLMError as exc:
        return _provider_error(exc, request_id)

    model = core.GEMINI_MODEL

    async def body() -> AsyncIterator[str]:
        yield _sse({"model": model, "choices": [{"delta": {"content": first}}]})
        try:
            async for chunk in stream:
                yield _sse({"model": model, "choices": [{"delta": {"content": chunk}}]})
        except core.LLMError as exc:
            # Headers are sent; end the stream and let the client keep what it has.
            log.warning("gateway %s stream ended early: %s", request_id, exc)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"x-request-id": request_id, "Cache-Control": "no-cache"},
    )


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=400)
    count: int = Field(default=5, ge=1, le=10)
    agentRunId: str | None = Field(default=None, max_length=64)
    projectId: str | None = Field(default=None, max_length=64)


def _brave_search(query: str, count: int, key: str) -> list[dict]:
    import httpx

    resp = httpx.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": count},
        headers={"Accept": "application/json", "X-Subscription-Token": key},
        timeout=15.0,
    )
    resp.raise_for_status()
    hits = (resp.json().get("web") or {}).get("results") or []
    return [
        {"title": h.get("title", ""), "url": h.get("url", ""), "description": h.get("description", "")}
        for h in hits[:count]
    ]


@router.post("/api/search")
def gateway_search(req: SearchRequest, user: dict = Depends(get_current_user)):
    from rag.web_search import _search_ddg

    request_id = str(uuid.uuid4())
    if _rate_limited(str(user.get("id") or ""), "search"):
        return _error(429, "rate_limited", "Too many searches in a minute; wait a moment", request_id)
    key = os.environ.get("BRAVE_SEARCH_API_KEY", "").strip()
    if key:
        try:
            return {"results": _brave_search(req.query, req.count, key)}
        except Exception as exc:  # fall back to the key-less search below
            log.warning("gateway %s Brave search failed: %s", request_id, exc)
    # Never the cloud search here: that would call this endpoint again.
    hits = _search_ddg(req.query, req.count)
    if hits and hits[0].get("error"):
        log.warning("gateway %s search failed: %s", request_id, hits[0]["error"])
        return _error(502, "search_failed", "Web search is unavailable right now", request_id)
    return {
        "results": [
            {"title": h.get("title", ""), "url": h.get("url", ""), "description": h.get("snippet", "")}
            for h in hits
        ]
    }
