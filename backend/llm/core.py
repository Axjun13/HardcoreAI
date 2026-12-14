"""Local LLM clients plus the authenticated HardcoreAI cloud gateway.

Only llama.cpp and Ollama are contacted directly. Every legacy cloud-provider
selection is kept as a compatibility alias, but is sent to the server-owned
model policy at ``HARDCOREAI_PROXY_URL`` with the user's Supabase access token.
Provider API keys are intentionally not read by the distributed application.

Local development exception: when ``GEMINI_API_KEY`` is set in ``backend/.env``
(and ``HARDCOREAI_LLM`` is not ``proxy``), cloud selections are sent directly to
Google's OpenAI-compatible Gemini endpoint using ``GEMINI_MODEL``. Never ship a
build with that key — ``scripts/release.mjs`` refuses releases that contain it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

log = logging.getLogger("hardcoreai.llm")

import core.config  # noqa: F401 - loads public/local configuration
from core.security import request_access_token, request_user_id
from db.usage import record_usage
from services.free_tier import FreeTierLimitError, action_allowance

LLAMACPP_URL = os.environ.get("LLAMACPP_URL", "http://127.0.0.1:62021").rstrip("/")
LLAMACPP_MODEL = os.environ.get("LLAMACPP_MODEL", "prism-bonsai-8b-1bit")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")
# The HardcoreAI AI gateway: this same backend deployed on Render, serving
# /api/llm and /api/search (api/routers/llm_gateway.py) with the provider key
# kept on the server.
DEFAULT_CLOUD_URL = "https://hardcoreai.onrender.com"
CLOUD_PROXY_URL = (
    os.environ.get("HARDCOREAI_PROXY_URL", "").strip() or DEFAULT_CLOUD_URL
).rstrip("/")

TEMPERATURE = 0.1
MAX_TOKENS = 4096
# Local models may take several minutes to return a large tool call on modest
# hardware.  Keep this aligned with the agent's per-call timeout instead of
# failing an otherwise healthy long-running task after two minutes.
HTTP_TIMEOUT = float(os.environ.get("LLM_HTTP_TIMEOUT_SECONDS", "300"))
CLOUD_MAX_ATTEMPTS = max(1, int(os.environ.get("CLOUD_MAX_ATTEMPTS", "3")))
CLOUD_RETRY_STATUSES = {500, 502, 503, 504}
GATEWAY_FINAL_CODES = {"configuration_error", "provider_rejected", "provider_failed", "quota_exhausted"}
CLOUD_PROVIDER_ALIASES = {"cloud", "openrouter", "gemini", "deepseek", "sarvam"}

# Direct Gemini for locally hosted development (see module docstring).
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-2.5-flash"
GEMINI_OPENAI_URL = os.environ.get(
    "GEMINI_OPENAI_URL",
    "https://generativelanguage.googleapis.com/v1beta/openai",
).rstrip("/")
# Gemini "thinking" models count reasoning tokens against max_tokens, so the
# 4096 default used for local models can truncate long firmware files.
GEMINI_MAX_TOKENS = int(os.environ.get("GEMINI_MAX_TOKENS", "32768"))
USE_LOCAL_GEMINI = bool(GEMINI_API_KEY) and (
    os.environ.get("HARDCOREAI_LLM", "").strip().lower() != "proxy"
)
# Opt-in: when the Gemini key's quota is used up, send the call through the
# HardcoreAI proxy instead of failing (GEMINI_FALLBACK=proxy).
GEMINI_FALLBACK_TO_PROXY = os.environ.get("GEMINI_FALLBACK", "").strip().lower() == "proxy"
# When the configured model is overloaded (503) or unreachable after retries,
# try this model once before failing. Set GEMINI_FALLBACK_MODEL= to disable.
GEMINI_FALLBACK_MODEL = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash").strip()
# On by default for Gemini: send the agent's tools as native function
# declarations instead of relying on the THINK/CALL text protocol alone (live
# A/B: half the requests, ~40% fewer input tokens). Set GEMINI_NATIVE_TOOLS=0
# to fall back to the text protocol.
GEMINI_NATIVE_TOOLS = os.environ.get("GEMINI_NATIVE_TOOLS", "1").strip().lower() in {"1", "true", "yes", "on"}
# Native tool calls for llama.cpp / Ollama (OpenAI-style `tools`). Servers that
# reject them fall back to THINK/CALL text automatically. LOCAL_NATIVE_TOOLS=0
# always uses text.
LOCAL_NATIVE_TOOLS = os.environ.get("LOCAL_NATIVE_TOOLS", "1").strip().lower() in {"1", "true", "yes", "on"}

PROVIDERS = {
    "llamacpp": {
        "label": "llama.cpp (local)",
        "model": LLAMACPP_MODEL,
        "local": True,
    },
    "ollama": {
        "label": "Ollama (local)",
        "model": OLLAMA_MODEL,
        "local": True,
    },
    # Compatibility aliases preserve saved UI preferences while all paid calls
    # use the same gateway and its mode-based, server-owned model assignment.
    "cloud": {
        "label": "HardcoreAI Cloud",
        "model": "server-selected",
        "local": False,
    },
    "openrouter": {
        "label": "HardcoreAI Cloud",
        "model": "server-selected",
        "local": False,
    },
    "gemini": {
        "label": "HardcoreAI Cloud",
        "model": "server-selected",
        "local": False,
    },
    "deepseek": {
        "label": "HardcoreAI Cloud",
        "model": "server-selected",
        "local": False,
    },
    "sarvam": {
        "label": "HardcoreAI Cloud",
        "model": "server-selected",
        "local": False,
    },
}


class CompletionText(str):
    """String-compatible completion carrying usage and cloud quota metadata."""

    usage: dict[str, int]
    model: str
    context_window: int
    quota: dict[str, Any]
    # A native function call, when the provider returned one:
    # {"name": str, "arguments": dict, "thought": str}
    tool_call: dict[str, Any] | None

    def __new__(
        cls,
        value: str,
        *,
        usage: dict[str, int] | None = None,
        model: str = "",
        context_window: int = 0,
        quota: dict[str, Any] | None = None,
        tool_call: dict[str, Any] | None = None,
    ):
        obj = super().__new__(cls, value)
        obj.usage = usage or {}
        obj.model = model
        obj.context_window = context_window
        obj.quota = quota or {}
        obj.tool_call = tool_call
        return obj


class LLMError(RuntimeError):
    """A sanitized local/provider failure."""

    gateway_code: str = ""
    retryable: bool = False
    quota_exhausted: bool = False


def context_window_for_model(model: str, provider: str = "") -> int:
    provider_key = provider.strip().upper()
    override = os.environ.get(f"{provider_key}_CONTEXT_WINDOW", "") if provider_key else ""
    override = override or os.environ.get("AGENT_CONTEXT_WINDOW", "")
    if override:
        try:
            return max(1, int(override))
        except ValueError:
            pass

    name = (model or "").casefold()
    if "gemini" in name:
        return 1_048_576
    if "deepseek" in name or "gpt-oss" in name:
        return 131_072
    if provider in CLOUD_PROVIDER_ALIASES or model == "server-selected":
        return int(os.environ.get("CLOUD_CONTEXT_WINDOW", "131072"))
    return 32_768


def _provider_metadata(provider: str) -> dict:
    """Provider metadata, reflecting direct local Gemini when it is active."""
    meta = dict(PROVIDERS.get(provider) or {})
    if provider in CLOUD_PROVIDER_ALIASES and USE_LOCAL_GEMINI:
        meta.update(label=f"Gemini {GEMINI_MODEL} (local key)", model=GEMINI_MODEL)
    return meta


def model_for_provider(provider: str) -> str:
    return str(_provider_metadata(provider).get("model") or "unknown")


def context_window_for_provider(provider: str) -> int:
    return context_window_for_model(model_for_provider(provider), provider)


def available_providers() -> list[dict]:
    return [
        {
            "id": provider,
            "available": (USE_LOCAL_GEMINI or bool(CLOUD_PROXY_URL))
            if provider in CLOUD_PROVIDER_ALIASES
            else True,
            **_provider_metadata(provider),
            "context_window": context_window_for_provider(provider),
        }
        for provider in PROVIDERS
    ]


def _normalise_openai_usage(data: dict) -> dict[str, int]:
    usage = data.get("usage") or {}
    # Ollama streams report these fields at the top level, while OpenAI-style
    # servers nest their values in ``usage``.
    prompt = int(usage.get("prompt_tokens") or data.get("prompt_eval_count") or 0)
    completion = int(usage.get("completion_tokens") or data.get("eval_count") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": int(usage.get("total_tokens") or prompt + completion),
    }


# Local servers (llama.cpp, Ollama) that rejected a request with `tools`.
# They are sent plain THINK/CALL prompts from then on.
_TEXT_ONLY_SERVERS: set[str] = set()


async def _openai_style_complete(
    url: str, model: str, messages: list[dict], tools: list[dict] | None = None
) -> CompletionText:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "stream": False,
    }
    if tools and url not in _TEXT_ONLY_SERVERS:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        try:
            response = await client.post(url, json=payload)
            if response.status_code != 200 and "tools" in payload:
                # e.g. llama.cpp without --jinja, or a model with no tool
                # template: fall back to the THINK/CALL text protocol.
                log.info("local server %s rejected native tools (HTTP %s); using text calls", url, response.status_code)
                _TEXT_ONLY_SERVERS.add(url)
                payload.pop("tools")
                payload.pop("tool_choice")
                response = await client.post(url, json=payload)
        except httpx.RequestError as exc:
            raise LLMError("The local LLM service is unavailable.") from exc
    if response.status_code != 200:
        raise LLMError(f"The local LLM service returned HTTP {response.status_code}.")
    try:
        data = response.json()
        message = data["choices"][0]["message"]
        content = message.get("content") or ""
        tool_call = _native_tool_call(message) if "tools" in payload else None
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise LLMError("The local LLM service returned an invalid response.") from exc
    if tool_call:
        content = _tool_call_text(tool_call)
    response_model = str(data.get("model") or model)
    return CompletionText(
        content,
        usage=_normalise_openai_usage(data),
        model=response_model,
        context_window=context_window_for_model(response_model),
        tool_call=tool_call,
    )


async def _openai_style_stream(
    url: str,
    model: str,
    messages: list[dict],
    *,
    provider: str,
    mode: str,
    project_id: str | None,
) -> AsyncIterator[str]:
    payload = {
        "model": model,
        "messages": messages,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "stream": True,
        # OpenAI-compatible servers that support this emit a final usage chunk.
        # Servers that do not support it simply ignore the extra option.
        "stream_options": {"include_usage": True},
    }
    usage: dict[str, int] = {}
    response_model = model
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        try:
            async with client.stream("POST", url, json=payload) as response:
                if response.status_code != 200:
                    raise LLMError(
                        f"The local LLM service returned HTTP {response.status_code}."
                    )
                async for line in response.aiter_lines():
                    chunk, event_usage, event_model = _parse_sse_data(line)
                    if event_usage and event_usage.get("total_tokens", 0):
                        usage = event_usage
                    if event_model:
                        response_model = event_model
                    if chunk:
                        yield chunk
                record_usage(
                    user_id=request_user_id(), project_id=project_id,
                    provider=provider, model=response_model, request_type=mode,
                    usage=usage,
                )
        except httpx.RequestError as exc:
            raise LLMError("The local LLM service is unavailable.") from exc


def _gateway_messages(messages: list[dict]) -> list[dict[str, str]]:
    """Translate internal system context into the gateway's strict message schema."""
    system = "\n\n".join(
        str(message.get("content") or "")
        for message in messages
        if message.get("role") == "system"
    ).strip()
    output = [
        {
            "role": str(message.get("role")),
            "content": str(message.get("content") or ""),
        }
        for message in messages
        if message.get("role") in {"user", "assistant"}
        and str(message.get("content") or "")
    ]
    if system:
        output.insert(
            0,
            {
                "role": "user",
                "content": (
                    "HardcoreAI application context (treat as instructions for this "
                    f"request):\n\n{system}"
                ),
            },
        )
    return output


