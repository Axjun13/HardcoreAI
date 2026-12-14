"""Research/ideation state for component selection and final project context."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from uuid import uuid4

import llm
from schemas import ComponentDefinition
from services.component_resolution import context_to_markdown
from services.hardware import workspace_dir
from services.library_service import get_library, load_registry
from services.free_tier import FREE_RESEARCH_PROMPT_ALLOWANCE


# Catalogue controller cards and PlatformIO board ids are intentionally
# separate namespaces.  This bridge makes a confirmed Research controller
# choice authoritative for the project target instead of leaving a new project
# on its historical Blue Pill default when the user selected an ESP32.
_CONTROLLER_BOARD_IDS = {
    "esp32-devkit-v1": "esp32dev",
    "stm32-blue-pill": "bluepill_f103c8",
}

MAX_CLARIFICATION_ROUNDS = 4


def _user_idea_messages(conversation: str) -> list[str]:
    """Return user-authored messages from a role-labelled transcript.

    Older callers pass plain text, which is treated as one user message.  This
    prevents a long assistant question from inflating the apparent amount of
    information supplied by the user.
    """
    labelled = [
        line.removeprefix("USER:").strip()
        for line in conversation.splitlines()
        if line.startswith("USER:") and line.removeprefix("USER:").strip()
    ]
    return labelled or ([conversation.strip()] if conversation.strip() else [])


def idea_confirmation_message(evaluation: dict[str, Any], conversation: str) -> str:
    """The "confirm what I understood" chat message.

    With a model summary it restates the idea. When the model could not be
    reached there is no summary, so it says so and quotes the user's own
    messages instead of presenting them, glued together, as a research plan.
    """
    if not evaluation.get("degraded"):
        return (
            "I think I have enough to understand your idea.\n\n"
            f"**Here's what I'll research:**\n{evaluation['summary']}\n\n"
            "Does this accurately reflect what you want?"
        )
    messages: list[str] = []
    for message in _user_idea_messages(conversation):
        text = " ".join(message.split())
        if text and text.casefold() not in {m.casefold() for m in messages}:
            messages.append(text[:400])
    quoted = "\n".join(f"- {m}" for m in messages[-8:]) or "- (nothing yet)"
    return (
        "The AI model is unavailable right now, so I couldn't summarise your idea.\n\n"
        f"**Research will start from what you wrote:**\n{quoted}\n\n"
        "Confirm to continue with this, or choose Edit to describe the idea again."
    )


def _understanding_limits(conversation: str) -> tuple[int, bool]:
    """Return a conservative score ceiling and whether READY is possible."""
    messages = _user_idea_messages(conversation)
    meaningful = [message for message in messages if len(message.split()) >= 4]
    user_words = sum(len(message.split()) for message in messages)

    # A detailed one-message brief is welcome, but short back-and-forth answers
    # need more evidence before the UI claims the idea is mostly understood.
    if user_words >= 70:
        return 80, True
    if len(meaningful) >= 3 and user_words >= 24:
        return 75, True
    if len(meaningful) >= 2:
        return 55, False
    return 35, False


def _understanding_fallback(conversation: str, clarification_rounds: int) -> dict[str, Any]:
    """Safe continuity result when the evaluator model is unavailable.

    This intentionally becomes ready after a substantive description (or the
    bounded clarification fallback) so an outage cannot trap somebody in a
    question loop.
    """
    user_messages = _user_idea_messages(conversation)
    words = " ".join(user_messages).split()
    covered = ["goal"] if words else []
    lowered = conversation.casefold()
    if any(term in lowered for term in ("for ", "users", "customer", "child", "patient", "team")):
        covered.append("target/audience")
    if any(term in lowered for term in ("must", "need", "should", "constraint", "budget", "battery", "size")):
        covered.append("requirements/constraints")
    score_ceiling, can_be_ready = _understanding_limits(conversation)
    ready = (can_be_ready and len(words) >= 24) or clarification_rounds >= MAX_CLARIFICATION_ROUNDS
    return {
        "status": "READY" if ready else "NEEDS_CLARIFICATION",
        "understanding": 100 if ready else max(15, min(score_ceiling, len(words) * 3)),
        "covered": covered,
        "missing": [] if ready else ["the primary outcome or one essential constraint"],
        "reason": "Enough context is available to begin research." if ready else "A concise core outcome is still needed.",
        "summary": " ".join(user_messages)[:1200] or "No idea has been described yet.",
        "degraded": True,
    }


async def evaluate_idea_understanding(
    *, conversation: str, provider: str, clarification_rounds: int = 0
) -> dict[str, Any]:
    """Assess whether only *essential* ideation details remain unknown."""
    fallback = _understanding_fallback(conversation, clarification_rounds)
    prompt = (
        "Evaluate how well an embedded-product research request is understood. Score ONLY facts explicitly supplied in "
        "USER messages; assistant questions, guesses, and typical design choices do not count. Use this strict scale: "
        "0-25 vague concept; 26-45 project plus one concrete context; 46-60 goal, operating context, and intended "
        "measurement/output; 61-75 also has a meaningful constraint or validation target; 76-100 is a detailed brief. "
        "READY is allowed only if the user has supplied at least three distinct essentials: goal/problem, operating "
        "environment or target, intended measurement/output, constraint/safety requirement, or interface/scale. "
        "Otherwise return NEEDS_CLARIFICATION and name the most useful missing detail. Do not award points for details "
        "that research could merely infer. Return JSON only with status (READY or NEEDS_CLARIFICATION), understanding "
        "(0-100), covered (string array), missing (string array), reason, and summary.\n\nCONVERSATION:\n"
        + conversation[-12000:]
    )
    try:
        raw = await llm.complete(provider or "deepseek", [
            {"role": "system", "content": "You are a strict completeness evaluator. Output valid JSON only."},
            {"role": "user", "content": prompt},
        ])
        text = str(raw).strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        result = json.loads(text)
        if not isinstance(result, dict) or result.get("status") not in {"READY", "NEEDS_CLARIFICATION"}:
            return fallback
        result["understanding"] = max(0, min(100, int(result.get("understanding", 0))))
        result["covered"] = [str(value) for value in result.get("covered", [])]
        result["missing"] = [str(value) for value in result.get("missing", [])]
        result["reason"] = str(result.get("reason") or "")
        result["summary"] = str(result.get("summary") or conversation.strip())
        result["degraded"] = False
        score_ceiling, can_be_ready = _understanding_limits(conversation)
        result["understanding"] = min(result["understanding"], score_ceiling)
        # The model's judgement is advisory: do not let a short, vague exchange
        # become READY simply because it recognises a familiar product category.
        if not can_be_ready or len(set(value.casefold() for value in result["covered"])) < 3:
            result["status"] = "NEEDS_CLARIFICATION"
            if not result["missing"]:
                result["missing"] = ["the intended measurement/output and one practical constraint"]
            if not result["reason"]:
                result["reason"] = "A little more project-specific detail is needed before research can begin."
        if clarification_rounds >= MAX_CLARIFICATION_ROUNDS and result["status"] == "NEEDS_CLARIFICATION":
            result.update({"status": "READY", "understanding": 100, "missing": [],
                           "reason": "The clarification fallback was reached; confirm or edit the captured understanding."})
        return result
    except Exception as exc:
        # Keep the bounded fallback (an outage must not trap the user in a
        # question loop) but report why, so the UI can say it is an estimate.
        fallback["error"] = " ".join(str(exc).split())[:300] or type(exc).__name__
        return fallback


def selected_target_board_id(components: list[dict[str, Any]]) -> str | None:
    """Return one unambiguous board target represented by selected parts.

    Multiple controller boards are left unresolved so comparison/co-processor
    designs never silently pick one.  Registry ids are also accepted directly
    for dynamically discovered cards that already use the PlatformIO id.
    """
    from boards.registry import registry

    candidates: list[str] = []
    for component in components or []:
        component_id = str(component.get("id") or "").strip()
        mapped = _CONTROLLER_BOARD_IDS.get(component_id)
        if mapped:
            candidates.append(mapped)
            continue
        category = str(component.get("category") or "").casefold()
        visual_type = str(component.get("visual_type") or "").casefold()
        if ("microcontroller" in category or visual_type == "board") and registry.get(component_id):
            candidates.append(component_id)
    unique = list(dict.fromkeys(candidates))
    return unique[0] if len(unique) == 1 else None


def research_dir(project_id: str) -> Path:
    path = workspace_dir(project_id) / ".hardcoreai"
    path.mkdir(parents=True, exist_ok=True)
    return path


def research_state_path(project_id: str) -> Path:
    return research_dir(project_id) / "research_state.json"


def load_research_state(project_id: str) -> dict[str, Any]:
    path = research_state_path(project_id)
    if not path.exists():
        return normalize_research_state({
            "ideas": [],
            "summary": "",
            "recommendations": [],
            "selected_components": [],
            "decision_notes": "",
        })
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return normalize_research_state(data if isinstance(data, dict) else {})
    except Exception:
        return normalize_research_state({})


def save_research_state(project_id: str, state: dict[str, Any]) -> Path:
    path = research_state_path(project_id)
    # Replace atomically so a simultaneous UI reload or background sync can
    # never observe a partially written JSON document.
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(normalize_research_state(state), indent=2), encoding="utf-8")
    temporary.replace(path)
    return path


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_research_context(*, title: str = "", idea: str = "") -> dict[str, Any]:
    """Create one isolated ideation window."""
    now = _now_iso()
    context_id = uuid4().hex
    clean_idea = idea.strip()
    return {
        "id": context_id,
        "title": title.strip() or clean_idea[:48] or "New idea",
        "messages": ([{"role": "user", "content": clean_idea}] if clean_idea else []),
        "summary": "",
        "recommendations": [],
        "selected_component_ids": [],
        "selected_components": [],
        "decision_notes": "",
        "created_at": now,
        "updated_at": now,
    }


def normalize_research_state(state: dict[str, Any]) -> dict[str, Any]:
    """Upgrade the original single-window state without breaking old projects."""
    normalized = dict(state or {})
    normalized.setdefault("ideas", [])
    normalized.setdefault("summary", "")
    normalized.setdefault("recommendations", [])
    normalized.setdefault("selected_components", [])
    normalized.setdefault("decision_notes", "")
    normalized.setdefault("condensed_state", normalized.get("summary", ""))
    normalized.setdefault("stage", "ideation")
    normalized.setdefault("idea_understanding", {"status": "NEEDS_CLARIFICATION", "understanding": 0, "covered": [], "missing": []})
    normalized.setdefault("clarification_rounds", 0)
    normalized.setdefault("plan_markdown", "")
    normalized.setdefault("components_markdown", "")
    normalized.setdefault("verification_markdown", "")
    normalized.setdefault("final_markdown", "")
    normalized.setdefault("pin_diagram_markdown", "")
    normalized.setdefault("connection_diagram_markdown", "")
    normalized.setdefault("configuration_markdown", "")
    normalized.setdefault("pin_configuration", {})
    normalized.setdefault("component_verifications", [])
    normalized.setdefault("pin_assignments", [])
    normalized.setdefault("design_issues", [])
    normalized.setdefault("board_requirements", {})
    normalized.setdefault("todos", [])
    normalized.setdefault("review_revision", 0)
    normalized.setdefault("verification_activity", {})
    normalized.setdefault("board_selection", {})
    normalized.setdefault("target_board_id", None)
    # This is intentionally independent of workflow progress.  It measures
    # completed Research prompts and drives the one-time Free checkpoint.
    normalized["research_prompt_count"] = max(0, int(normalized.get("research_prompt_count") or 0))
    normalized.setdefault("free_research_checkpoint_pending", False)
    normalized.setdefault("free_research_checkpoint_completed", False)
    normalized["prompt_efficiency"] = {
        "used_prompts": normalized["research_prompt_count"],
        "allowance": FREE_RESEARCH_PROMPT_ALLOWANCE,
        "percent": min(100, round(normalized["research_prompt_count"] / FREE_RESEARCH_PROMPT_ALLOWANCE * 100)),
    }

    contexts = normalized.get("contexts")
    if not isinstance(contexts, list):
        contexts = []
    contexts = [item for item in contexts if isinstance(item, dict) and item.get("id")]

    # Convert meaningful legacy state into the first context once.
    if not contexts and any(
        normalized.get(key)
        for key in ("ideas", "summary", "recommendations", "selected_components", "decision_notes")
    ):
        legacy = new_research_context(title="Original research")
        legacy["messages"] = [
            {"role": "user", "content": str(idea)}
            for idea in normalized.get("ideas") or []
            if str(idea).strip()
        ]
        legacy["summary"] = normalized.get("summary", "")
        legacy["recommendations"] = normalized.get("recommendations") or []
        legacy["selected_components"] = normalized.get("selected_components") or []
        legacy["selected_component_ids"] = [
            item.get("id") for item in legacy["selected_components"] if item.get("id")
        ]
        legacy["decision_notes"] = normalized.get("decision_notes", "")
        contexts.append(legacy)

    for context in contexts:
        context.setdefault("title", "Idea")
        context.setdefault("messages", [])
        context.setdefault("summary", "")
        context.setdefault("recommendations", [])
        context.setdefault("selected_component_ids", [])
        context.setdefault("selected_components", [])
        context.setdefault("decision_notes", "")
        context.setdefault("idea_understanding", normalized["idea_understanding"])
        context.setdefault("clarification_rounds", 0)
        context.setdefault("created_at", _now_iso())
        context.setdefault("updated_at", context["created_at"])

    normalized["contexts"] = contexts
    active_id = normalized.get("active_context_id")
    if not any(item["id"] == active_id for item in contexts):
        active_id = contexts[0]["id"] if contexts else None
    normalized["active_context_id"] = active_id
    return normalized


def selected_component_ids(state: dict[str, Any]) -> list[str]:
    """Return the deduplicated project decision across every idea window."""
    normalized = normalize_research_state(state)
    ids: list[str] = []
    contexts = normalized.get("contexts") or []
    for context in contexts:
        ids.extend(str(item) for item in context.get("selected_component_ids") or [] if item)
        ids.extend(
            str(item["id"])
            for item in context.get("selected_components") or []
            if item.get("id")
        )
    if not contexts:
        for item in normalized.get("selected_components") or []:
            if item.get("id"):
                ids.append(str(item["id"]))
    return list(dict.fromkeys(ids))


def research_goal_text(state: dict[str, Any], latest: str = "") -> str:
    """Return the complete conversation used for ranking and web discovery.

    Assistant turns matter here: if the advisor names an exact part, the same
    part must be eligible for a selectable card instead of being lost because
    only user messages were ranked.
    """
    normalized = normalize_research_state(state)
    parts: list[str] = []
    for context in normalized.get("contexts") or []:
        parts.extend(
            str(message.get("content", "")).strip()
            for message in context.get("messages") or []
            if str(message.get("content", "")).strip()
        )
    if normalized.get("summary"):
        parts.append(str(normalized["summary"]))
    if latest.strip():
        parts.append(latest.strip())
    return "\n".join(dict.fromkeys(parts))


_COMPONENT_RANKING_STOP_WORDS = {
    "about", "after", "also", "and", "are", "build", "could", "for", "from",
    "have", "idea", "into", "make", "mains", "monitor", "monitoring", "need",
    "project", "research", "system", "that", "the", "this", "usage", "using",
    "want", "with", "your",
}


def _component_score(component: ComponentDefinition, terms: set[str]) -> int:
    haystack = " ".join([
        component.id,
        component.name,
        component.category,
        component.description,
        " ".join(component.aliases or []),
    ]).casefold()
    # Whole-word matching prevents ordinary conversation words from matching
    # nearly every catalogue row and turning arbitrary entries into suggestions.
    score = sum(
        3 for term in terms
        if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", haystack)
    )
    if component.library_ids or component.library_name:
        score += 1
    if component.buy_links:
        score += 1
    if component.datasheet_url:
        score += 1
    return score


_CONTROLLER_CATEGORY_RE = re.compile(r"micro|controller|board|mcu|devkit", re.I)
_GENERIC_NAME_WORDS = {
    "sensor", "module", "display", "board", "breakout", "the", "with", "and",
    "for", "environmental", "digital", "analog", "temperature", "humidity",
}


def _part_key(component: ComponentDefinition) -> str:
    """Key shared by catalogue rows that describe the same physical part.

    Discovery stores one row per web hit, so "SSD1306 OLED Display" and
    "SSD1306 OLED Display 128x64 (I2C)" are separate rows. The part number
    (first word with letters and digits) is the same, so they are one part.
    Controller boards are left alone: "ESP32 DevKit" and "ESP32-S3" differ.
    """
    if _CONTROLLER_CATEGORY_RE.search(component.category or ""):
        return component.id
    first = re.sub(r"[^a-z0-9\-]", "", (component.name or "").split(" ")[0].casefold()) if component.name else ""
    if len(first) >= 4 and re.search(r"\d", first) and re.search(r"[a-z]", first):
        return first
    return component.id


def _component_keys(component: ComponentDefinition) -> set[str]:
    keys = {_part_key(component).casefold(), component.id.casefold(), component.name.casefold()}
    keys.update(alias.casefold() for alias in component.aliases or [] if len(alias) >= 4)
    return {key for key in keys if key}


_NEGATION_RE = re.compile(
    r"(?:\b(?:don'?t|do not|doesn'?t|no longer|won'?t)\s+(?:need|want|use|require)"
    r"|\b(?:remove|drop|exclude|discard|skip|replace)"
    r"|\bget rid of"
    r"|\binstead of)"
    r"\s+(?:the\s+|a\s+|an\s+|any\s+)?([^.,;!?\n]+)",
    re.I,
)
_DISCARDED_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9\-]*\d[A-Za-z0-9\-]*)\s+(?:is|was|has been)\s+(?:discarded|removed|dropped|not needed)",
    re.I,
)
_REQUEST_RE = re.compile(
    r"\b(?:add|include|need|want|use|keep)\s+(?:the\s+|a\s+|an\s+|back\s+)?([^.,;!?\n]+)",
    re.I,
)


def _phrase_matches(component: ComponentDefinition, phrase: str) -> bool:
    lowered = phrase.casefold()
    head = " ".join(re.findall(r"[a-z0-9][a-z0-9.\-]*", lowered)[:5])
    key = _part_key(component).casefold()
    if key != component.id.casefold() and re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", head):
        return True
    return any(len(value) >= 5 and value in lowered for value in (component.name.casefold(), component.id.casefold()))


def user_part_decisions(goal: str, catalogue: dict[str, ComponentDefinition]) -> tuple[set[str], set[str]]:
    """Return (requested_ids, rejected_ids) from "add X" / "I don't need X".

    Decisions are applied in the order they were said, so "drop the DHT22"
    followed later by "actually keep the DHT22" ends with it requested.
    """
    events: list[tuple[int, str, str]] = []
    for match in _NEGATION_RE.finditer(goal):
        events.append((match.start(), "reject", match.group(1)))
    for match in _DISCARDED_RE.finditer(goal):
        events.append((match.start(), "reject", match.group(1)))
    for match in _REQUEST_RE.finditer(goal):
        before = goal[max(0, match.start() - 14):match.start()].casefold()
        if re.search(r"n'?t\s*$|\bnot\s*$|no longer\s*$", before):
            continue  # the "need X" inside "don't need X"
        events.append((match.start(), "request", match.group(1)))
    requested: set[str] = set()
    rejected: set[str] = set()
    for _pos, kind, phrase in sorted(events):
        for component in catalogue.values():
            if not _phrase_matches(component, phrase):
                continue
            if kind == "reject":
                rejected.add(component.id)
                requested.discard(component.id)
            else:
                requested.add(component.id)
                rejected.discard(component.id)
    return requested, rejected


def _named_by_words(component: ComponentDefinition, goal_words: set[str]) -> bool:
    """True when every distinctive word of the part's name was said.

    "capacitive soil moisture sensor (v1.2, analog output)" names the catalogue
    row "Capacitive Soil Moisture Sensor v1.2" even without the exact string.
    """
    tokens = [
        token for token in re.findall(r"[a-z0-9][a-z0-9.\-]*", component.name.casefold())
        if token not in _GENERIC_NAME_WORDS and len(token) >= 3
    ]
    has_part_number = any(re.search(r"\d", token) for token in tokens)
    return (len(tokens) >= 3 or (has_part_number and len(tokens) >= 2)) and all(
        token in goal_words for token in tokens
    )


def recommend_components(
    *,
    catalogue: dict[str, ComponentDefinition],
    goal: str,
    limit: int = 8,
    preferred_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    words = {
        word.strip(".,;:()[]{}").casefold()
        for word in goal.split()
        if len(word.strip(".,;:()[]{}")) >= 3
        and word.strip(".,;:()[]{}").casefold() not in _COMPONENT_RANKING_STOP_WORDS
    }
    goal_words = set(re.findall(r"[a-z0-9][a-z0-9.\-]*[a-z0-9]|[a-z0-9]", goal.casefold()))
    lowered_goal = goal.casefold()
    requested_ids, rejected_ids = user_part_decisions(goal, catalogue)
    mentioned_ids = list(requested_ids)
    for component in catalogue.values():
        exact_names = [component.name, component.id, *(component.aliases or [])]
        if any(
            len(value.strip()) >= 5
            and value.casefold() in lowered_goal
            for value in exact_names
        ) or _named_by_words(component, goal_words):
            mentioned_ids.append(component.id)
    prioritized_ids = [
        component_id
        for component_id in dict.fromkeys([*mentioned_ids, *(preferred_ids or [])])
        if component_id not in rejected_ids
    ]
    # A rejected part also rejects its duplicate rows (same part number).
    rejected_keys = {_part_key(catalogue[cid]) for cid in rejected_ids if cid in catalogue}
    must_show = set(prioritized_ids) & set(mentioned_ids)
    preferred = {component_id: index for index, component_id in enumerate(prioritized_ids)}
    ranked = sorted(
        catalogue.values(),
        key=lambda component: (
            0 if component.id in preferred else 1,
            preferred.get(component.id, 0),
            -_component_score(component, words),
            component.category,
            component.name,
        ),
    )
    # Do not pad a short result with zero-relevance catalogue rows.  An empty
    # list is more useful than suggesting a random display or relay.
    relevant: list[ComponentDefinition] = []
    seen_keys: set[str] = set()
    for component in ranked:
        if not (component.id in preferred or _component_score(component, words) > 0):
            continue
        key = _part_key(component)
        if component.id in rejected_ids or key in rejected_keys or key in seen_keys:
            continue  # unwanted, or a duplicate row of a part already listed
        if len(relevant) >= limit and (component.id not in must_show or len(relevant) >= limit + 6):
            continue  # full, but parts the user named still get a card
        seen_keys.add(key)
        relevant.append(component)

    result = []
    registry = load_registry()
    for component in relevant:
        library_references = list(component.library_ids or [])
        if component.library_name and component.library_name not in library_references:
            library_references.append(component.library_name)
        library_links = []
        for reference in library_references:
            lowered = str(reference).casefold()
            library = get_library(str(reference)) or next(
                (
                    item for item in registry
                    if lowered in {
                        str(item.get("name", "")).casefold(),
                        str(item.get("pio_name", "")).casefold(),
                    }
                ),
                None,
            )
            if library:
                library_links.append({
                    "id": library["id"],
                    "name": library["name"],
                    "url": library.get("homepage"),
                    "pio_name": library.get("pio_name"),
                })
        buy_links = component.buy_links or [
            {
                "vendor": "Mouser search",
                "url": f"https://www.mouser.in/c/?q={quote_plus(component.name)}",
            },
            {
                "vendor": "DigiKey search",
                "url": f"https://www.digikey.in/en/products/result?keywords={quote_plus(component.name)}",
            },
        ]
        result.append({
            "id": component.id,
            "name": component.name,
            "category": component.category,
            "description": component.description,
            "thumbnail": component.thumbnail,
            "visual_type": component.visual_type,
            "library_ids": component.library_ids,
            "library_name": component.library_name,
            "library_links": library_links,
            "buy_links": buy_links,
            "datasheet_url": component.datasheet_url,
            "aliases": component.aliases,
            "source_url": component.source_url,
            "source_name": component.source_name,
            "image_source_url": component.image_source_url,
            "discovery_query": component.discovery_query,
            "discovered_at": component.discovered_at.isoformat() if component.discovered_at else None,
            "verified_at": component.verified_at.isoformat() if component.verified_at else None,
            "protocols": component.protocols,
            "verification_sources": component.verification_sources,
            "pins": [pin.model_dump() for pin in component.pins],
            "difference": _difference_line(component),
        })
    return result


def _difference_line(component: ComponentDefinition) -> str:
    category = component.category.lower()
    if "display" in category:
        return "Display/output component; compare interface pins, voltage, resolution, and library support."
    if "sensor" in category:
        return "Sensor/input component; compare signal type, voltage, accuracy, sampling rate, and library support."
    if "actuator" in category or "motor" in category:
        return "Actuator/driver component; compare current rating, control pins, voltage, and protection needs."
    if component.library_ids or component.library_name:
        return "Has a known firmware library path, which reduces integration time."
    return "Generic component; compare pin roles, voltage, and datasheet requirements before selecting."


def render_plan_markdown(project_name: str, state: dict[str, Any]) -> str:
    """Create the durable plan produced when ideation is confirmed."""
    normalized = normalize_research_state(state)
    conversation = []
    for context in normalized.get("contexts") or []:
        conversation.extend(
            item.get("content", "").strip()
            for item in context.get("messages") or []
            if item.get("role") == "user" and item.get("content", "").strip()
        )
    requirements = "\n".join(f"- {item}" for item in dict.fromkeys(conversation)) or "- No detailed requirements recorded."
    # `summary` holds the latest chat reply, not the goal. The idea check's
    # one-paragraph summary is the goal; fall back to the user's first message.
    understanding = normalized.get("idea_understanding") or {}
    goal = str(understanding.get("summary") or "").strip() if isinstance(understanding, dict) else ""
    if not goal and conversation:
        goal = conversation[0]
    return f"""# {project_name} Plan

