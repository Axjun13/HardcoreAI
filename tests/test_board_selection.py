from services.board_selection import infer_board_requirements, select_board_for_plan


def test_greeting_without_current_board_does_not_invent_target():
    decision = select_board_for_plan(
        plan="hi",
        components=[],
        current_board_id=None,
    )

    assert decision["selected_board_id"] is None
    assert decision["confidence"] == "insufficient"
    assert decision["source"] == "insufficient_context"


def test_greeting_does_not_turn_current_board_into_ai_suggestion():
    decision = select_board_for_plan(
        plan="hi",
        components=[],
        current_board_id="bluepill_f103c8",
    )

    assert decision["selected_board_id"] == "bluepill_f103c8"
    assert decision["source"] == "current_project"


def test_explicit_board_name_wins_across_registry():
    decision = select_board_for_plan(
        plan="Use the ESP32-S3-DevKitC-1 with Arduino and native USB.",
        components=[],
        current_board_id="bluepill_f103c8",
    )

    assert decision["selected_board_id"] == "esp32-s3-devkitc-1"
    assert decision["confidence"] == "high"
    assert decision["registry_size"] >= 10


def test_wireless_plan_moves_default_stm32_to_capable_board():
    decision = select_board_for_plan(
        plan="A Wi-Fi and Bluetooth environmental monitor using the Arduino framework.",
        components=[],
        current_board_id="bluepill_f103c8",
    )

    board = decision["selected"]["board"]
    assert "ESP32" in board["family"]
    assert board["frameworks"] == ["arduino"]
    assert {"wifi", "bluetooth"}.issubset(decision["requirements"]["connectivity"])


def test_wifi_only_plan_is_not_a_confident_board_recommendation():
    decision = select_board_for_plan(
        plan="Send measurements to a dashboard over Wi-Fi.",
        components=[],
        current_board_id=None,
    )

    # Wi-Fi narrows the field but does not distinguish between the many
    # compatible ESP and Wi-Fi-capable boards.
    assert decision["confidence"] == "low"


def test_explicit_controller_component_is_authoritative():
    decision = select_board_for_plan(
        plan="Read an OLED over I2C.",
        components=[{
            "id": "esp32-devkit-v1",
            "name": "ESP32 DevKit V1",
            "category": "Microcontroller",
            "visual_type": "board",
        }],
        current_board_id="nucleo_f446re",
    )

    assert decision["selected_board_id"] == "esp32dev"
    assert decision["confidence"] == "high"


def test_ambiguous_plan_keeps_compatible_current_board():
    decision = select_board_for_plan(
        plan="Blink a status LED.",
        components=[],
        current_board_id="nucleo_f446re",
    )

    assert decision["selected_board_id"] == "nucleo_f446re"


def test_component_pin_demand_is_extracted_for_ranking():
    requirements = infer_board_requirements("Read two sensors", [{
        "name": "module",
        "pins": [
            {"name": "VCC", "role": "power"},
            {"name": "GND", "role": "ground"},
            {"name": "SDA", "role": "i2c"},
            {"name": "SCL", "role": "i2c"},
            {"name": "IRQ", "role": "gpio"},
        ],
    }])

    assert requirements["minimum_gpio"] == 3


# ── A board the user names in their own messages is the board ──────────────

def test_user_named_discovery_board_beats_other_f4_boards():
    user = "Use an STM32F407VGT6 on an STM32F4-Discovery with an SPI accelerometer."
    decision = select_board_for_plan(
        plan=user + "\nYou could also use a Nucleo F446RE or an ESP32 DevKit.",
        components=[],
        user_text=user,
    )

    assert decision["selected_board_id"] == "disco_f407vg"
    assert decision["user_named"] == "board"


def test_board_mentioned_only_by_the_assistant_is_not_the_users_choice():
    user = "Use the STM32F407VGT6 with CAN."
    decision = select_board_for_plan(
        plan=user + "\nAn ESP32 Dev Module would be cheaper if you want Wi-Fi.",
        components=[],
        user_text=user,
    )

    assert registry_mcu(decision["selected_board_id"]) == "STM32F407VGT6"
    assert decision["user_named"] == "mcu"


def test_named_boards_resolve_to_that_exact_board():
    for text, board in [
        ("I want an Arduino Uno to read a DHT22", "uno"),
        ("use a nucleo f446re for a motor controller", "nucleo_f446re"),
        ("raspberry pi pico reading a temperature sensor", "pico"),
    ]:
        decision = select_board_for_plan(plan=text, components=[], user_text=text)
        assert decision["selected_board_id"] == board, text


def test_ordinary_words_do_not_name_a_board():
    text = "weather station with wifi and a BME280"
    decision = select_board_for_plan(plan=text, components=[], user_text=text)

    assert decision["user_named"] is None
    assert decision["source"] == "requirements"


def registry_mcu(board_id):
    from boards.registry import registry

    return registry.get(board_id).mcu


# ── Requirements filter the hand-checked board pool ─────────────────────────

def _pick(text, **kwargs):
    return select_board_for_plan(plan=text, components=[], user_text=text, **kwargs)


def test_hard_requirements_pick_a_board_that_has_them():
    cases = {
        "Doorbell camera that streams video over wifi": "esp32cam",
        "Wearable step counter with Bluetooth to a phone app, coin cell": "seeed_xiao_esp32c3",
        "Battery powered soil sensor that sends readings over Wi-Fi and deep sleeps": "esp32-c3-devkitm-1",
    }
    for text, board in cases.items():
        decision = _pick(text)
        assert decision["selected_board_id"] == board, (text, decision["selected_board_id"])
        assert decision["pool"] == "curated"


def test_every_candidate_meets_the_hard_requirements():
    from services.board_profiles import profile_misses

    decision = _pick("Ethernet data logger reading 8 analog channels")
    assert decision["candidates"]
    for item in decision["candidates"]:
        assert not profile_misses(item["board"]["id"], decision["requirements"]), item["board"]["id"]
        assert item.get("tradeoff")


def test_gpio_count_and_5v_logic_rule_out_an_uno():
    decision = _pick("Classic 5V logic project driving relays, 30 GPIO")
    assert decision["selected_board_id"] == "megaatmega2560"


def test_plain_word_board_ids_are_not_board_names():
    decision = _pick("Ethernet data logger reading 8 analog channels")
    assert decision["user_named"] is None
    assert decision["selected_board_id"] != "ethernet"


def test_model_extracted_requirements_are_merged_in():
    decision = _pick("A sensor node for the factory floor", requirements_override={"can": True, "min_adc": 4, "performance": True})
    from services.board_profiles import CURATED_BOARDS

    profile = CURATED_BOARDS[decision["selected_board_id"]]
    assert profile.get("can") and profile["adc"] >= 4
    assert decision["confidence"] == "medium"


def test_model_requirement_cleaning_rejects_bad_values():
    from services.board_profiles import _clean_model_requirements

    cleaned = _clean_model_requirements({"wifi": True, "can": "yes", "min_adc": "4", "min_gpio": -3, "logic_voltage": 12})
    assert cleaned == {"wifi": True, "min_adc": 4}


def test_5v_project_wording_counts_as_5v_logic():
    text = "5V project driving 30 GPIO pins for an LED matrix and a keypad"
    result = select_board_for_plan(plan=text, components=[], user_text=text)
    assert result["selected_board_id"] == "megaatmega2560"


def test_beginner_cheapest_prompt_picks_the_uno():
    text = "Simple LED blink for complete beginners, cheapest possible board"
    result = select_board_for_plan(plan=text, components=[], user_text=text)
    assert result["selected_board_id"] == "uno"