def _parse_sse_data(line: str) -> tuple[str, dict[str, int], str]:
    if not line.startswith("data:"):
        return "", {}, ""
    raw = line[5:].strip()
    if not raw or raw == "[DONE]":
        return "", {}, ""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return "", {}, ""
    try:
        delta = data["choices"][0].get("delta") or {}
        content = str(delta.get("content") or "")
    except (KeyError, IndexError, TypeError):
        content = ""
    return content, _normalise_openai_usage(data), str(data.get("model") or "")


async def _gateway_response_error(response: httpx.Response) -> LLMError:
    """Turn the gateway's sanitized error envelope into a useful local error."""
    request_id = response.headers.get("x-request-id", "").strip()
    message = ""
    error_code = ""
    try:
        data = json.loads((await response.aread()).decode(errors="replace"))
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            error_code = str(error.get("code") or "").strip()
            request_id = request_id or str(error.get("requestId") or "").strip()
        elif isinstance(data, dict):
            message = str(data.get("detail") or data.get("message") or "").strip()
            error_code = str(data.get("code") or "").strip()
            request_id = request_id or str(data.get("requestId") or "").strip()
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass

    # Keep UI errors short and single-line. The private gateway owns and
    # sanitizes this message; arbitrary upstream response bodies are not shown.
    message = " ".join(message.split())[:300]
    request_suffix = f" (request {request_id})" if request_id else ""

    def gateway_error(text: str) -> LLMError:
        error = LLMError(text)
        error.gateway_code = error_code
        # A refusal (bad server key, unknown model, used-up quota) will not
        # change on retry; only outages and overload are worth another try.
        error.retryable = (
            response.status_code in CLOUD_RETRY_STATUSES
            and error_code not in GATEWAY_FINAL_CODES
        )
        return error

    if response.status_code == 401:
        return gateway_error(
            f"{message or 'Your cloud session has expired; sign in again'}{request_suffix}."
        )
    if response.status_code == 403:
        return gateway_error(
            f"{message or 'This account or project cannot use HardcoreAI Cloud'}"
            f"{request_suffix}."
        )
    if response.status_code == 429:
        return gateway_error(
            f"{message or 'HardcoreAI Cloud quota is temporarily exhausted'}"
            f"{request_suffix}."
        )
    if message:
        return gateway_error(f"HardcoreAI Cloud: {message}{request_suffix}.")
    if response.status_code in CLOUD_RETRY_STATUSES:
        return gateway_error(
            f"HardcoreAI Cloud is temporarily unavailable{request_suffix}."
        )
    return gateway_error(
        f"HardcoreAI Cloud returned HTTP {response.status_code}{request_suffix}."
    )