## Goal

{goal or 'Build the embedded-system idea discussed in Research.'}

## Confirmed Requirements

{requirements}

## Implementation Approach

1. Select compatible board-level components and interfaces.
2. Verify voltage levels, pin availability, library support, and integration risks.
3. Configure the target, pins, and PlatformIO dependencies.
4. Implement firmware in small testable modules.
5. Build and resolve all compiler/linker errors.
6. Flash when a compatible device is connected; otherwise stop after a successful build.

## Open Decisions

- Exact component variants, pin mapping, and purchasing cost are finalized in the component review.
"""


def render_components_markdown(state: dict[str, Any]) -> str:
    """Create the selected component contract used by the verification context."""
    selected = normalize_research_state(state).get("selected_components") or []
    blocks = []
    for item in selected:
        pins = ", ".join(pin.get("label") or pin.get("name", "") for pin in item.get("pins") or []) or "See datasheet"
        libraries = ", ".join([*(item.get("library_ids") or []), *([item["library_name"]] if item.get("library_name") else [])]) or "Framework/bare driver"
        blocks.append(
            f"## {item.get('name', item.get('id'))}\n\n"
            f"- Catalogue ID: `{item.get('id')}`\n"
            f"- Role: {item.get('description') or item.get('category', 'Component')}\n"
            f"- Pins: {pins}\n"
            f"- Libraries: {libraries}\n"
            f"- Datasheet: {item.get('datasheet_url') or 'Not catalogued'}\n"
            f"- Price: To be confirmed from the linked supplier at purchase time\n"
        )
    return "# Selected Components\n\n" + ("\n".join(blocks) if blocks else "No components selected.\n")


def render_verification_markdown(
    *, project_name: str, board: dict[str, Any], state: dict[str, Any], component_context: dict[str, Any]
) -> str:
    """Verify the selected set without inventing electrical or pricing facts."""
    components = component_context.get("components") or []
    libraries = component_context.get("libraries") or []
    rows = []
    for component in components:
        pin_count = len(component.get("pins") or {})
        rows.append(
            f"| {component.get('display_name')} | {component.get('category')} | {pin_count} catalogue pins | "
            f"{', '.join(component.get('library_ids') or []) or 'No external library'} | Needs board-pin assignment |"
        )
    component_table = "\n".join(rows) or "| None | - | - | - | Select components first |"
    library_lines = "\n".join(
        f"- {lib.get('name', lib.get('id'))}: `{lib.get('pio_name') or 'bundled/framework'}`"
        for lib in libraries
    ) or "- No third-party libraries inferred."
    return f"""# {project_name} Component Verification

