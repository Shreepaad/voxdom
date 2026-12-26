"""What other programs and accounts on this Mac can see and do."""
import asyncio
import json
import stat
from types import SimpleNamespace

import pytest

from voxdom.brain.agent import _without_screen_text
from voxdom.browser import cdp, session
from voxdom.ipc import server
from voxdom.native.session import NativeSession
from test_guard import el, snap


class Client:
    def __init__(self):
        self.got = []

    async def send(self, event):
        self.got.append(event["type"])


def test_only_the_app_may_speak_for_the_user():
    async def go():
        eng, asker, other = server.Engine("x"), Client(), Client()
        eng._asker, eng.agent = asker, SimpleNamespace(inspect=False)
        said = []
        eng._resolve_confirm = said.append
        await eng._on_message(other, "cli", {"type": "confirm", "ok": True})
        await eng._on_message(other, "cli", {"type": "inspector", "on": True})
        assert said == [] and not eng.agent.inspect
        await eng._on_message(asker, "cli", {"type": "confirm", "ok": True})
        await eng._on_message(other, "daemon", {"type": "confirm", "ok": False})
        assert said == [True, False]
    asyncio.run(go())


def test_the_inspector_is_only_sent_to_the_app():
    async def go():
        eng, app, cli = server.Engine("x"), Client(), Client()
        eng.daemon, eng.clients = app, {cli}
        await eng.broadcast({"type": "inspect_step"})
        await eng.broadcast({"type": "state"})
        assert app.got == ["inspect_step", "state"] and cli.got == ["state"]
    asyncio.run(go())


def test_a_code_from_the_screen_is_not_logged():
    log = lambda tool, text, request="log me in": json.dumps(_without_screen_text(
        {"request": request, "steps": [], "action": {"tool": tool, "element_id": 3, "text": text}}))
    assert "482913" not in log("type", "482913")
    assert "482913" in log("type", "482913", "type 482913") and "412,230" in log("click_point", "412,230")


def test_the_last_screen_is_only_readable_by_the_user(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "STATE_DIR", tmp_path)
    (tmp_path / "last_tree.json").write_text("{}")   # from an older version, readable by all
    s = session.BrowserSession.__new__(session.BrowserSession)
    s.tree = type("T", (), {"to_json": lambda self: {}})()
    s.save_state()
    assert stat.S_IMODE((tmp_path / "last_tree.json").stat().st_mode) == 0o600


def test_a_debug_port_must_lead_to_this_mac(monkeypatch):
    monkeypatch.setattr(cdp.urllib.request, "urlopen", lambda *a, **k: None)
    monkeypatch.setattr(cdp.json, "load", lambda f: {"webSocketDebuggerUrl": "ws://example.com/devtools"})
    with pytest.raises(cdp.CDPError):
        asyncio.run(cdp.CDP.connect(9333))


def test_what_is_at_a_place_on_the_screen():
    s = NativeSession.__new__(NativeSession)
    s.tree = snap(el(1, "group", "Photo"), el(2, "button", "Delete"))
    s.tree.elements[1].bounds, s.tree.elements[2].bounds = [0, 0, 500, 500], [100, 100, 50, 20]
    assert asyncio.run(s.label_at("110, 110")) == "Delete" and asyncio.run(s.label_at("300,300")) == "Photo"
    assert asyncio.run(s.label_at("900,900")) == ""