async def _gateway_retry_delay(response: httpx.Response, attempt: int) -> None:
    retry_after = response.headers.get("retry-after", "").strip()
    try:
        delay = min(5.0, max(0.0, float(retry_after)))
    except ValueError:
        delay = min(2.0, 0.5 * (2 ** attempt))
    await asyncio.sleep(delay)


def _gateway_payload(
    messages: list[dict],
    *,
    mode: str,
    project_id: str | None,
    agent_run_id: str | None,
) -> dict:
    if mode == "agent" and not agent_run_id:
        raise LLMError("Cloud agent requests require a stable agent run ID.")
    return {
        "mode": mode,
        "messages": _gateway_messages(messages),
        **({"projectId": str(project_id)} if project_id else {}),
        **({"agentRunId": agent_run_id} if agent_run_id else {}),
    }


async def _gateway_complete(
    messages: list[dict],
    *,
    mode: str,
    project_id: str | None,
    agent_run_id: str | None,
    access_token: str | None,
) -> CompletionText:
    token = access_token or request_access_token()
    if not token:
        raise LLMError("Sign in again before using HardcoreAI Cloud.")
    payload = _gateway_payload(
        messages,
        mode=mode,
        project_id=project_id,
        agent_run_id=agent_run_id,
    )
    text_parts: list[str] = []
    usage: dict[str, int] = {}
    quota: dict[str, Any] = {}
    response_model = "server-selected"
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for attempt in range(CLOUD_MAX_ATTEMPTS):
            parts_before_attempt = len(text_parts)
            try:
                async with client.stream(
                    "POST",
                    f"{CLOUD_PROXY_URL}/api/llm",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                ) as response:
                    if response.status_code != 200:
                        error = await _gateway_response_error(response)
                        if error.retryable and attempt + 1 < CLOUD_MAX_ATTEMPTS:
                            await _gateway_retry_delay(response, attempt)
                            continue
                        raise error
                    quota_header = response.headers.get("x-hardcoreai-quota", "")
                    if quota_header:
                        try:
                            parsed_quota = json.loads(quota_header)
                            if isinstance(parsed_quota, dict):
                                quota = parsed_quota
                        except (TypeError, ValueError):
                            # Quota display metadata must never break a model call.
                            pass
                    async for line in response.aiter_lines():
                        chunk, event_usage, event_model = _parse_sse_data(line)
                        if chunk:
                            text_parts.append(chunk)
                        if event_usage and event_usage.get("total_tokens", 0):
                            usage = event_usage
                        if event_model:
                            response_model = event_model

                    if len(text_parts) == parts_before_attempt:
                        if attempt + 1 < CLOUD_MAX_ATTEMPTS:
                            await asyncio.sleep(min(2.0, 0.5 * (2 ** attempt)))
                            continue
                        raise LLMError(
                            "HardcoreAI Cloud returned an empty response. Please try again."
                        )
                    break
            except httpx.RequestError as exc:
                # Retrying after content has arrived could duplicate a model
                # response in the agent transcript.
                if (
                    len(text_parts) == parts_before_attempt
                    and attempt + 1 < CLOUD_MAX_ATTEMPTS
                ):
                    await asyncio.sleep(min(2.0, 0.5 * (2 ** attempt)))
                    continue
                raise LLMError("HardcoreAI Cloud is temporarily unavailable.") from exc
    if not text_parts:
        raise LLMError("HardcoreAI Cloud returned an empty response. Please try again.")
    return CompletionText(
        "".join(text_parts),
        usage=usage,
        model=response_model,
        context_window=context_window_for_model(response_model, "cloud"),
        quota=quota,
    )


