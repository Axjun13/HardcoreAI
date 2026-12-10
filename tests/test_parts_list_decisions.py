"""The research parts list must follow what the user says in chat."""
from schemas import ComponentDefinition
from services.research import recommend_components, user_part_decisions


def _part(component_id: str, name: str, category: str = "Sensor", description: str = "") -> ComponentDefinition:
    return ComponentDefinition(
        id=component_id, name=name, category=category, description=description or name,
        visual_type="module", thumbnail="", width=100, height=60, pins=[],
    )


CATALOGUE = {
    item.id: item for item in [
        _part("ssd1306-oled", "SSD1306 OLED Display", "Display"),
        _part("ssd1306-oled-128x64-i2c", "SSD1306 OLED Display 128x64 (I2C)", "Display"),
        _part("bme280-sensor", "BME280 Environmental Sensor"),
        _part("bme280", "BME280"),
        _part("dht22-sensor", "DHT22 Temperature & Humidity Sensor"),
        _part("soil-v12", "Capacitive Soil Moisture Sensor v1.2"),
        _part("usb-adapter", "5V USB Power Adapter", "Power"),
    ]
}

GOAL = (
    "Greenhouse monitor with a BME280 and an SSD1306 OLED. "
    "Please add the capacitive soil moisture sensor (v1.2, analog output). "
    "I don't need the DHT22, the BME280 covers temperature and humidity."
)


def test_rejected_part_is_dropped_and_requested_part_is_added():
    requested, rejected = user_part_decisions(GOAL, CATALOGUE)
    assert "dht22-sensor" in rejected
    ids = [item["id"] for item in recommend_components(catalogue=CATALOGUE, goal=GOAL)]
    assert "dht22-sensor" not in ids
    assert "soil-v12" in ids


def test_duplicate_catalogue_rows_show_once():
    ids = [item["id"] for item in recommend_components(catalogue=CATALOGUE, goal=GOAL)]
    assert sum(1 for i in ids if i.startswith("ssd1306")) == 1
    assert sum(1 for i in ids if i.startswith("bme280")) == 1


def test_later_request_overrides_earlier_rejection():
    goal = "Drop the DHT22. Actually, keep the DHT22 for the second zone."
    requested, rejected = user_part_decisions(goal, CATALOGUE)
    assert "dht22-sensor" in requested and "dht22-sensor" not in rejected
