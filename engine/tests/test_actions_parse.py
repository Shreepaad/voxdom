import asyncio

from voxdom.brain.schema import parse_action
from voxdom.native.session import NativeSession


def test_aliases():
    assert parse_action("reload") == {"tool": "key", "element_id": None, "text": "Meta+R"}
    assert parse_action('quit "OBS"')["tool"] == "quit_app"
    assert parse_action('quit_app "OBS"') == {"tool": "quit_app", "element_id": None, "text": "OBS"}
    assert parse_action("quit_app") == {"tool": "quit_app", "element_id": None, "text": None}


def test_click_by_text():
    a = parse_action('click "426. Convert Binary Search Tree to Sorted Doubly Linked List"')
    assert a["tool"] == "click" and a["element_id"] is None and a["text"].startswith("426.")


class FakeLink:
    def __init__(self):
        self.sent = []

    async def request(self, kind, timeout=5.0, **kw):
        self.sent.append(kw["action"])
        return {"ok": True, "detail": "ok"}


def run(action):
    link = FakeLink()
    s = NativeSession(link, pid=1)
    asyncio.run(s.execute(action))
    return link.sent[0], s


def test_native_tab_tools():
    assert run({"tool": "switch_tab", "element_id": 36, "text": None})[0]["tool"] == "click"
    assert run({"tool": "switch_tab", "element_id": None, "text": "2"})[0] == \
        {"tool": "key", "element_id": None, "text": "Meta+2"}
    assert run({"tool": "new_tab", "element_id": None, "text": None})[0]["text"] == "Meta+T"
    sent, s = run({"tool": "new_tab", "element_id": None, "text": "https://docs.new"})
    assert sent["tool"] == "navigate" and s.pid is None  # another app may now be in front
    sent, _ = run({"tool": "click", "element_id": None, "text": "426. Convert"})
    assert sent["tool"] == "click_text" and sent["count"] == 1
    sent, s = run({"tool": "quit_app", "element_id": None, "text": "OBS"})
    assert sent["tool"] == "quit_app" and s.pid is None


def test_parse_drag():
    from voxdom.brain.schema import parse_drag
    assert parse_drag(5, "to 9") == (("el", 5), ("el", 9))
    assert parse_drag(5, "to 300,400") == (("el", 5), ("pt", 300.0, 400.0))
    assert parse_drag(None, "10,20 to 30,40") == (("pt", 10.0, 20.0), ("pt", 30.0, 40.0))
    assert parse_drag(None, "somewhere") is None
    a = parse_action("drag 5 to 9")
    assert a == {"tool": "drag", "element_id": 5, "text": "to 9"}


def test_native_drag_resolves_element_centers():
    from voxdom.native.session import NativeTree
    from voxdom.browser.tree import Element
    link = FakeLink()
    s = NativeSession(link, pid=1)
    s.tree = NativeTree("Chess", "w", [], {5: Element(5, "button", "pawn", None, [], None, 5, None, [100, 200, 20, 20])})
    asyncio.run(s.execute({"tool": "drag", "element_id": 5, "text": "to 300,400"}))
    assert link.sent[0] == {"tool": "drag", "element_id": None, "text": "110,210 300,400"}


def test_colon_form_of_answers():
    assert parse_action("answer: It is 4.2 percent.") == {"tool": "answer", "element_id": None, "text": "It is 4.2 percent."}
    assert parse_action('ask_user: "Which one?"')["text"] == "Which one?"
