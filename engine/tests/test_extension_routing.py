"""With the extension, a browser in front is used through it; everything else stays native."""
import asyncio

from voxdom.native.session import NativeSession


class FakeLink:
    def __init__(self):
        self.sent = []

    async def request(self, kind, timeout=5.0, **kw):
        self.sent.append((kind, kw.get("action")))
        if kind == "ax_snapshot":
            return {"app": "Messages", "window": "", "lines": ["App: Messages"], "elements": {}}
        return {"ok": True, "detail": "native"}


class FakeWeb:
    def __init__(self, fail=False):
        self.fail, self.done = fail, []

    async def snapshot(self):
        if self.fail:
            raise RuntimeError("can't attach to brave://settings")
        return "web tree"

    async def execute(self, a):
        self.done.append(a["tool"])
        return "web"


def session(web):
    s = NativeSession(FakeLink(), pid=1, hub=object())
    async def front():
        return web
    s._web_in_front = front
    return s


def test_page_actions_go_to_the_page_and_browser_keys_are_pressed_for_real():
    web = FakeWeb()
    s = session(web)
    async def go():
        assert await s.snapshot() == "web tree"
        assert await s.execute({"tool": "click", "element_id": 3}) == "web"
        assert await s.execute({"tool": "key", "text": "Enter"}) == "web"
        r = await s.execute({"tool": "key", "text": "Meta+T"})
        r2 = await s.execute({"tool": "open_app", "text": "Messages"})
        return r, r2
    r, r2 = asyncio.run(go())
    assert web.done == ["click", "key"] and r.detail == "native" and r2.detail == "native"


def test_pages_the_extension_cant_use_fall_back_to_accessibility():
    s = session(FakeWeb(fail=True))
    tree = asyncio.run(s.snapshot())
    assert tree.app == "Messages" and s.web is None


def test_no_browser_in_front_means_native():
    s = session(None)
    asyncio.run(s.snapshot())
    assert s.web is None and s.link.sent[-1][0] == "ax_snapshot"


class Mac(FakeLink):
    """The daemon's side: `task` is the app the command is in, `front` the one you're looking at."""
    task, front = 1, 1

    async def request(self, kind, timeout=5.0, **kw):
        self.sent.append((kind, kw.get("pid")))
        if kind == "task_app":
            return {"pid": self.task, "front": self.front}
        if kind == "ax_snapshot":
            return {"app": f"app {kw['pid']}", "window": "", "pid": kw["pid"], "lines": [f"App: {kw['pid']}"], "elements": {}}
        return {"ok": True, "detail": "native", "front": self.front}


class Brave:
    """A connected browser (app 2), and the hub it is connected to."""
    def __init__(self, mac):
        self.mac, self.browsers, self.url = mac, [self], "https://x.com/"

    async def in_front(self):
        return self if self.mac.front == 2 else None

    async def can_use(self, b):
        return b is self and self.url.startswith("https")


def on_mac(monkeypatch):
    from voxdom.browser import session as bs
    from voxdom.browser.tree import TreeSnapshot

    class Page:
        def __init__(self, browser): self.browser = browser
        async def snapshot(self): return TreeSnapshot("https://x.com/", "X", "t", ['Page: "X" | x.com/'], {})
    monkeypatch.setattr(bs, "BrowserSession", Page)
    mac = Mac()
    brave = Brave(mac)
    return mac, brave, NativeSession(mac, pid=1, hub=brave)


def test_a_browser_you_switch_to_yourself_is_not_taken_for_the_task(monkeypatch):
    mac, _, s = on_mac(monkeypatch)
    mac.front = 2                                   # the command is in Messages; you clicked into Brave
    tree = asyncio.run(s.snapshot())
    assert s.web is None and tree.app == "app 1"


def test_a_task_in_the_browser_stays_on_its_page_when_you_leave_it(monkeypatch):
    mac, brave, s = on_mac(monkeypatch)

    async def go():
        mac.task = mac.front = 2
        await s.snapshot()
        assert s.web is not None and s.pid == 2
        mac.front = 5                               # you clicked into Word
        tree = await s.snapshot()
        assert s.web is not None and "x.com" in tree.text() and mac.sent[-1] == ("ax_snapshot", 2)
        brave.url = "brave://settings"
        assert (await s.snapshot()).app == "app 2"  # not usable: the same app, through Accessibility
        brave.url, mac.task = "https://x.com/", 5   # an action of the task opened Word
        assert (await s.snapshot()).app == "app 5"
    asyncio.run(go())