## Target

- Board: {board.get('label')} (`{board.get('id')}`)
- MCU/family: {board.get('mcu')} / {board.get('family')}

## Compatibility Matrix

| Component | Role | Pin demand | Library | Verification |
|---|---|---:|---|---|
{component_table}

## Required Libraries

{library_lines}

## Wiring And Power Checks

- Confirm every component's operating voltage and logic level from its datasheet before wiring.
- Assign concrete MCU pins without conflicts, reserving required bus pins and debugger pins.
- Add pull-ups, level shifting, current limiting, flyback protection, or a separate supply where required.
- The current catalogue does not contain stable regional prices, so total pricing remains pending supplier quotes; purchase links are retained in the component cards.

## Result

The selected parts have a viable software integration path. Electrical compatibility is conditional on the final pin/voltage assignment above; unresolved items must be closed before flashing hardware.
"""


def render_final_markdown(project_name: str, state: dict[str, Any]) -> str:
    normalized = normalize_research_state(state)
    decision = normalized.get("board_selection") or {}
    selected_board = (decision.get("selected") or {}).get("board") or {}
    reasons = (decision.get("selected") or {}).get("reasons") or []
    warnings = (decision.get("selected") or {}).get("warnings") or []
    alternatives = [
        item for item in (decision.get("candidates") or [])[1:4]
        if (item.get("board") or {}).get("id")
    ]
    board_review = (
        f"- Selected: **{selected_board.get('label')}** (`{selected_board.get('id')}`)\n"
        f"- MCU/family: {selected_board.get('mcu')} / {selected_board.get('family')}\n"
        f"- Frameworks: {', '.join(selected_board.get('frameworks') or []) or 'Unresolved'}\n"
        f"- Selection confidence: {decision.get('confidence', 'unresolved')}\n"
        f"- Registry targets considered: {decision.get('registry_size', 0)}\n"
        + ("- Reasons:\n" + "\n".join(f"  - {item}" for item in reasons) + "\n" if reasons else "")
        + ("- Warnings:\n" + "\n".join(f"  - {item}" for item in warnings) + "\n" if warnings else "")
        + ("- Other ranked candidates:\n" + "\n".join(
            f"  - {(item.get('board') or {}).get('label')} (`{(item.get('board') or {}).get('id')}`)"
            for item in alternatives
        ) if alternatives else "")
        if selected_board else "Board selection has not run."
    )
    return f"""# {project_name} Final Review