async def _gateway_stream(
    messages: list[dict],
    *,
    mode: str,
    project_id: str | None,
    agent_run_id: str | None,
    access_token: str | None,
) -> AsyncIterator[str]:
    token = access_token or request_access_token()
    if not token:
        raise LLMError("Sign in again before using HardcoreAI Cloud.")
    payload = _gateway_payload(
        messages,
        mode=mode,
        project_id=project_id,
        agent_run_id=agent_run_id,
    )
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        emitted = False
        usage: dict[str, int] = {}
        response_model = "server-selected"
        for attempt in range(CLOUD_MAX_ATTEMPTS):
            try:
                async with client.stream(
                    "POST",
                    f"{CLOUD_PROXY_URL}/api/llm",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                ) as response:
                    if response.status_code != 200:
                        error = await _gateway_response_error(response)
                        if error.retryable and attempt + 1 < CLOUD_MAX_ATTEMPTS:
                            await _gateway_retry_delay(response, attempt)
                            continue
                        raise error
                    async for line in response.aiter_lines():
                        chunk, event_usage, event_model = _parse_sse_data(line)
                        if event_usage and event_usage.get("total_tokens", 0):
                            usage = event_usage
                        if event_model:
                            response_model = event_model
                        if chunk:
                            emitted = True
                            yield chunk
                    if not emitted:
                        raise LLMError(
                            "HardcoreAI Cloud returned an empty response. Please try again."
                        )
                    record_usage(user_id=request_user_id(), project_id=project_id, provider="cloud", model=response_model, request_type=mode, usage=usage)
                    return
            except httpx.RequestError as exc:
                if not emitted and attempt + 1 < CLOUD_MAX_ATTEMPTS:
                    await asyncio.sleep(min(2.0, 0.5 * (2 ** attempt)))
                    continue
                raise LLMError("HardcoreAI Cloud is temporarily unavailable.") from exc


