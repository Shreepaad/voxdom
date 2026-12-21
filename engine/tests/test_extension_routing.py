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
