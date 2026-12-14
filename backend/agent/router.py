"""Task router: decide what kind of request a message is before the agent runs.

Rules first, because most messages are unambiguous and rules cost nothing:
a failed build log, a request to build or flash, code-change verbs, or a
plain question. Only a message no rule settles costs one short LLM call that
returns structured JSON. Every decision is logged with its reason and
streamed as a ``route`` event.

Intents:

* ``question``      explain or look something up; no code changes
* ``build_fix``     a build failed and the user wants it fixed
* ``firmware``      write or change project code
* ``hardware``      build, flash or read the serial port
* ``continue``      a reply to the agent's own question or plan
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any

log = logging.getLogger("hardcoreai.router")

INTENTS = ("question", "project", "build_fix", "firmware", "hardware", "continue")

_PERIPHERALS = re.compile(
    r"\b(GPIO|UART|USART|SPI|I2C|I2S|CAN|ADC|DAC|PWM|TIM(?:ER)?|DMA|RTC|USB|WATCHDOG|IWDG|WWDG|EXTI|SDIO|ETH)\d*\b",
    re.I,
)
_CODE_VERBS = re.compile(
    r"\b(write|generate|create|implement|add|make|build me|code|program me|set up|setup|configure|"
    r"change|modify|update|edit|refactor|rewrite|replace|remove|delete|fix|port|blink|toggle|drive|read from|"
    r"send|log|display|control)\b",
    re.I,
)
_HARDWARE = re.compile(r"^\s*(please\s+)?(build|compile|rebuild|flash|upload|program|burn|monitor|read (the )?serial)\b", re.I)
_QUESTION_START = re.compile(
    r"^\s*(what|which|why|how|when|where|who|is|are|does|do|can|could|should|explain|describe|tell me|define|"
    r"compare|difference)\b",
    re.I,
)
_PROJECT_REFERENCE = re.compile(r"\b(my|our|this|the)\s+(code|project|firmware|main\.c|file|sketch|program)\b|\.(c|h|cpp|ino)\b", re.I)
_BUILD_ERROR = re.compile(r"\b(error|undefined reference|failed|cannot find|no such file|multiple definition)\b", re.I)
_FIX_WORDS = re.compile(r"\b(fix|error|errors|fails?|failed|failing|broken|won'?t compile|doesn'?t compile)\b", re.I)
# "Remember that...", "note that...", "from now on...": saved with the memory tools.
_MEMORY_REQUEST = re.compile(r"\b(remember|keep in mind|note (that|this|down)|don'?t forget|from now on|forget (that|this|about))\b", re.I)
_AFFIRMATIVE = re.compile(r"^\s*(yes|yep|yeah|ok(ay)?|sure|go ahead|do it|approve[d]?|no|nope|cancel|reject)\b", re.I)


@dataclass
class Route:
    intent: str
    reason: str
    source: str = "rules"  # "rules" | "llm" | "default"
    peripherals: list[str] = field(default_factory=list)
    needs_docs: bool = False
    needs_build: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def peripherals_in(text: str) -> list[str]:
    found = []
    for match in _PERIPHERALS.finditer(text or ""):
        name = match.group(0).upper().replace("TIMER", "TIM")
        if name not in found:
            found.append(name)
    return found


def _last_assistant(history: list[dict] | None) -> str:
    for message in reversed(history or []):
        if message.get("role") == "assistant":
            return str(message.get("content") or "")
    return ""


def route_by_rules(message: str, history: list[dict] | None = None, build_output: str = "") -> Route | None:
    text = (message or "").strip()
    peripherals = peripherals_in(text)
    last = _last_assistant(history)

    # Replies to the agent's own question or plan keep the conversation going.
    if last.rstrip().endswith("?") and (len(text) < 60 or _AFFIRMATIVE.match(text)):
        return Route("continue", "Short reply to the agent's last question.", peripherals=peripherals)
    if _AFFIRMATIVE.match(text) and len(text) < 40 and history:
        return Route("continue", "Approval or refusal of the previous step.", peripherals=peripherals)

    failed_build = bool(build_output) and _BUILD_ERROR.search(build_output or "")
    if failed_build and (_FIX_WORDS.search(text) or not text):
        return Route("build_fix", "A failed build log is attached and the user asks for a fix.",
                     peripherals=peripherals, needs_build=True)
    if _HARDWARE.match(text):
        return Route("hardware", "Starts with a build/flash/serial command.", peripherals=peripherals, needs_build=True)

    asks = text.endswith("?") or bool(_QUESTION_START.match(text))
    wants_code = bool(_CODE_VERBS.search(text))
    # Both run the full agent (code search, memory tools), which can still
    # change code if the message also asks for that.
    if _MEMORY_REQUEST.search(text):
        return Route("project", "Asks the agent to remember something about the project.", peripherals=peripherals)
    if _QUESTION_START.match(text) and _PROJECT_REFERENCE.search(text):
        return Route("project", "A question about this project's own code.", peripherals=peripherals)
    if asks and not wants_code and not _PROJECT_REFERENCE.search(text):
        return Route("question", "A question with no request to change code.", peripherals=peripherals, needs_docs=True)
    if wants_code and not asks:
        return Route("firmware", "Asks to write or change code.", peripherals=peripherals, needs_build=True)
    return None


_ROUTER_PROMPT = """Classify the user's message for an embedded-firmware assistant.
Reply with JSON only, no prose:
{"intent": "question|build_fix|firmware|hardware|continue", "peripherals": ["UART"], "needs_docs": true, "needs_build": false}

question  = explain or look up facts in datasheets; no change to the project's code
project   = a question about the project's own code (where/how something is done), or a request to remember a decision
build_fix = fix a failed build
firmware  = write or change the project's code
hardware  = build, flash or read the serial port
continue  = answers the assistant's previous question or approves its plan"""


def parse_router_reply(reply: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", reply or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("intent") in INTENTS else None


async def route(
    message: str,
    *,
    history: list[dict] | None = None,
    build_output: str = "",
    complete_fn=None,
) -> Route:
    """Rules first; then one structured LLM call; else the general agent."""
    decided = route_by_rules(message, history, build_output)
    if decided is None and complete_fn is not None:
        last = _last_assistant(history)[-600:]
        prompt = (f"Assistant's previous message:\n{last}\n\n" if last else "") + f"User message:\n{message[:2000]}"
        try:
            reply = await complete_fn([
                {"role": "system", "content": _ROUTER_PROMPT},
                {"role": "user", "content": prompt},
            ])
            data = parse_router_reply(str(reply))
        except Exception as exc:  # noqa: BLE001 — routing must never block a run
            log.warning("router LLM call failed: %s", exc)
            data = None
        if data:
            decided = Route(
                data["intent"],
                "Classified by the model.",
                source="llm",
                peripherals=[str(p).upper() for p in data.get("peripherals") or []] or peripherals_in(message),
                needs_docs=bool(data.get("needs_docs")),
                needs_build=bool(data.get("needs_build")),
            )
    if decided is None:
        decided = Route("firmware", "No rule matched; using the general agent.", source="default",
                        peripherals=peripherals_in(message))
    log.info("route intent=%s source=%s reason=%s", decided.intent, decided.source, decided.reason)
    return decided