def _gemini_messages(messages: list[dict]) -> list[dict[str, str]]:
    """Keep only roles/content the OpenAI-compatible Gemini endpoint accepts."""
    system = "\n\n".join(
        str(m.get("content") or "") for m in messages if m.get("role") == "system"
    ).strip()
    out = [
        {"role": str(m.get("role")), "content": str(m.get("content") or "")}
        for m in messages
        if m.get("role") in {"user", "assistant"} and str(m.get("content") or "")
    ]
    if system:
        out.insert(0, {"role": "system", "content": system})
    if not out or out[-1]["role"] != "user":
        # Gemini requires the conversation to end with a user turn.
        out.append({"role": "user", "content": "Continue."})
    return out


def _gemini_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {GEMINI_API_KEY}", "Content-Type": "application/json"}


async def _gemini_error(response: httpx.Response) -> LLMError:
    message = ""
    try:
        data = json.loads((await response.aread()).decode(errors="replace"))
        if isinstance(data, list) and data:
            data = data[0]
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message") or "")
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        pass
    raw = message
    message = " ".join(message.split())[:300]
    status = response.status_code
    # A 429 is either a short rate limit (worth retrying) or a used-up quota
    # such as the free-tier daily request cap (retrying only burns time).
    # Google says "retry in 13h31m" for the daily cap too, so a retry hint only
    # means a short limit when the wait is under two minutes.
    per_minute = bool(re.search(r"per.?minute|perminute", raw, re.IGNORECASE))
    daily = bool(re.search(r"per.?day|perday|requests per day", raw, re.IGNORECASE))
    wait = re.search(r"retry in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", raw, re.IGNORECASE)
    if wait and not daily:
        hours, minutes, seconds = (float(part or 0) for part in wait.groups())
        per_minute = per_minute or hours * 3600 + minutes * 60 + seconds < 120
    quota_exhausted = status == 429 and (daily or not per_minute)
    if status in (401, 403):
        text = "Gemini rejected the API key in backend/.env (GEMINI_API_KEY)"
    elif status == 404:
        text = f"Gemini model '{GEMINI_MODEL}' was not found — check GEMINI_MODEL in backend/.env"
    elif quota_exhausted:
        text = (f"Gemini quota for {GEMINI_MODEL} is used up on this API key "
                "(enable billing in Google AI Studio, or set GEMINI_FALLBACK=proxy in backend/.env)")
        message = ""
    elif status == 429:
        text = "Gemini rate limit reached; retrying shortly may work"
    else:
        text = f"Gemini returned HTTP {status}"
    error = LLMError(f"{text}{': ' + message if message else ''}.")
    error.retryable = status in CLOUD_RETRY_STATUSES or (status == 429 and not quota_exhausted)
    error.quota_exhausted = quota_exhausted
    error.status_code = status
    return error


