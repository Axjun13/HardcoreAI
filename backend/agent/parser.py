"""The HardcoreAI agent: a C-style tool-calling loop over the workbench.

Adapted from the project's tool-calling reference (THINK / CALL protocol, no
JSON). The agent runs in two isolated phases, each with its own fresh context
window:

  Phase 1 — WIRING:  the model sees the problem statement, the placed
                     components and their pins, the current wires, and the
                     component catalogue. It places parts and draws wires.
  Phase 2 — CODING:  a brand-new context. The model sees the same problem plus
                     the *finished* netlist, and writes firmware into src/main.c.

Tools mutate Supabase directly through the same helpers the REST API uses
(`write_workbench`, code-file upsert), so the database stays the single source
of truth and the frontend just re-fetches when the agent finishes.

Why C-style calls instead of JSON: small/local models (the llama.cpp Prism
Bonsai 1-bit quant in particular) produce `CALL name("a", b)` far more reliably
than nested JSON, and it costs fewer tokens.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable
import re

_log = logging.getLogger(__name__)
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
# ---------------------------------------------------------------------------
# 1. PARSE ERRORS + C-STYLE CALL PARSER
# ---------------------------------------------------------------------------


class ParseError(Exception):
    """A CALL line could not be parsed into a known tool invocation."""


# Backslash-escape translations inside a quoted string argument.
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}


def _tokenize(args_str: str) -> list[Any]:
    """Split a C-style arg list into Python values.

    Handles "double-quoted strings" with backslash escapes, bare tokens
    separated by commas, and coerces bare ints/floats/bools/None. A `key: value`
    prefix (some models emit named args) is stripped down to the value.
    """
    tokens: list[Any] = []
    i, n = 0, len(args_str)
    while i < n:
        while i < n and args_str[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        if args_str[i] == '"':
            # Check for triple quotes
            is_triple = False
            if i + 2 < n and args_str[i+1] == '"' and args_str[i+2] == '"':
                is_triple = True
                i += 3
            else:
                i += 1
            
            parts: list[str] = []
            while i < n:
                if is_triple:
                    if args_str[i] == '"' and i + 2 < n and args_str[i+1] == '"' and args_str[i+2] == '"':
                        i += 3
                        break
                else:
                    if args_str[i] == '"':
                        i += 1
                        break
                
                if args_str[i] == "\\" and i + 1 < n:
                    if is_triple:
                        parts.append("\\")
                        parts.append(args_str[i+1])
                    else:
                        nxt = args_str[i + 1]
                        # Known escapes and \" \\ are decoded; anything else
                        # keeps its backslash, so regexes like \d survive.
                        parts.append(_ESCAPES.get(nxt, nxt if nxt in '"\\' else "\\" + nxt))
                    i += 2
                else:
                    parts.append(args_str[i])
                    i += 1
            tokens.append("".join(parts))
        else:
            start = i
            depth = 0
            # Bare token runs until a top-level comma or close paren.
            while i < n:
                ch = args_str[i]
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    if depth == 0:
                        break
                    depth -= 1
                elif ch == "," and depth == 0:
                    break
                i += 1
            raw = args_str[start:i].strip()
            colon = raw.find(":")
            if colon != -1:
                key = raw[:colon].strip()
                if key and " " not in key and not key[:1].isdigit():
                    raw = raw[colon + 1:].strip().strip('"').strip("'")
            tokens.append(_coerce(raw))
    return tokens


def _coerce(raw: str) -> Any:
    """Best-effort cast of a bare token to bool/int/float/None, else keep str."""
    if len(raw) >= 2 and raw[1] == ":" and raw[0] in "sifb":
        raw = raw[2:]  # strip type prefixes some models echo: s:foo i:5
    
    # Strip any enclosing quotes for string values
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1]
        
    low = raw.lower()
    if low in ("null", "none"):
        return None
    if low in ("false",):
        return False
    if low == "true":
        return True
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


# ---------------------------------------------------------------------------
# 2. TOOL REGISTRY
#
# Tools are plain methods on a Toolbox subclass. Each is wrapped by @tool, which
# records its name, docstring, and parameter signature (read via `inspect`).
# Methods are bound to a toolbox instance per run, so a tool can touch the DB
# session and the project it was constructed with.
# ---------------------------------------------------------------------------


@dataclass
class ToolSpec:
    name: str
    description: str
    params: list[tuple[str, str]]  # (name, type-name) in declaration order
    func: Callable
    wants_body: bool = False  # true if the tool consumes post-CALL fenced text


def tool(func: Callable = None, *, wants_body: bool = False) -> Callable:
    """Mark a Toolbox method as an LLM-callable tool.

    The C-like signature shown to the model is derived from the annotations;
    `self` is skipped. The docstring's first line becomes the description.

    `wants_body=True` declares that the tool consumes the text that follows its
    CALL line (the ``` fence pairs of the Paired wire format). The agent loop
    hands that text to the toolbox before invoking the tool — see run_phase.
    """
    if func is None:  # called as @tool(wants_body=True)
        return lambda f: _make_tool(f, wants_body)
    return _make_tool(func, wants_body)


def _make_tool(func: Callable, wants_body: bool) -> Callable:
    sig = inspect.signature(func)
    params: list[tuple[str, str]] = []
    for pname, p in sig.parameters.items():
        if pname == "self":
            continue
        ann = p.annotation
        # `from __future__ import annotations` makes annotations strings, so an
        # annotation is either a type object (has __name__) or already a string.
        if ann is inspect.Parameter.empty:
            type_name = "str"
        elif isinstance(ann, str):
            type_name = ann
        else:
            type_name = getattr(ann, "__name__", "str")
        if type_name not in ("str", "int", "float", "bool"):
            type_name = "str"
        params.append((pname, type_name))
    func._tool_spec = ToolSpec(  # type: ignore[attr-defined]
        name=func.__name__,
        description=(func.__doc__ or "").strip().splitlines()[0].strip(),
        params=params,
        func=func,
        wants_body=wants_body,
    )
    return func


def build_tool_block(specs: list[ToolSpec]) -> str:
    """Render tool specs as C-like signatures for the system prompt."""
    lines = []
    for spec in specs:
        sig = ", ".join(f"{n}:{t}" for n, t in spec.params)
        lines.append(f"  {spec.name}({sig})  // {spec.description}")
    return "\n".join(lines)


_JSON_TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean"}


def tool_schemas(specs: list[ToolSpec]) -> list[dict]:
    """OpenAI-style function declarations for providers with native tool calling."""
    schemas = []
    for spec in specs:
        signature = inspect.signature(spec.func)
        properties: dict[str, Any] = {}
        required: list[str] = []
        for pname, ptype in spec.params:
            properties[pname] = {"type": _JSON_TYPES.get(ptype, "string")}
            param = signature.parameters.get(pname)
            if param is not None and param.default is inspect.Parameter.empty:
                required.append(pname)
        if spec.wants_body:
            properties["body"] = {
                "type": "string",
                "description": "Exactly the text that would follow the CALL line: the fenced code or edit blocks this tool expects.",
            }
            required.append("body")
        doc = (spec.func.__doc__ or spec.description).strip()
        schemas.append({
            "type": "function",
            "function": {
                "name": spec.name,
                "description": doc[:1000],
                "parameters": {"type": "object", "properties": properties, "required": required},
            },
        })
    return schemas


def native_call(
    raw: Any, specs_by_name: dict[str, ToolSpec]
) -> tuple[str, str, dict[str, Any], str] | None:
    """Use a provider's structured function call when it returned one."""
    call = getattr(raw, "tool_call", None)
    if not isinstance(call, dict) or not call.get("name"):
        return None
    name = str(call["name"])
    if name not in specs_by_name:
        raise ParseError(f"unknown tool: {name}")
    arguments = dict(call.get("arguments") or {})
    body = str(arguments.pop("body", "") or "")
    spec = specs_by_name[name]
    kwargs = {
        pname: _cast(arguments[pname], ptype)
        for pname, ptype in spec.params
        if pname in arguments
    }
    return str(call.get("thought") or ""), name, kwargs, body if spec.wants_body else ""


def parse_call(
    raw: str, specs_by_name: dict[str, ToolSpec]
) -> tuple[str, str, dict[str, Any], str] | None:
    """Scan a model reply for the first THINK/CALL pair using regex.

    Returns (thought, tool_name, kwargs, body), or None when no parsable CALL is
    present - in which case `raw` is the model's final answer for the phase.
    """
    # Blank out code fences before searching so that function calls inside
    # ```c blocks (e.g. HAL_IncTick()) are never matched as tool invocations.
    searchable = _CODE_FENCE_RE.sub(lambda m: " " * len(m.group(0)), raw)

    # Prefer a line that literally starts with CALL (anchored to line start).
    # Fall back to anywhere outside fences only if nothing anchored is found.
    call_match = re.search(
        r"^CALL\s+([a-zA-Z0-9_]+)\s*\(",
        searchable,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    if not call_match:
        call_match = re.search(
            r"CALL\s+([a-zA-Z0-9_]+)\s*\(",
            searchable,
            flags=re.IGNORECASE,
        )

    if not call_match:
        sentinel_idx = raw.find("<|tool_call>")
        if sentinel_idx == -1:
            return None
        call_str_raw = raw[sentinel_idx:].split("<|tool_call>", 1)[1].lstrip("call:Call ").strip()
        call_idx = sentinel_idx
    else:
        call_idx = call_match.start()
        # Only take the rest of the CALL line (up to newline), not the entire
        # remainder of the response. Without this, multiline output after the
        # CALL line (e.g. unfenced code) causes the paren-matcher to find the
        # first ( in the body — like HAL_IncTick() — instead of the actual
        # tool argument list.
        call_line_end = raw.find("\n", call_idx)
        if call_line_end == -1:
            call_line_end = len(raw)
        call_line = raw[call_idx:call_line_end]
        call_str_raw = call_line[4:].lstrip(":= ").strip()

    # Find the matching closing parenthesis for the call
    open_idx = call_str_raw.find("(")
    if open_idx != -1:
        end_idx, _quote_open = _match_paren(call_str_raw, open_idx)
        if end_idx == -1 and call_match:
            # The call runs past the CALL line: a quoted argument over several
            # lines (simulate(2, "BOOT ok\ntick x3")) or one argument per
            # line. Follow it, but never into a code block, and not far.
            rest = raw[call_idx:]
            prefix = len(rest) - len(rest[4:].lstrip(":= "))
            multi = rest[prefix:]
            multi_end, _ = _match_paren(multi, multi.find("("))
            if multi_end != -1 and multi_end < 4000 and "```" not in multi[:multi_end]:
                call_str = multi[:multi_end + 1]
                after = raw[call_idx + prefix + multi_end + 1:]
                body = after[after.find("\n") + 1:].strip() if "\n" in after else ""
                end_idx = -2  # handled
        if end_idx >= 0:
            call_str = call_str_raw[:end_idx + 1]
            # Body is the fenced code block that follows the CALL line,
            # not anything trailing on the same line after the closing paren.
            body = raw[raw.find("\n", call_idx) + 1:].strip() if "\n" in raw[call_idx:] else ""
        elif end_idx == -1:
            call_str = call_str_raw
            body = ""
    else:
        call_str = call_str_raw
        body = ""

    # Extract thought from text before the CALL line
    pre_call = raw[:call_idx]
    think_match = re.search(r"THINK:?\s*(.*)", pre_call, flags=re.IGNORECASE | re.DOTALL)
    thought = think_match.group(1).strip() if think_match else ""

    name, kwargs = _parse_one(call_str, specs_by_name)

    return thought, name, kwargs, body

def _match_paren(text: str, open_idx: int) -> tuple[int, bool]:
    """Index of the ')' closing the '(' at *open_idx* (-1 if none), and
    whether a quoted string was still open where the text ended."""
    if open_idx < 0:
        return -1, False
    depth = 0
    in_quote = False
    is_triple = False
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            if i + 2 < n and text[i+1] == '"' and text[i+2] == '"':
                is_triple = not is_triple
                i += 2
            elif not is_triple:
                in_quote = not in_quote
        elif ch == "\\" and (in_quote or is_triple):
            i += 1
        elif not in_quote and not is_triple:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i, False
        i += 1
    return -1, in_quote or is_triple


def _parse_one(
    call_str: str, specs_by_name: dict[str, ToolSpec]
) -> tuple[str, dict[str, Any]]:
    """Parse a single `name(arg1, arg2, ...)` against a tool's parameter order."""
    open_idx = call_str.find("(")
    if open_idx == -1:
        raise ParseError(f"no '(' in call: {call_str}")
    name = call_str[:open_idx].strip()
    if name not in specs_by_name:
        raise ParseError(f"unknown tool: {name}")
    if not call_str.rstrip().endswith(")"):
        raise ParseError(f"no closing ')' in call: {call_str}")

    args_str = call_str[open_idx + 1:call_str.rstrip().rfind(")")].strip()
    tokens = _tokenize(args_str) if args_str else []

    spec = specs_by_name[name]
    if len(tokens) > len(spec.params):
        tokens = tokens[:len(spec.params)]
    kwargs: dict[str, Any] = {}
    for (pname, ptype), value in zip(spec.params, tokens):
        kwargs[pname] = _cast(value, ptype)
    return name, kwargs


def _cast(value: Any, type_name: str) -> Any:
    """Coerce a parsed token to the parameter's declared type, leniently."""
    try:
        if type_name == "int":
            return int(value)
        if type_name == "float":
            return float(value)
        if type_name == "bool":
            return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes")
        return str(value)
    except (TypeError, ValueError):
        return value


# ---------------------------------------------------------------------------
# 3. AGENT LOOP
# ---------------------------------------------------------------------------

LOW_CONTEXT_PERCENT = 20.0


def estimate_text_tokens(text: str) -> int:
    """Conservative dependency-free token estimate for unreported providers."""
    if not text:
        return 0
    return max(1, (len(text.encode("utf-8")) + 3) // 4)


def estimate_message_tokens(messages: list[dict]) -> int:
    # Chat templates add role/separator tokens around every message.
    return 3 + sum(4 + estimate_text_tokens(str(message.get("content") or "")) for message in messages)


def _context_status(
    *,
    provider: str,
    model: str,
    context_window: int,
    context_used_tokens: int,
    total_input_tokens: int,
    total_output_tokens: int,
    last_input_tokens: int,
    last_output_tokens: int,
    estimated: bool,
    warning_percent: float,
    quota: dict[str, Any] | None = None,
) -> dict[str, Any]:
    used = max(0, context_used_tokens)
    remaining = max(0, context_window - used)
    remaining_percent = (remaining / context_window * 100.0) if context_window else 0.0
    used_percent = min(100.0, 100.0 - remaining_percent) if context_window else 0.0
    status = {
        "provider": provider,
        "model": model or provider or "unknown",
        "context_window": context_window,
        "context_used_tokens": used,
        "context_remaining_tokens": remaining,
        "context_used_percent": round(used_percent, 1),
        "context_remaining_percent": round(remaining_percent, 1),
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_tokens": total_input_tokens + total_output_tokens,
        "last_input_tokens": last_input_tokens,
        "last_output_tokens": last_output_tokens,
        "estimated": estimated,
        "warning_percent": warning_percent,
        "low": remaining_percent <= warning_percent,
    }
    if quota:
        status["quota"] = quota
    return status


COMPACT_KEEP_STEP_MESSAGES = 6  # the last three CALL / TOOL RESULT pairs


def _summarize_steps(step_messages: list[dict]) -> list[str]:
    """One line per dropped CALL / TOOL RESULT pair."""
    lines: list[str] = []
    call = ""
    for message in step_messages:
        content = str(message.get("content") or "")
        if message.get("role") == "assistant":
            found = re.search(r"^\s*CALL\s+(.+)$", content, flags=re.MULTILINE)
            call = (found.group(1).strip() if found else content.strip().splitlines()[0] if content.strip() else "")[:140]
        else:
            result = content.removeprefix("TOOL RESULT:").strip().replace("\n", " ")
            if len(result) > 160:
                result = result[:157] + "..."
            lines.append(f"- {call or '(no call)'} -> {result}")
            call = ""
    return lines


def _compaction_summary(lines: list[str], changed_files: list[str], omitted_prior: int) -> str:
    out = ["SUMMARY OF EARLIER STEPS (older tool results were removed to save context; re-read a file if you need its exact content):"]
    if omitted_prior:
        out.append(f"- {omitted_prior} earlier conversation messages omitted.")
    out.extend(lines[-40:])
    if len(lines) > 40:
        out.insert(1, f"- ({len(lines) - 40} older steps not listed)")
    if changed_files:
        out.append("Files changed so far: " + ", ".join(changed_files[:30]))
    return "\n".join(out)


def _low_context_message(status: dict[str, Any]) -> str:
    percent = round(float(status.get("context_remaining_percent") or 0))
    return f"{percent}% context left. Please use another session."


_FENCE = re.compile(r"```([\w+#-]*)[^\n]*\n(.*?)```", re.S)
_PATH_NEAR = re.compile(
    r"((?:src|include|lib|test|data)/[\w./-]+\.\w+|platformio\.ini|[\w-]+\.(?:c|h|cpp|hpp|ino))\b")
_PATH_COMMENT = re.compile(r"^\s*(?://|#|/\*|;)\s*(?:file(?:name)?\s*:\s*)?([\w./-]+\.(?:c|h|cpp|hpp|ino|ini|txt|md))\b",
                           re.I)


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def code_block_intent(raw: str, files: dict, tools: set[str]) -> tuple[str, str, str]:
    """What a reply with code fences but no CALL meant.

    ("final", "", "") quotes code that is already in the project (an
    explanation); ("write", path, fenced) is one whole file whose path the
    reply names; ("nudge", "", fenced) is anything else.
    """
    blocks = list(_FENCE.finditer(raw))
    if not blocks:
        return "final", "", ""
    contents = [_squash(str((meta or {}).get("content", ""))) for meta in (files or {}).values()]
    if all(any(_squash(b.group(2)) in c for c in contents) for b in blocks):
        return "final", "", ""  # quoting code that is already saved: an explanation
    first = blocks[0]
    fenced = f"```{first.group(1)}\n{first.group(2)}```"
    if len(blocks) != 1 or "write_file" not in tools:
        return "nudge", "", fenced
    code = first.group(2)
    path = ""
    comment = _PATH_COMMENT.match(code.splitlines()[0] if code.strip() else "")
    if comment:
        path = comment.group(1)
    else:
        before = raw[max(0, first.start() - 240):first.start()]
        near = _PATH_NEAR.findall(before)
        path = near[-1] if near else ""
    if not path:
        return "nudge", "", fenced
    if "/" not in path and path.endswith((".c", ".h", ".cpp", ".hpp")):
        path = "src/" + path
    existing = str(((files or {}).get(path) or {}).get("content", ""))
    whole = len(code.strip()) >= 0.6 * len(existing.strip()) if existing else len(code.strip()) > 40
    return ("write", path, fenced) if whole else ("nudge", "", fenced)


def _strip_code_fence(body: str) -> str:
    """Drop a leading ```lang fence and trailing ``` from a code body, if present.

    Mirrors what write_file does internally so the streamed code card shows the
    same clean source that lands in the file.
    """
    content = body.strip()
    if content.startswith("```"):
        lines = content.split("\n")
        if len(lines) > 1:
            lines = lines[1:]
            for i, line in enumerate(lines):
                if line.strip() == "```":
                    lines = lines[:i]
                    break
            content = "\n".join(lines).strip()
    return content


@dataclass
class AgentTrace:
    """A record of one agent run, returned to the frontend for display."""

    phase: str
    steps: list[dict] = field(default_factory=list)
    final: str = ""
    status: str = "completed"
    question: str = ""
    options: list[str] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    context_usage: dict[str, Any] = field(default_factory=dict)
    context_manifest: dict[str, list[str]] = field(default_factory=dict)
    # Set when the run paused on a build/flash approval prompt ("build" | "flash").
    confirm_action: str = ""
    # Verification report for the code this run changed (agent/verification.py).
    verification: dict[str, Any] = field(default_factory=dict)
    # Router decision for this run (agent/router.py).
    route: dict[str, Any] = field(default_factory=dict)

    def log_think_call(self, step: int, thought: str, name: str, kwargs: dict, result: str) -> None:
        self.steps.append(
            {"step": step, "think": thought, "call": name, "args": kwargs, "result": result}
        )

    def log_note(self, message: str) -> None:
        self.steps.append({"step": -1, "note": message})


async def run_phase(
    *,
    phase: str,
    system_prompt: str = "",
    user_prompt: str = "",
    messages: list[dict] | None = None,
    toolbox: "Toolbox",
    complete_fn: Callable,
    on_event: Callable | None = None,
    provider: str = "",
    model: str = "",
    context_window: int = 0,
    context_warning_percent: float = LOW_CONTEXT_PERCENT,
    max_steps: int | None = None,
    max_retries: int | None = None,
    max_duration_seconds: float | None = None,
) -> AgentTrace:
    """Drive one isolated THINK/CALL phase to completion.

    `complete_fn(messages)` is an async callable returning the model's text —
    this is `functools.partial(llm.complete, provider)` in practice. The phase
    ends when the model emits a reply with no CALL, asks for user input, or the
    active model reaches the configured low-context threshold.

    `on_event`, if given, is an async callable invoked with a small dict for
    each meaningful step (think / call / code / result / question / plan / note /
    final / error). It lets the SSE endpoint push live progress to the panel
    while the loop runs. It never affects control flow; failures are ignored.
    """
    async def emit(event: dict) -> None:
        if on_event is None:
            return
        try:
            await on_event(event)
        except Exception:  # noqa: BLE001 — streaming must never break the run
            pass

    specs_by_name = {s.name: s for s in toolbox.specs()}
    if messages is None:
        messages = []
    else:
        # Clone it so we don't mutate the caller's list
        messages = list(messages)

    # Build the message list in chronological order:
    #   [system, ...prior_conversation..., current_user_turn]
    # The current user_prompt MUST be last so the model sees it as the most recent message.
    # Putting it second (before history) was causing the model to read the conversation backwards.
    messages = [{"role": "system", "content": system_prompt}] + messages + [
        {"role": "user", "content": user_prompt},
    ]
    # A plain "yes" only authorizes a side effect when the immediately preceding
    # assistant message was the corresponding build/flash approval prompt. This
    # prevents a model from treating an unrelated affirmative answer as hardware
    # permission (or from granting itself permission via confirmed=true).
    import re
    answered_yes = False
    match = re.search(r'The user answered:\s*"([^"]*)"', user_prompt, flags=re.IGNORECASE)
    if match:
        answered_yes = match.group(1).strip().lower() in ("yes", "y", "approve", "confirm")
    else:
        answered_yes = user_prompt.strip().lower() in ("yes", "y", "approve", "confirm")
    toolbox.user_confirmed = answered_yes
    confirmed_action = ""
    if answered_yes:
        prior_assistant = next(
            (
                str(message.get("content") or "").lower()
                for message in reversed(messages[:-1])
                if message.get("role") == "assistant"
            ),
            "",
        )
        if "allow the flash to run" in prior_assistant:
            confirmed_action = "flash"
        elif "allow the build to run" in prior_assistant:
            confirmed_action = "build"
        elif "allow the debugger to connect" in prior_assistant:
            confirmed_action = "debug"
    toolbox.user_confirmed_action = confirmed_action
        
    trace = AgentTrace(phase=phase)
    total_input_tokens = 0
    total_output_tokens = 0
    gateway_quota: dict[str, Any] = {}
    step = 0
    retry_count = 0
    pending_block = ""  # a code block sent without a CALL, kept for a bare write_file
    # Firmware generation can require several edits, build fixes, and tool
    # inspections.  These are server safety defaults, not a short interactive
    # deadline; deployments may still set stricter values through the env.
    max_steps = max_steps or int(os.environ.get("AGENT_MAX_STEPS", "80"))
    max_retries = max_retries or int(os.environ.get("AGENT_MAX_RETRIES", "4"))
    max_duration_seconds = max_duration_seconds or float(
        os.environ.get("AGENT_MAX_DURATION_SECONDS", "5400")
    )
    llm_timeout_seconds = float(os.environ.get("AGENT_LLM_TIMEOUT_SECONDS", "300"))
    started_at = time.monotonic()

    async def stop_for_local_budget(reason: str) -> AgentTrace:
        trace.status = "budget_exhausted"
        trace.final = reason
        trace.messages = messages
        await emit({"type": "final", "text": reason})
        return trace

    # Context compaction: when the window runs low, older tool steps are replaced
    # by a short summary so a long firmware run can keep going instead of asking
    # the user to start a new session. The original prompt is kept verbatim.
    # "Yes" to "Allow the build to run?" means: build now. Run it before the
    # model gets a turn, so the answer does exactly that instead of starting an
    # open-ended run; the model then only reports or fixes what the build said.
    if confirmed_action == "build" and "build" in specs_by_name:
        step = 1
        await emit({"type": "call", "step": step, "name": "build", "args": {}})
        try:
            build_result = str(await asyncio.to_thread(specs_by_name["build"].func, toolbox))
        except Exception as exc:  # noqa: BLE001 — the model reports it
            build_result = f"ERROR: {exc}"
        trace.log_think_call(step, "The user approved the build.", "build", {}, build_result)
        await emit({"type": "result", "step": step, "name": "build", "result": build_result})
        messages[-1] = {
            "role": "user",
            "content": (
                "Yes. The approved build has already run. Its result:\n"
                f"{build_result}\n\n"
                "Report the result to the user in two or three sentences. If it failed "
                "because of errors in the code, fix them. If PlatformIO or the toolchain "
                "is missing, say so and stop: that is not a code problem. Do not start "
                "other work and do not build again unless you changed code."
            ),
        }

    prompt_index = len(messages) - 1
    original_prompt = str(messages[prompt_index].get("content") or "")
    summary_lines: list[str] = []
    omitted_prior = 0
    compactions = 0
    max_compactions = int(os.environ.get("AGENT_MAX_COMPACTIONS", "2"))

    async def compact() -> bool:
        nonlocal prompt_index, compactions, omitted_prior
        if compactions >= max_compactions or context_window <= 0:
            return False
        prior = messages[1:prompt_index]
        steps = messages[prompt_index + 1:]
        keep_prior = prior[-4:] if len(prior) > 4 else prior
        keep_steps = steps[-COMPACT_KEEP_STEP_MESSAGES:] if len(steps) > COMPACT_KEEP_STEP_MESSAGES else steps
        dropped_steps = steps[: len(steps) - len(keep_steps)]
        dropped_prior = len(prior) - len(keep_prior)
        if not dropped_steps and not dropped_prior:
            return False
        omitted_prior += dropped_prior
        summary_lines.extend(_summarize_steps(dropped_steps))
        changed = sorted(
            path for path in set(toolbox.files) | set(toolbox.baseline)
            if (toolbox.files.get(path) or {}).get("content") != (toolbox.baseline.get(path) or {}).get("content")
        )
        summary = _compaction_summary(summary_lines, changed, omitted_prior)
        prompt = {"role": "user", "content": f"{original_prompt}\n\n{summary}"}
        messages[:] = [messages[0], *keep_prior, prompt, *keep_steps]
        prompt_index = 1 + len(keep_prior)
        compactions += 1
        used = estimate_message_tokens(messages)
        trace.context_usage = _context_status(
            provider=provider,
            model=model,
            context_window=context_window,
            context_used_tokens=used,
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            last_input_tokens=used,
            last_output_tokens=0,
            estimated=True,
            warning_percent=context_warning_percent,
            quota=gateway_quota,
        )
        note = "Context was getting full, so older steps were summarised to keep going."
        trace.log_note(note)
        await emit({"type": "note", "message": note})
        await emit({"type": "context", **trace.context_usage})
        return not trace.context_usage["low"]

    if context_window > 0:
        initial_tokens = estimate_message_tokens(messages)
        trace.context_usage = _context_status(
            provider=provider,
            model=model,
            context_window=context_window,
            context_used_tokens=initial_tokens,
            total_input_tokens=0,
            total_output_tokens=0,
            last_input_tokens=initial_tokens,
            last_output_tokens=0,
            estimated=True,
            warning_percent=context_warning_percent,
            quota=gateway_quota,
        )
        await emit({"type": "context", **trace.context_usage})
        if trace.context_usage["low"] and not await compact():
            trace.status = "context_low"
            trace.final = _low_context_message(trace.context_usage)
            await emit({"type": "final", "text": trace.final})
            return trace

    while True:
        elapsed = time.monotonic() - started_at
        if step >= max_steps:
            return await stop_for_local_budget(
                f"Stopped after the local safety limit of {max_steps} agent steps."
            )
        if elapsed >= max_duration_seconds:
            return await stop_for_local_budget(
                f"Stopped after the local {int(max_duration_seconds)} second run limit."
            )
        if step > 0 and context_window > 0 and trace.context_usage.get("last_output_tokens", 0) > 0:
            next_prompt_tokens = estimate_message_tokens(messages)
            trace.context_usage = _context_status(
                provider=provider,
                model=model,
                context_window=context_window,
                context_used_tokens=next_prompt_tokens,
                total_input_tokens=total_input_tokens,
                total_output_tokens=total_output_tokens,
                last_input_tokens=next_prompt_tokens,
                last_output_tokens=0,
                estimated=True,
                warning_percent=context_warning_percent,
                quota=gateway_quota,
            )
            await emit({"type": "context", **trace.context_usage})
            if trace.context_usage["low"] and not await compact():
                trace.status = "context_low"
                trace.final = _low_context_message(trace.context_usage)
                await emit({"type": "final", "text": trace.final})
                return trace
        try:
            remaining = max_duration_seconds - (time.monotonic() - started_at)
            raw = await asyncio.wait_for(
                complete_fn(messages),
                timeout=max(1.0, min(llm_timeout_seconds, remaining)),
            )
            _log.debug("agent model output: %r", raw)
        except TimeoutError:
            retry_count += 1
            if retry_count > max_retries:
                return await stop_for_local_budget(
                    f"Stopped after {max_retries} timed-out model retries."
                )
            await emit({
                "type": "note",
                "message": f"Model call timed out; retry {retry_count}/{max_retries}.",
            })
            continue
        except Exception as e:
            # An overloaded or briefly unreachable model should not throw away
            # a long run: wait and try the same step again a few times.
            if getattr(e, "retryable", False) and not getattr(e, "quota_exhausted", False):
                retry_count += 1
                if retry_count <= max_retries:
                    await emit({
                        "type": "note",
                        "message": f"The model is busy ({e}); retrying {retry_count}/{max_retries}.",
                    })
                    await asyncio.sleep(min(30.0, 5.0 * retry_count))
                    continue
            _log.warning("agent model call failed: %r", e)
            raise

        usage = getattr(raw, "usage", {}) or {}
        response_quota = getattr(raw, "quota", {}) or {}
        if isinstance(response_quota, dict) and response_quota:
            gateway_quota = response_quota
        reported_prompt_tokens = int(usage.get("prompt_tokens") or 0)
        reported_completion_tokens = int(usage.get("completion_tokens") or 0)
        input_tokens = reported_prompt_tokens or estimate_message_tokens(messages)
        output_tokens = reported_completion_tokens or estimate_text_tokens(str(raw))
        total_input_tokens += input_tokens
        total_output_tokens += output_tokens
        response_model = str(getattr(raw, "model", "") or model or provider or "unknown")
        response_context_window = int(getattr(raw, "context_window", 0) or context_window or 0)
        if response_context_window > 0:
            context_window = response_context_window
            model = response_model
            trace.context_usage = _context_status(
                provider=provider,
                model=response_model,
                context_window=context_window,
                context_used_tokens=input_tokens + output_tokens,
                total_input_tokens=total_input_tokens,
                total_output_tokens=total_output_tokens,
                last_input_tokens=input_tokens,
                last_output_tokens=output_tokens,
                estimated=not bool(reported_prompt_tokens and reported_completion_tokens),
                warning_percent=context_warning_percent,
                quota=gateway_quota,
            )
            await emit({"type": "context", **trace.context_usage})
        
        try:
            parsed = native_call(raw, specs_by_name) or parse_call(raw, specs_by_name)
        except ParseError as exc:
            retry_count += 1
            if retry_count > max_retries:
                return await stop_for_local_budget(
                    f"Stopped after {max_retries} invalid model-call retries."
                )
            trace.log_think_call(step, "", "parse_error", {}, f"ERROR: {exc}")
            await emit({"type": "error", "step": step, "message": f"ParseError: {exc}"})
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": f"TOOL RESULT: ParseError: {exc}. Ensure you format your tool call as CALL tool_name(args)."})
            step += 1
            continue

        if parsed is None:
            # A bare code block with no explicit CALL is NOT a file write. Earlier
            # this silently wrote any ```fence``` containing "include"/"stm32" into
            # src/main.c, which let ordinary explanatory prose overwrite the file.
            # Instead, nudge the model to use a real tool call and keep the file
            # untouched. The model's prose is still shown as the final answer.
            if trace.phase == "coding" and "```" in raw:
                intent, path, block = code_block_intent(raw, toolbox.files, set(specs_by_name))
                if intent == "write":
                    # The model named the file: treat the block as that file's
                    # write_file proposal (still shown as a diff for approval).
                    await emit({"type": "info", "step": step,
                                "message": f"Code block for {path} treated as write_file (no CALL line)."})
                    parsed = ("", "write_file", {"path": path}, block)
                elif intent == "nudge":
                    pending_block = block
                    trace.log_think_call(step, "", "parse_error", {}, "ERROR: A code block alone does not write a file.")
                    await emit({"type": "error", "step": step, "message": "Code block ignored — no write_file call."})
                    messages.append({"role": "assistant", "content": raw})
                    messages.append({"role": "user", "content": (
                        "TOOL RESULT: I did not save that code: a bare ``` code block is never written to a file. "
                        "If you meant to save it, reply with ONLY the call line, without repeating the code, e.g.\n"
                        'CALL write_file("src/main.c")\n'
                        "and I will save the code block you just sent. If it was only an example, give your final answer."
                    )})
                    step += 1
                    continue

            if parsed is None and trace.phase == "wiring":
                if "```python" in raw.lower() or "```c" in raw.lower():
                    trace.log_think_call(step, "", "parse_error", {}, "ERROR: Code blocks are not allowed in the wiring phase.")
                    messages.append({"role": "assistant", "content": raw})
                    messages.append({"role": "user", "content": "TOOL RESULT: ERROR: Do not write Python or C code. You must use the provided tools like CALL wire_pins(...) to wire the circuit. When you are completely done wiring, output a plain text summary without any code blocks."})
                    step += 1
                    continue
                    
        if parsed is None:
            trace.final = raw.strip()
            if trace.context_usage.get("low"):
                trace.status = "context_low"
                trace.final = f"{trace.final}\n\n{_low_context_message(trace.context_usage)}".strip()
            await emit({"type": "final", "text": trace.final})
            return trace

        thought, name, kwargs, body = parsed
        retry_count = 0
        spec = specs_by_name[name]
        if name == "write_file" and pending_block and "```" not in (body or ""):
            # Answer to the "reply with only the call line" nudge: use the block sent before.
            body = pending_block
        pending_block = ""

        # Stream the reasoning and the call itself before executing the tool, so
        # the panel can show italic thinking + a function-call card live.
        if thought:
            await emit({"type": "think", "step": step, "text": thought})
        await emit({"type": "call", "step": step, "name": name, "args": kwargs})
        # A wants_body tool (file_edit) reads the post-CALL fence text from a
        # side-channel attribute the toolbox exposes, so the tool signature
        # stays a plain method the C-style parser can describe.
        toolbox.call_body = body if spec.wants_body else ""
        from .tools import AskUserException, ProposePlanException, ConfirmActionException
        try:
            result = spec.func(toolbox, **kwargs)
            result_str = str(result)
        except AskUserException as exc:
            trace.status = "waiting_for_user"
            trace.question = exc.question
            trace.options = exc.options
            await emit({
                "type": "question",
                "question": exc.question,
                "options": exc.options,
            })
            messages.append({"role": "assistant", "content": raw})
            trace.messages = messages
            return trace
        except ProposePlanException as exc:
            trace.status = "waiting_for_approval"
            trace.final = exc.plan
            await emit({"type": "plan", "plan": exc.plan})
            messages.append({"role": "assistant", "content": raw})
            trace.messages = messages
            return trace
        except ConfirmActionException as exc:
            # A side-effecting action needs approval. End the run with a yes/no
            # question; a matching "yes" in the next request authorizes it. Session
            # auto-approve can skip the build gate, but never the flash gate.
            trace.status = "waiting_for_user"
            trace.question = exc.question
            trace.options = ["Yes", "No"]
            trace.confirm_action = exc.action
            await emit({
                "type": "question",
                "question": exc.question,
                "options": ["Yes", "No"],
                "confirm_action": exc.action,
            })
            messages.append({"role": "assistant", "content": raw})
            trace.messages = messages
            return trace
        except TypeError as exc:  # arity / signature mismatch from the model
            result_str = f"ERROR: bad arguments for {name}: {exc}"
        except Exception as exc:  # noqa: BLE001 — surface any tool failure to the model
            result_str = f"ERROR: {exc}"

        trace.log_think_call(step, thought, name, kwargs, result_str)
        await emit({"type": "result", "step": step, "name": name, "result": result_str})
        # A successful file mutation is a *proposal*, not a committed change: the
        # frontend shows a diff with Allow/Reject and only persists on approval.
        # We carry the pre-edit baseline so the UI can render an accurate diff and
        # so a Reject can restore it.
        if not result_str.startswith("ERROR:") and name in (
            "write_file", "file_edit", "sed_replace", "create_file", "delete_file",
            "copy_file", "move_file", "generate_hal",
        ):
            for path in toolbox.drain_pending_changes():
                meta = toolbox.files.get(path)
                baseline = toolbox.baseline.get(path)
                await emit({
                    "type": "proposal",
                    "step": step,
                    "path": path,
                    "code": (meta or {}).get("content", ""),
                    "old": (baseline or {}).get("content", ""),
                    "deleted": meta is None,
                })

        # Feed the model its own emission plus the tool result, then loop.
        messages.append({"role": "assistant", "content": raw})
        messages.append({"role": "user", "content": f"TOOL RESULT: {result_str}"})
        if context_window > 0:
            # Keep the estimate monotonic relative to provider-reported usage;
            # local tokenisation approximations must never make context appear
            # to shrink after a tool result is appended.
            next_prompt_tokens = max(
                estimate_message_tokens(messages),
                input_tokens + output_tokens + estimate_text_tokens(f"TOOL RESULT: {result_str}") + 4,
            )
            trace.context_usage = _context_status(
                provider=provider,
                model=model,
                context_window=context_window,
                context_used_tokens=next_prompt_tokens,
                total_input_tokens=total_input_tokens,
                total_output_tokens=total_output_tokens,
                last_input_tokens=next_prompt_tokens,
                last_output_tokens=0,
                estimated=True,
                warning_percent=context_warning_percent,
                quota=gateway_quota,
            )
            await emit({"type": "context", **trace.context_usage})
            if trace.context_usage["low"] and not await compact():
                trace.status = "context_low"
                trace.final = _low_context_message(trace.context_usage)
                trace.log_note(trace.final)
                await emit({"type": "final", "text": trace.final})
                return trace
        step += 1


# Imported lazily to avoid a circular import (tools.py imports from parser.py).
from .tools import Toolbox  # noqa: E402
