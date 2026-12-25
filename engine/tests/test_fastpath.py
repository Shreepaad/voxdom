import pytest

from voxdom.brain.fastpath import match


@pytest.mark.parametrize("said,tool,text", [
    ("Scroll down.", "scroll", "down"),
    ("Can you scroll up a bit?", "scroll", "up"),
    ("scroll", "scroll", "down"),
    ("Scroll to the top.", "scroll", "top"),
    ("Scroll all the way to the bottom of the page", "scroll", "bottom"),
    ("Go back.", "back", None),
    ("Undo that.", "key", "Meta+Z"),
    ("Open a new tab.", "new_tab", None),
    ("Okay, open Safari.", "open_app", "Safari"),
    ("Open System Settings", "open_app", "System Settings"),
    ("Launch the Notes app please", "open_app", "Notes"),
    ("Go to YouTube.com.", "navigate", "https://youtube.com"),
    ("Press escape.", "key", "Escape"),
    ("Zoom in", "key", "Meta+="),
    ("Can you quit OBS?", "quit_app", "Obs"),
    ("Close Spotify.", "quit_app", "Spotify"),
    ("Close this tab.", "key", "Meta+W"),
    ("Next tab", "key", "Ctrl+Tab"),
    ("go to the previous tab", "key", "Ctrl+Shift+Tab"),
    ("Reopen the last closed tab", "key", "Meta+Shift+T"),
    ("Refresh the page.", "key", "Meta+R"),
    ("Minimize this window", "key", "Meta+M"),
])
def test_instant(said, tool, text):
    a = match(said)
    assert a is not None and a["tool"] == tool and a["text"] == text


@pytest.mark.parametrize("said", [
    "Open the issues tab", "Open the email from Alex", "open a YouTube video with captions",
    "Scroll down to the comments", "reply to Priya", "open the first link", "go back to the inbox",
    "open new folder", "Open this", "click send", "", "open settings for notifications",
    "quit it", "close the tab with the video", "close the email",
])
def test_needs_agent(said):
    assert match(said) is None