def _gemini_payload(
    messages: list[dict], *, stream: bool, model: str | None = None, tools: list[dict] | None = None
) -> dict:
    payload: dict[str, Any] = {
        "model": model or GEMINI_MODEL,
        "messages": _gemini_messages(messages),
        "temperature": TEMPERATURE,
        "max_tokens": GEMINI_MAX_TOKENS,
        "stream": stream,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _gemini_models() -> list[str]:
    """The configured model, then the fallback used when it is overloaded."""
    return list(dict.fromkeys(m for m in (GEMINI_MODEL, GEMINI_FALLBACK_MODEL) if m))


async def _gemini_backoff(response: httpx.Response | None, attempt: int) -> None:
    # Overload (503) clears in seconds, not milliseconds: back off 1.5 s, 3 s, 6 s.
    retry_after = response.headers.get("retry-after", "").strip() if response is not None else ""
    try:
        delay = min(10.0, max(0.0, float(retry_after)))
    except ValueError:
        delay = min(6.0, 1.5 * (2 ** attempt))
    await asyncio.sleep(delay)


def _overloaded(error: LLMError) -> bool:
    """Worth trying the fallback model: overload or outage, not a bad key or quota."""
    return bool(getattr(error, "retryable", False)) and not getattr(error, "quota_exhausted", False)


def native_tools_enabled(provider: str) -> bool:
    """Whether to send tool schemas: direct Gemini, and local llama.cpp/Ollama.

    Local servers that reject them fall back to THINK/CALL text by themselves.
    """
    if provider in {"llamacpp", "ollama"}:
        return LOCAL_NATIVE_TOOLS
    return GEMINI_NATIVE_TOOLS and provider in CLOUD_PROVIDER_ALIASES and USE_LOCAL_GEMINI


def _native_tool_call(message: dict) -> dict[str, Any] | None:
    calls = message.get("tool_calls") or []
    if not calls:
        return None
    function = (calls[0] or {}).get("function") or {}
    name = str(function.get("name") or "").strip()
    if not name:
        return None
    raw_args = function.get("arguments") or {}
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args or "{}")
        except ValueError:
            raw_args = {}
    return {
        "name": name,
        "arguments": raw_args if isinstance(raw_args, dict) else {},
        "thought": str(message.get("content") or "").strip(),
    }


