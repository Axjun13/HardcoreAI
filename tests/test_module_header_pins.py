"""Relay and soil-sensor modules must reach the pin map even without a pinout."""
from services.integration_verification import module_header_pins
from services.pin_design import design_pin_assignments
from services.research import render_plan_markdown


def test_relay_and_soil_modules_get_board_pins():
    relay = module_header_pins("2-Channel Relay Module (5V)")
    soil = module_header_pins("Capacitive Soil Moisture Sensor v1.2")
    assert [p["name"] for p in relay] == ["VCC", "GND", "IN1", "IN2"]
    assignments = design_pin_assignments(
        {"id": "esp32dev", "platformio_board": "esp32dev"},
        [
            {"name": "relay", "pins": relay, "protocols": [], "operating_voltage": "5V"},
            {"name": "soil", "pins": soil, "protocols": []},
        ],
    )
    by_pin = {(a["component"], a["component_pin"]): a for a in assignments}
    assert by_pin[("relay", "IN1")]["board_pin"].startswith("GPIO")
    assert by_pin[("relay", "VCC")]["board_pin"] == "5V"
    # Analog output lands on an ADC1 pin (ADC2 stops working with Wi-Fi on).
    assert by_pin[("soil", "AOUT")]["board_pin"] in {"GPIO34", "GPIO35", "GPIO36", "GPIO39", "GPIO32", "GPIO33"}


def test_unknown_module_gets_no_invented_pins():
    assert module_header_pins("BME280 Environmental Sensor") == []


def test_plan_goal_is_the_idea_not_the_last_chat_reply():
    state = {
        "summary": "DHT22 is discarded; BME280 covers it.",
        "idea_understanding": {"summary": "An ESP32 greenhouse monitor with automatic watering."},
        "contexts": [{"id": "c", "messages": [{"role": "user", "content": "greenhouse monitor"}]}],
    }
    plan = render_plan_markdown("Greenhouse", state)
    goal = plan.split("## Goal")[1].split("##")[0]
    assert "greenhouse monitor with automatic watering" in goal.lower()
    assert "DHT22" not in goal