def test_after_opening_an_app_the_task_is_in_that_app():
    mac = Mac()
    mac.front = 7
    s = NativeSession(mac, pid=1)
    asyncio.run(s.execute({"tool": "open_app", "text": "Messages"}))
    assert s.pid == 7


def test_opening_a_site_keeps_the_tab_you_were_on():
    from types import SimpleNamespace
    web = FakeWeb()
    web.page, opened = SimpleNamespace(url="https://mail.google.com/", target_id="yours"), []

    async def execute(a):
        opened.append(bool(a.get("new_tab")))
        if a.get("new_tab"):
            web.page = SimpleNamespace(url=a["text"], target_id="new")
        return NativeResultOK
    web.execute = execute
    s = session(web)

    async def go():
        await s.snapshot()
        await s.execute({"tool": "navigate", "text": "https://youtube.com"})
        await s.execute({"tool": "navigate", "text": "https://github.com"})
    asyncio.run(go())
    assert opened == [True, False]     # the second one reuses the tab this command opened


class NativeResultOK:
    ok, detail = True, ""


def in_window(page_titles, window_tabs, page_els=()):
    """A page with its browser's window. Returns the session, what the page was told, and each tab's number."""
    from voxdom.browser.tree import Element, TreeSnapshot
    from voxdom.native.session import BrowserWindow, NativeResult, NativeTree
    make = lambda i, role, name: Element(i, role, name, None, [], None, i, None, None)
    page = TreeSnapshot("u", "t", "x", [], {i: make(i, r, n) for i, (r, n) in enumerate(page_els, 1)})
    window = NativeTree("Brave", "", [], {i: make(i, "tab", n) for i, n in enumerate(window_tabs, 1)})
    web, told = FakeWeb(), []
    web._tabs = [{"title": t} for t in page_titles]

    async def execute(a):
        told.append(a)
        return NativeResult(True, "text")
    web.execute = execute
    s = session(web)
    s.web, s.screen = web, BrowserWindow(page, window, web._tabs)
    return s, told, [i + s.screen.offset for i in range(1, len(window_tabs) + 1)]


def read(s, told, ids):
    r = asyncio.run(s.execute({"tool": "read_tabs", "element_id": None, "ids": ids, "names": ["?"] * len(ids)}))
    return r, told[-1]["ids"] if told else None


def test_tabs_of_the_window_are_matched_to_the_right_pages():
    long = "A very long title that goes on and on until the window has to shorten it somewhere here"
    s, told, n = in_window(["GitHub", "GitHub - voxdom", "Inbox", "Inbox", "Mix", long],
                           ["GitHub - voxdom", "GitHub", "Inbox", "Inbox", "Mix - Audio playing", long[:79] + "…"])
    assert read(s, told, n)[1] == [2, 1, 3, 4, 5, 6]
    assert read(s, told, [n[3]])[1] == [4] and read(s, told, [n[1]])[1] == [1]   # not the first that looks alike


def test_a_tab_that_cant_be_matched_is_named_not_guessed():
    s, told, n = in_window(["Git", "News"], ["GitHub", "News"])
    r, ids = read(s, told, n)
    assert ids == [2] and 'Tab "GitHub":' in r.detail and "switch_tab" in r.detail
    told.clear()
    r, ids = read(s, told, n[:1])
    assert not r.ok and ids is None


def test_a_pages_own_tabs_are_not_the_browsers():
    s, told, n = in_window(["News"], ["News"], page_els=[("tab", "Reviews"), ("link", "More")])
    assert not read(s, told, [1])[0].ok
    r = asyncio.run(s.execute({"tool": "close_tabs", "element_id": None, "ids": [1, n[0]]}))
    assert not r.ok and s.link.sent == []                       # nothing closed
    asyncio.run(s.execute({"tool": "close_tabs", "element_id": None, "ids": n}))
    assert s.link.sent[-1][1]["ids"] == [1]                     # the window's own number
    assert not asyncio.run(s.execute({"tool": "open_tabs", "element_id": None, "ids": [2, n[0]]})).ok and not told
    assert asyncio.run(s.execute({"tool": "open_tabs", "element_id": None, "ids": [2]})).ok