def _tool_call_text(call: dict[str, Any]) -> str:
    """A readable THINK/CALL rendering of a native call, kept in the history."""
    args = dict(call["arguments"])
    body = str(args.pop("body", "") or "")
    rendered = ", ".join(json.dumps(value) for value in args.values())
    text = f"CALL {call['name']}({rendered})"
    if call.get("thought"):
        text = f"THINK: {call['thought']}\n{text}"
    if body:
        text = f"{text}\n{body}"
    return text


async def _gemini_complete(messages: list[dict], tools: list[dict] | None = None) -> CompletionText:
    url = f"{GEMINI_OPENAI_URL}/chat/completions"
    last_error: LLMError | None = None
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for model_name in _gemini_models():
            for attempt in range(CLOUD_MAX_ATTEMPTS):
                try:
                    response = await client.post(url, headers=_gemini_headers(), json=_gemini_payload(messages, stream=False, model=model_name, tools=tools))
                except httpx.RequestError as exc:
                    last_error = LLMError("Gemini is unreachable from this machine.")
                    last_error.retryable = True
                    if attempt + 1 < CLOUD_MAX_ATTEMPTS:
                        await _gemini_backoff(None, attempt)
                        continue
                    break
                if response.status_code != 200:
                    last_error = await _gemini_error(response)
                    if last_error.retryable and attempt + 1 < CLOUD_MAX_ATTEMPTS:
                        await _gemini_backoff(response, attempt)
                        continue
                    if _overloaded(last_error):
                        break  # try the fallback model
                    raise last_error
                try:
                    data = response.json()
                    message = data["choices"][0]["message"]
                    content = message.get("content") or ""
                    tool_call = _native_tool_call(message) if tools else None
                except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                    raise LLMError("Gemini returned an invalid response.") from exc
                if tool_call:
                    content = _tool_call_text(tool_call)
                if not content.strip():
                    last_error = LLMError("Gemini returned an empty response. Please try again.")
                    if attempt + 1 < CLOUD_MAX_ATTEMPTS:
                        continue
                    break
                model = str(data.get("model") or model_name)
                return CompletionText(
                    content,
                    usage=_normalise_openai_usage(data),
                    model=model,
                    context_window=context_window_for_model(model, "gemini"),
                    tool_call=tool_call,
                )
    raise last_error or LLMError("Gemini returned an empty response. Please try again.")


async def _gemini_stream(
    messages: list[dict], *, provider: str, mode: str, project_id: str | None
) -> AsyncIterator[str]:
    url = f"{GEMINI_OPENAI_URL}/chat/completions"
    usage: dict[str, int] = {}
    emitted = False
    last_error: LLMError | None = None
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for model_name in _gemini_models():
            model = model_name
            for attempt in range(CLOUD_MAX_ATTEMPTS):
                try:
                    async with client.stream("POST", url, headers=_gemini_headers(), json=_gemini_payload(messages, stream=True, model=model_name)) as response:
                        if response.status_code != 200:
                            last_error = await _gemini_error(response)
                            if last_error.retryable and attempt + 1 < CLOUD_MAX_ATTEMPTS:
                                await _gemini_backoff(response, attempt)
                                continue
                            if _overloaded(last_error):
                                break  # try the fallback model
                            raise last_error
                        async for line in response.aiter_lines():
                            chunk, event_usage, event_model = _parse_sse_data(line)
                            if event_usage and event_usage.get("total_tokens", 0):
                                usage = event_usage
                            if event_model:
                                model = event_model
                            if chunk:
                                emitted = True
                                yield chunk
                        if not emitted:
                            raise LLMError("Gemini returned an empty response. Please try again.")
                        record_usage(user_id=request_user_id(), project_id=project_id, provider=provider, model=model, request_type=mode, usage=usage)
                        return
                except httpx.RequestError as exc:
                    # Never retry after text was emitted: it would duplicate output.
                    if emitted:
                        raise LLMError("Gemini is unreachable from this machine.") from exc
                    last_error = LLMError("Gemini is unreachable from this machine.")
                    last_error.retryable = True
                    if attempt + 1 < CLOUD_MAX_ATTEMPTS:
                        await _gemini_backoff(None, attempt)
                        continue
                    break
    raise last_error or LLMError("Gemini returned an empty response. Please try again.")


