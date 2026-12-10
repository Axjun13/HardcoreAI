import asyncio

from schemas import ComponentDefinition, Pin
import services.research as research_service
from services.research import (
    MAX_CLARIFICATION_ROUNDS,
    evaluate_idea_understanding,
    new_research_context,
    normalize_research_state,
    research_chat_messages,
    research_fallback_response,
    recommend_components,
    research_goal_text,
    render_project_readme,
    selected_target_board_id,
    selected_component_ids,
)


def test_understanding_evaluator_returns_structured_ready_result(monkeypatch):
    async def complete(*_args, **_kwargs):
        return '{"status":"READY","understanding":96,"covered":["goal","scope","output"],"missing":[],"reason":"Defined.","summary":"Build a battery-powered garden monitor."}'

    monkeypatch.setattr(research_service.llm, "complete", complete)
    result = asyncio.run(evaluate_idea_understanding(
        conversation=("USER: Build a battery-powered garden monitor that reports soil moisture.\n"
                      "USER: It will send readings over Wi-Fi to a phone dashboard.\n"
                      "USER: It must last a week between charges and be safe outdoors."),
        provider="cloud",
    ))

    assert result["status"] == "READY"
    assert result["understanding"] == 75
    assert result["missing"] == []


def test_understanding_evaluator_failure_has_bounded_non_looping_fallback(monkeypatch):
    async def unavailable(*_args, **_kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(research_service.llm, "complete", unavailable)
    result = asyncio.run(evaluate_idea_understanding(
        conversation="A small embedded monitor.",
        provider="cloud",
        clarification_rounds=MAX_CLARIFICATION_ROUNDS,
    ))

    assert result["status"] == "READY"
    assert result["understanding"] == 100
    assert result["degraded"] is True


def test_understanding_evaluator_caps_short_vague_exchange(monkeypatch):
    async def complete(*_args, **_kwargs):
        return '{"status":"READY","understanding":70,"covered":["goal","scope"],"missing":[],"reason":"Defined.","summary":"Energy monitor."}'

    monkeypatch.setattr(research_service.llm, "complete", complete)
    result = asyncio.run(evaluate_idea_understanding(
        conversation="USER: I have to make an energy monitoring system.\nUSER: Mains electricity usage.",
        provider="cloud",
    ))

    assert result["status"] == "NEEDS_CLARIFICATION"
    assert result["understanding"] <= 35
    assert result["missing"]


def test_research_prompt_is_conversational_during_ideation_and_decisive_later():
    recommendations = [{
        "id": "ssd1306",
        "name": "SSD1306 OLED",
        "difference": "Compare display voltage and I2C pins.",
    }]

    ideation = research_chat_messages(
        idea="I want to build a smartwatch",
        recommendations=recommendations,
        stage="ideation",
    )[0]["content"]
    selection = research_chat_messages(
        idea="Which display should I use?",
        recommendations=recommendations,
        stage="component_selection",
    )[0]["content"]

    assert "natural conversation" in ideation
    assert "Do not output a decision state" in ideation
    assert "component advisor" in selection
    assert "voltage and current" in selection


def test_final_review_prompt_is_grounded_in_the_saved_artifact():
    prompt = research_chat_messages(
        idea="Why is PA5 used for the clock?",
        recommendations=[],
        stage="final_review",
        review_context="# Final Review\n\nSPI clock is assigned to PA5.",
    )[0]["content"]

    assert "reviewing a completed" in prompt
    assert "SPI clock is assigned to PA5" in prompt
    assert "Do not claim the plan was changed" in prompt


def test_research_fallback_does_not_repeat_a_clarifying_loop():
    response = research_fallback_response(
        idea="wdym, i thought i was pretty clear",
        recommendations=[],
        history=[
            {"role": "user", "content": "A compact Wi-Fi watch with gesture controls"},
            {"role": "assistant", "content": "What matters most?"},
        ],
        stage="ideation",
    )

    assert "you were clear" in response.casefold()
    assert "good starting point" not in response.casefold()
    assert "component selection" in response.casefold()


def _component(
    cid: str,
    name: str,
    category: str,
    description: str,
    *,
    library_ids=None,
    buy_links=None,
    datasheet_url=None,
    thumbnail="generic",
):
    return ComponentDefinition(
        id=cid,
        name=name,
        category=category,
        description=description,
        visual_type="module",
        thumbnail=thumbnail,
        width=120,
        height=80,
        library_ids=library_ids or [],
        buy_links=buy_links or [],
        datasheet_url=datasheet_url,
        pins=[Pin(name="VCC", label="VCC", side="left", x=0, y=0, role="vcc")],
    )


def test_recommend_components_includes_links_libraries_and_difference():
    catalogue = {
        "ssd1306": _component(
            "ssd1306",
            "SSD1306 OLED",
            "Display",
            "Small I2C OLED display",
            library_ids=["u8g2"],
            buy_links=[{"vendor": "Mouser", "url": "https://example.com/buy"}],
            datasheet_url="https://example.com/ds.pdf",
            thumbnail="https://example.com/ssd1306.jpg",
        ),
        "relay": _component("relay", "Relay", "Actuator", "Switch a load"),
    }

    result = recommend_components(catalogue=catalogue, goal="oled display over i2c")

    assert result[0]["id"] == "ssd1306"
    assert result[0]["library_ids"] == ["u8g2"]
    assert result[0]["buy_links"][0]["url"] == "https://example.com/buy"
    assert result[0]["thumbnail"] == "https://example.com/ssd1306.jpg"
    assert "Display/output" in result[0]["difference"]


def test_recommendations_prioritize_discovered_or_ai_named_components():
    catalogue = {
        "relay": _component("relay", "Relay", "Actuator", "Switch a load"),
        "max30102": _component("max30102", "MAX30102", "Sensor", "Heart-rate and SpO2 sensor"),
    }

    result = recommend_components(
        catalogue=catalogue,
        goal="Build a wearable",
        preferred_ids=["max30102"],
    )

    assert result[0]["id"] == "max30102"


def test_recommendations_do_not_pad_with_unrelated_catalogue_items():
    catalogue = {
        "energy-meter": _component("energy-meter", "Energy Meter", "Sensor", "Measures mains energy usage"),
        "relay": _component("relay", "Relay", "Actuator", "Switch a load"),
        "oled": _component("oled", "OLED Display", "Display", "Shows readings"),
    }

    result = recommend_components(
        catalogue=catalogue,
        goal="I need a mains electricity energy meter.",
    )

    assert [item["id"] for item in result] == ["energy-meter"]


def test_research_goal_includes_assistant_part_suggestions():
    context = new_research_context(title="Watch")
    context["messages"] = [
        {"role": "user", "content": "I want health sensing"},
        {"role": "assistant", "content": "Use a MAX30102 optical sensor."},
    ]

    goal = research_goal_text({"contexts": [context]}, "Keep it compact")

    assert "MAX30102" in goal
    assert "Keep it compact" in goal


def test_render_project_readme_contains_handoff_context():
    readme = render_project_readme(
        project_name="Weather Node",
        board={
            "id": "esp32dev",
            "label": "ESP32 Dev Module",
            "mcu": "esp32",
            "family": "ESP32",
            "frameworks": ["arduino"],
        },
        research_state={
            "summary": "Use ESP32 with OLED display.",
            "selected_components": [{"id": "ssd1306", "name": "SSD1306 OLED"}],
            "decision_notes": "Prefer I2C to save pins.",
        },
        component_context={
            "components": [],
            "libraries": [{"id": "u8g2", "name": "U8g2", "pio_name": "U8g2"}],
            "wires": [],
        },
    )

    assert "# Weather Node" in readme
    assert "ESP32 Dev Module" in readme
    assert "SSD1306 OLED" in readme
    # The handoff names files the agent can actually open, not disk-only JSON.
    assert "component_context()" in readme and "component_context.json" not in readme
    assert "U8g2: U8g2" in readme


def test_multiple_research_contexts_produce_one_deduplicated_decision():
    first = new_research_context(title="Display")
    first["selected_component_ids"] = ["ssd1306", "esp32"]
    second = new_research_context(title="Connectivity")
    second["selected_component_ids"] = ["esp32", "relay"]

    state = normalize_research_state({"contexts": [first, second]})

    assert state["active_context_id"] == first["id"]
    assert selected_component_ids(state) == ["ssd1306", "esp32", "relay"]


def test_normalization_preserves_a_real_advisory_board_suggestion():
    state = normalize_research_state({
        "target_board_id": "esp32dev",
        "board_selection": {"source": "requirements"},
    })

    assert state["target_board_id"] == "esp32dev"


def test_confirmed_esp32_controller_resolves_project_target():
    assert selected_target_board_id([
        {
            "id": "esp32-devkit-v1",
            "name": "ESP32 DevKit V1",
            "category": "Microcontroller",
            "visual_type": "board",
        },
        {"id": "ssd1306-oled", "category": "Display", "visual_type": "display"},
    ]) == "esp32dev"


def test_multiple_controller_cards_do_not_silently_choose_a_target():
    assert selected_target_board_id([
        {"id": "esp32-devkit-v1", "category": "Microcontroller", "visual_type": "board"},
        {"id": "stm32-blue-pill", "category": "Microcontroller", "visual_type": "board"},
    ]) is None
