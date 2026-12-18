import pytest

from voxdom.browser.actions import ActionError, key_event_params, parse_combo


def test_parse():
    assert parse_combo("Meta+Alt+M") == (5, "M")
    assert parse_combo("Enter") == (0, "Enter")
    assert parse_combo("cmd+shift+z") == (12, "z")
    with pytest.raises(ActionError):
        parse_combo("Hyper+X")


def test_params():
    p = key_event_params(*parse_combo("Alt+/"))
    assert p["code"] == "Slash" and p["modifiers"] == 1 and "text" not in p
    p = key_event_params(*parse_combo("Meta+A"))
    assert p["commands"] == ["selectAll"]
    p = key_event_params(*parse_combo("Enter"))
    assert p["text"] == "\r"
    p = key_event_params(*parse_combo("Shift+a"))
    assert p["key"] == "A" and p["text"] == "A"