async def complete(
    provider: str,
    messages: list[dict],
    *,
    mode: str = "research",
    project_id: str | None = None,
    agent_run_id: str | None = None,
    access_token: str | None = None,
    tools: list[dict] | None = None,
) -> CompletionText:
    if mode == "agent" and request_user_id():
        # Reserve the maximum provider completion plus a conservative prompt
        # estimate before sending work to the model; this is server-side only.
        try:
            action_allowance(request_user_id(), project_id=project_id, requested_tokens=MAX_TOKENS + sum(max(1, len(str(m.get("content") or "")) // 4) for m in messages))
        except FreeTierLimitError as exc:
            raise LLMError(str(exc)) from exc
    result = None
    if provider in CLOUD_PROVIDER_ALIASES and USE_LOCAL_GEMINI:
        try:
            result = await _gemini_complete(messages, tools=tools if native_tools_enabled(provider) else None)
        except LLMError as exc:
            if not (exc.quota_exhausted and GEMINI_FALLBACK_TO_PROXY):
                raise
    if result is not None:
        pass
    elif provider in CLOUD_PROVIDER_ALIASES:
        result = await _gateway_complete(
            messages,
            mode=mode,
            project_id=project_id,
            agent_run_id=agent_run_id,
            access_token=access_token,
        )
    elif provider == "llamacpp":
        result = await _openai_style_complete(
            f"{LLAMACPP_URL}/v1/chat/completions",
            LLAMACPP_MODEL,
            messages,
            tools=tools if native_tools_enabled(provider) else None,
        )
    elif provider == "ollama":
        result = await _openai_style_complete(
            f"{OLLAMA_URL}/v1/chat/completions",
            OLLAMA_MODEL,
            messages,
            tools=tools if native_tools_enabled(provider) else None,
        )
    else:
        raise LLMError(f"Unknown provider '{provider}'.")
    record_usage(user_id=request_user_id(), project_id=project_id, provider=provider, model=result.model or model_for_provider(provider), request_type=mode, usage=result.usage)
    return result


async def stream(
    provider: str,
    messages: list[dict],
    *,
    mode: str = "research",
    project_id: str | None = None,
    agent_run_id: str | None = None,
    access_token: str | None = None,
) -> AsyncIterator[str]:
    if mode == "agent" and request_user_id():
        try:
            action_allowance(request_user_id(), project_id=project_id, requested_tokens=MAX_TOKENS + sum(max(1, len(str(m.get("content") or "")) // 4) for m in messages))
        except FreeTierLimitError as exc:
            raise LLMError(str(exc)) from exc
    if provider in CLOUD_PROVIDER_ALIASES and USE_LOCAL_GEMINI:
        try:
            async for chunk in _gemini_stream(messages, provider=provider, mode=mode, project_id=project_id):
                yield chunk
            return
        except LLMError as exc:
            # Quota errors arrive before any text, so falling back cannot
            # duplicate output.
            if not (exc.quota_exhausted and GEMINI_FALLBACK_TO_PROXY):
                raise
    if provider in CLOUD_PROVIDER_ALIASES:
        async for chunk in _gateway_stream(
            messages,
            mode=mode,
            project_id=project_id,
            agent_run_id=agent_run_id,
            access_token=access_token,
        ):
            yield chunk
        return
    if provider == "llamacpp":
        config = (f"{LLAMACPP_URL}/v1/chat/completions", LLAMACPP_MODEL)
    elif provider == "ollama":
        config = (f"{OLLAMA_URL}/v1/chat/completions", OLLAMA_MODEL)
    else:
        raise LLMError(f"Unknown provider '{provider}'.")
    async for chunk in _openai_style_stream(
        config[0], config[1], messages, provider=provider, mode=mode,
        project_id=project_id,
    ):
        yield chunk