def test_reading_tabs_without_the_extension_ends_where_it_started():
    from voxdom.browser.tree import Element
    from voxdom.native.session import NativeTree
    make = lambda i, role, name, states, ctx: Element(i, role, name, None, states, ctx, i, None, None)
    s = session(None)
    s.tree = NativeTree("Safari", "", [], {1: make(1, "radio", "Small", ["checked"], "Size"), 2: make(2, "tab", "A", [], None),
                                           3: make(3, "tab", "B", ["checked"], None)})
    r = asyncio.run(s.execute({"tool": "read_tabs", "ids": [2]}))
    clicks = [a["element_id"] for k, a in s.link.sent if k == "ax_action" and a["tool"] == "click"]
    assert r.ok and clicks == [2, 3]
    assert not asyncio.run(s.execute({"tool": "read_tabs", "ids": [9]})).ok


def test_a_list_action_goes_on_when_the_daemon_is_slow():
    web = FakeWeb()

    async def click_in(item, button, allow=None): return (item, button)
    web.click_in = click_in
    s = session(web)
    s.web = web

    async def late(kind, timeout=5.0, **kw): raise asyncio.TimeoutError
    s.link.request = late
    assert asyncio.run(s.click_in("mail", "Archive")) == ("mail", "Archive")


def test_a_pages_address_is_known_without_the_extension():
    from voxdom.safety.guard import Guard
    s, reply = session(None), {"app": "Safari", "window": "Omar", "lines": [], "elements": {"1": {"id": 1, "role": "textarea", "name": "Aa"}}}

    async def request(kind, timeout=5.0, **kw): return dict(reply)
    s.link.request = request
    sends = lambda: Guard().check({"tool": "type_submit", "element_id": 1, "text": "hi"}, asyncio.run(s._read())).needs_confirmation
    assert not sends() and s.tree.url == ""
    reply["url"] = "https://web.whatsapp.com/"
    assert sends()
    reply["url"] = "vscode-file://app/index.html"      # an app made of web pages: not a site
    assert not sends() and s.tree.url == ""


def test_an_app_that_is_slow_to_start_is_still_the_one_worked_in():
    s = session(None)

    async def request(kind, timeout=5.0, **kw): return {"ok": True, "detail": "opened Xcode", "front": 5, "launched": 8}
    s.link.request = request
    asyncio.run(s.execute({"tool": "open_app", "text": "Xcode"}))
    assert s.pid == 8


def test_the_keyboards_own_keys_go_to_the_mac_not_the_page():
    import re
    from pathlib import Path
    swift = (Path(__file__).parents[2] / "daemon/Sources/VoxdomKit/Input.swift").read_text()
    known = set(re.findall(r'"(\w+)": \d+', swift.split("static func mediaKey")[1].split("return keys")[0]))
    assert known and NativeSession.MEDIA_KEYS == known              # the daemon's own names
    web = FakeWeb()
    s = session(web)

    async def go():
        await s.snapshot()
        for k in ("VolumeUp", "Mute", "PlayPause", "NextTrack", "BrightnessDown", "MediaTrackNext", "AudioVolumeDown", "volume_up", "Space"):
            await s.execute({"tool": "key", "element_id": None, "text": k})
    asyncio.run(go())
    assert web.done == ["key"] and len([1 for k, a in s.link.sent if k == "ax_action"]) == 8


def test_mission_control_and_its_key_go_to_the_mac():
    web = FakeWeb()
    s = session(web)

    async def go():
        await s.snapshot()
        for k in ("MissionControl", "mission_control", "Mission Control", "F3", "Shift+F3", "F5", "Meta+F3"):
            await s.execute({"tool": "key", "element_id": None, "text": k})
    asyncio.run(go())
    assert [a["text"] for k, a in s.link.sent if k == "ax_action"] == ["MissionControl", "mission_control", "Mission Control", "F3", "Meta+F3"]
    assert web.done == ["key", "key"]                               # a page's own shortcuts
