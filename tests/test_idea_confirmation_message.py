"""When the model is unavailable, the chat says so instead of passing off the user's words as a plan."""
from services.research import idea_confirmation_message


def test_model_summary_is_restated():
    text = idea_confirmation_message({"degraded": False, "summary": "A 3-phase energy meter."}, "USER: meter")
    assert "**Here's what I'll research:**\nA 3-phase energy meter." in text


def test_fallback_is_honest_and_lists_messages_separately():
    conversation = "USER: hi i have to make an energy meter\nASSISTANT: Which mains voltage?\nUSER: 230 V\nUSER: 230 v"
    text = idea_confirmation_message({"degraded": True, "summary": "hi i have to make an energy meter 230 V"}, conversation)
    assert "unavailable" in text
    assert "Here's what I'll research" not in text
    assert "- hi i have to make an energy meter\n- 230 V" in text
    assert text.count("230") == 1  # repeated messages appear once
    assert "Which mains voltage" not in text  # only the user's own words