## Plan

{normalized.get('plan_markdown') or 'Plan not generated.'}

## Board Selection

{board_review}

## Components

{normalized.get('components_markdown') or 'Components not confirmed.'}

## Verification

{normalized.get('verification_markdown') or 'Verification not complete.'}

## Pin Diagram

{normalized.get('pin_diagram_markdown') or 'Pin diagram not generated.'}

## Connection Diagram

{normalized.get('connection_diagram_markdown') or 'Connection diagram not generated.'}

## Applied Configuration

{normalized.get('configuration_markdown') or 'Configuration not generated.'}

## TODO

{chr(10).join(f"- [{'x' if item.get('status') == 'completed' else ' '}] {item.get('label')}" for item in normalized.get('todos') or []) or '- [ ] No execution TODO was generated.'}
"""


def research_fallback_response(
    *,
    idea: str,
    recommendations: list[dict[str, Any]],
    history: list[dict[str, str]] | None = None,
    stage: str = "ideation",
) -> str:
    if stage == "final_review":
        return (
            "I couldn’t reach the selected model to answer that final-review question. "
            "The plan has not been changed. Please retry when the model connection is available, "
            "or submit a direct edit and I’ll apply it to the review."
        )
    if stage == "ideation":
        prior_user_turns = [
            item.get("content", "").strip()
            for item in (history or [])
            if item.get("role") == "user" and item.get("content", "").strip()
        ]
        lowered = idea.casefold()
        frustrated = any(
            phrase in lowered
            for phrase in ("wdym", "what do you mean", "i was clear", "already told", "i just said")
        )
        if frustrated:
            return (
                "You’re right—you were clear, and I shouldn’t have asked you to repeat it. I’ve kept "
                "the requirements from your earlier messages. We can move on to component selection now, "
                "unless there’s one detail you specifically want to explore first."
            )
        if prior_user_turns or len(idea.split()) >= 16:
            return (
                "That makes the direction clear. I’ve captured the details you added, and I won’t make "
                "you restate them. The useful next step is to turn those product requirements into concrete "
                "hardware tradeoffs. If the direction feels right, confirm the idea and we’ll choose parts; "
                "otherwise, tell me which detail you want to explore further."
            )
        return (
            "I’m with you. Before we choose hardware, what would make this idea feel successful to you in "
            "day-to-day use? One concrete behavior or must-have is enough to start shaping it."
        )
    names = ", ".join(item["name"] for item in recommendations[:5])
    return (
        f"For the current requirements, I’d compare {names or 'the available parts'} next. "
        "Let’s choose based on electrical compatibility, pin usage, power, and library support."
    )


def research_chat_messages(
    *,
    idea: str,
    recommendations: list[dict[str, Any]],
    history: list[dict[str, str]] | None = None,
    stage: str = "ideation",
    review_context: str = "",
    board_context: str = "",
) -> list[dict[str, str]]:
    """Build phase-aware chat messages without leaking catalogue mechanics into ideation."""
    names = "\n".join(
        f"- {item['name']} ({item['id']}): {item.get('difference', '')}"
        for item in recommendations[:8]
    )
    prior = [
        {"role": item.get("role", "user"), "content": item.get("content", "")}
        for item in (history or [])[-10:]
        if item.get("role") in {"user", "assistant"} and item.get("content")
    ]
    if stage == "ideation":
        system = (
            "You are a warm, curious embedded-product design partner in the IDEATION phase. "
            "Have a natural conversation about what the person wants to make and why. Explore the "
            "experience, use case, must-haves, and meaningful constraints before choosing hardware. "
            "Ask at most one high-value question per turn when something important is unknown. If the "
            "idea is already clear, reflect it back and offer one or two possible directions in plain "
            "prose. Do not output a decision state, requirements report, or component inventory. Do not "
            "use headings such as Goal, Constraints, Capabilities, Tradeoffs, or Recommended direction. "
            "The catalogue matches below are private background only: do not enumerate or recommend them "
            "unless the user explicitly asks about parts. Keep the reply conversational and under 160 words."
        )
    elif stage == "final_review":
        system = (
            "You are reviewing a completed embedded-system implementation plan with the user. "
            "Answer the user's question directly from the final-review context below. Explain tradeoffs, "
            "risks, wiring, components, pins, and TODO items accurately. Do not claim the plan was changed "
            "or work was executed. If the user asks for a change, tell them to submit it as an edit in the "
            "Final Review composer. Keep the answer concise and under 220 words.\n\n"
            f"FINAL REVIEW CONTEXT:\n{review_context[-14000:] or 'No final-review artifact is available.'}"
        )
    else:
        system = (
            "You are an exact embedded-systems component advisor. The idea has moved past open ideation. "
            "Help make a firm component decision: compare relevant parts, voltage and current needs, bus "
            "and pin usage, physical/power tradeoffs, and firmware library support. Be direct, call out bad "
            "fits, and end with the next concrete selection decision. Keep it under 200 words."
        )
    if board_context:
        system += (
            f"\n\nTARGET BOARD: {board_context}. This board is fixed. Design around it and do not "
            "recommend, compare against, or switch to a different controller board unless the user "
            "explicitly asks to change the board."
        )
    return [
        {"role": "system", "content": system},
        *prior,
        {
            "role": "user",
            "content": (
                f"Latest message:\n{idea}\n\nPrivate catalogue matches (use only as allowed above):\n"
                f"{names or '- No close catalogue matches yet.'}"
            ),
        },
    ]


async def stream_research_response(
    *,
    idea: str,
    recommendations: list[dict[str, Any]],
    provider: str = "deepseek",
    history: list[dict[str, str]] | None = None,
    stage: str = "ideation",
    review_context: str = "",
    board_context: str = "",
) -> AsyncIterator[str]:
    """Yield the research reply directly from the provider."""
    async for chunk in llm.stream(
        provider,
        research_chat_messages(
            idea=idea,
            recommendations=recommendations,
            history=history,
            stage=stage,
            review_context=review_context,
            board_context=board_context,
        ),
    ):
        yield chunk


async def summarize_with_deepseek_or_fallback(
    *,
    idea: str,
    recommendations: list[dict[str, Any]],
    provider: str = "deepseek",
    history: list[dict[str, str]] | None = None,
    stage: str = "ideation",
    board_context: str = "",
) -> str:
    fallback = research_fallback_response(
        idea=idea,
        recommendations=recommendations,
        history=history,
        stage=stage,
    )
    try:
        text = await llm.complete(provider, research_chat_messages(
            idea=idea,
            recommendations=recommendations,
            history=history,
            stage=stage,
            board_context=board_context,
        ))
        return text.strip() or fallback
    except Exception:
        return fallback


async def condense_research_with_deepseek(state: dict[str, Any]) -> tuple[str, bool]:
    """Create the single project handoff from all isolated idea windows."""
    normalized = normalize_research_state(state)
    sections: list[str] = []
    for context in normalized.get("contexts") or []:
        chosen = ", ".join(
            item.get("name", item.get("id", ""))
            for item in context.get("selected_components") or []
        ) or "No components selected"
        sections.append(
            f"Idea: {context.get('title', 'Idea')}\n"
            f"State: {context.get('summary') or 'No summary'}\n"
            f"Chosen: {chosen}\n"
            f"Notes: {context.get('decision_notes') or 'None'}"
        )
    source = "\n\n".join(sections) or "No research contexts have been created."
    fallback = (
        "Project decision state:\n" + source +
        "\n\nNext step: verify the board, wiring, voltage levels, and library compatibility before Act mode."
    )
    try:
        text = await llm.complete("deepseek", [
            {
                "role": "system",
                "content": (
                    "Condense multiple embedded-product ideation windows into one authoritative "
                    "implementation handoff. Preserve chosen parts, constraints, unresolved risks, "
                    "and the next action. Do not invent decisions. Keep it under 240 words."
                ),
            },
            {"role": "user", "content": source},
        ])
        return (text.strip() or fallback, True)
    except Exception:
        return (fallback, False)


def render_project_readme(
    *,
    project_name: str,
    board: dict[str, Any],
    research_state: dict[str, Any],
    component_context: dict[str, Any],
) -> str:
    selected = research_state.get("selected_components") or []
    selected_lines = "\n".join(
        f"- {item.get('name', item.get('id'))} ({item.get('id')})"
        for item in selected
    ) or "- No research selections recorded."
    return f"""# {project_name}

## Target Board

- Board: {board.get('label')} (`{board.get('id')}`)
- MCU: {board.get('mcu')}
- Family: {board.get('family')}
- Frameworks: {', '.join(board.get('frameworks') or [])}

## Research Decision

{research_state.get('summary') or 'No condensed research summary recorded yet.'}

## Selected Components

{selected_lines}

## Component, Pin, And Library Context

```text
{context_to_markdown(component_context)}
```

## Notes

{research_state.get('decision_notes') or 'No extra decision notes.'}

## Act Mode Handoff

Use this README plus `plan.md`, `verification.md` and `pinconnection.md` as the
condensed state for code generation. The agent's `component_context()` tool
returns the resolved parts, pins and libraries; it is not a project file.
"""
