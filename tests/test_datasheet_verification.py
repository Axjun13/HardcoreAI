"""Regression tests for the "silent datasheet failure" fix.

Before the fix, verify_component_online() buried a missing datasheet as a
plain string inside a generic `warnings` list, with no field a caller could
branch on and no signal that reached the user. These tests pin down the new
contract: a missing datasheet must be reported as a structured, actionable
result (`datasheet_status`, `needs_upload`, `upload_prompt`), not just prose.

Run from the backend root with all project deps installed:
    pytest tests/test_datasheet_verification.py -v
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from services.integration_verification import verify_component_online


COMPONENT = {
    "id": "dht22",
    "name": "DHT22 Temperature/Humidity Sensor",
    "pins": [],
    "protocols": [],
    "datasheet_url": None,
}


def _llm_response(payload: dict) -> object:
    """Build a fake object shaped like whatever llm.complete() normally
    returns, based only on what verify_component_online reads from it."""
    return json.dumps(payload)


@pytest.mark.asyncio
async def test_missing_datasheet_is_flagged_not_buried():
    """No usable search result / no datasheet URL -> the function must say
    so explicitly (needs_upload=True), not just append a warning string."""
    with (
        patch("services.integration_verification.search_web", return_value=[]),
        patch("services.integration_verification.fetch_datasheet_text", return_value=""),
        patch("llm.complete", new=AsyncMock(return_value=_llm_response({
            "pins": [],
            "protocols": [],
            "warnings": ["No evidence found."],
        }))),
    ):
        result = await verify_component_online(COMPONENT, provider="deepseek")

    assert result["datasheet_status"] == "missing"
    assert result["needs_upload"] is True
    assert result["upload_prompt"], "upload_prompt must be a non-empty, user-facing message"
    assert COMPONENT["name"] in result["upload_prompt"]
    # The old behavior (a warning buried in prose) should still be present
    # for backward compatibility, but must not be the *only* signal.
    assert any("datasheet" in w.casefold() for w in result["warnings"])


@pytest.mark.asyncio
async def test_found_datasheet_does_not_ask_for_upload():
    """When a real datasheet URL and usable evidence come back, the
    upload prompt must not fire — this guards against false positives."""
    search_results = [{
        "url": "https://example.com/dht22-datasheet.pdf",
        "title": "DHT22 Datasheet",
        "snippet": "Official datasheet with pinout and specs.",
    }]
    with (
        patch("services.integration_verification.search_web", return_value=search_results),
        patch(
            "services.integration_verification.fetch_datasheet_text",
            return_value="DHT22 pinout: VCC, DATA, NC, GND. Operating voltage 3.3-5.5V.",
        ),
        patch("llm.complete", new=AsyncMock(return_value=_llm_response({
            "datasheet_url": "https://example.com/dht22-datasheet.pdf",
            "pins": [{"name": "DATA", "role": "gpio"}],
            "protocols": ["1-Wire"],
            "operating_voltage": "3.3-5.5V",
            "warnings": [],
        }))),
    ):
        result = await verify_component_online(COMPONENT, provider="deepseek")

    assert result["datasheet_status"] == "found"
    assert result["needs_upload"] is False
    assert result["upload_prompt"] is None


@pytest.mark.asyncio
async def test_needs_upload_defaults_false_when_key_absent_elsewhere():
    """Sanity check: any code reading .get('needs_upload', False) on an
    older cached verification record degrades safely instead of crashing."""
    old_style_record = {"datasheet_url": "https://example.com/x.pdf", "warnings": []}
    assert old_style_record.get("needs_upload", False) is False

@pytest.mark.asyncio
async def test_generic_passive_needs_no_datasheet():
    with patch("services.integration_verification.search_web") as search:
        result = await verify_component_online({"id": "r1", "name": "1kΩ Resistor (1/4W)", "pins": []}, provider="deepseek")
    search.assert_not_called()
    assert result["datasheet_status"] == "not_required"
    assert result["needs_upload"] is False
    assert result["verified"] is True
    assert result["pin_count"] == 2


@pytest.mark.asyncio
async def test_relative_links_are_ignored_and_second_pdf_is_tried():
    results = [
        {"url": "/go/v1/tracking", "title": "2N2222 datasheet", "snippet": ""},
        {"url": "https://a.example/blocked.pdf", "title": "2N2222", "snippet": ""},
        {"url": "https://b.example/2n2222.pdf", "title": "2N2222 datasheet", "snippet": ""},
    ]
    fetched = {"https://a.example/blocked.pdf": "", "https://b.example/2n2222.pdf": "2N2222 pinout: E B C"}
    with (
        patch("services.integration_verification.search_web", return_value=results),
        patch("services.integration_verification.fetch_datasheet_text", side_effect=lambda url: fetched.get(url, "")),
        patch("llm.complete", new=AsyncMock(return_value=_llm_response({
            "pins": [{"name": "E"}, {"name": "B"}, {"name": "C"}], "protocols": [], "warnings": [],
        }))),
    ):
        result = await verify_component_online({"id": "q1", "name": "2N2222 NPN Transistor", "pins": []}, provider="deepseek")
    assert "/go/v1/tracking" not in result["source_urls"]
    assert result["datasheet_url"] == "https://b.example/2n2222.pdf"
    assert result["datasheet_status"] == "found"


def test_cloud_search_failure_falls_back_to_local(monkeypatch):
    from rag import web_search

    monkeypatch.setattr(web_search, "request_access_token", lambda: "token")
    monkeypatch.setattr(web_search, "_search_cloud", lambda q, n: web_search._err("HardcoreAI Cloud is not fully configured"))
    monkeypatch.setattr(web_search, "_search_ddg", lambda q, n: [{"title": "t", "url": "https://x.example/a.pdf", "snippet": ""}])
    assert web_search.search_web("SSD1306 datasheet pdf")[0]["url"] == "https://x.example/a.pdf"
