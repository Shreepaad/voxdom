"""Finding one browser tab among many: by its site, out of sight, or by words that aren't on the page.
And scrolling a page to its end (the `live` ones: see test_items.py)."""
import asyncio
import json

import pytest

from test_extension_routing import FakeWeb, session
from test_items import SOON, click_named, feed, live, on_page
from voxdom.brain.agent import _tabs_line
from voxdom.brain.schema import parse_action
from voxdom.browser import actions as A
from voxdom.browser.session import BrowserSession, with_site
from voxdom.browser.tree import Element, TreeSnapshot
from voxdom.native.session import NativeResult, NativeTree


def site(title, url):
    return with_site(title, {"url": url})


def test_a_tabs_site_is_shown_when_its_title_doesnt_say_it():
    assert site("Open roles", "https://careers.example.com/jobs?id=1") == "Open roles (careers.example.com)"
    assert site("Open roles", "https://www.example.co.uk/") == "Open roles (example.co.uk)"
    assert site("", "https://example.com/") == "(example.com)"
    for title, url in (("Example - Open roles", "https://careers.example.com/"), ("Acme Corp: jobs", "https://acmecorp.com/"),
                       ("EXAMPLE", "https://example.co.uk/"), ("New Tab", "chrome://newtab/"), ("", "about:blank"),
                       ("Router", "http://192.168.1.1/"), ("Router", "http://[::1]:80/"), ("Old", "")):
        assert site(title, url) == title
    assert site("Inbox", "https://x.com/") == "Inbox (x.com)"           # a letter of a word doesn't say it
    assert site("Pineapple cake", "https://apple.com/") == "Pineapple cake (apple.com)"


class Tabs:
    """A browser with these tabs, (title, url); the first one is in front."""
    def __init__(self, tabs):
        self.targets = [{"targetId": f"t{i}", "title": t, "url": u, "type": "page"} for i, (t, u) in enumerate(tabs, 1)]
        self.went, self.closed, self.cdp = [], [], self

    async def page_targets(self): return list(self.targets)
    async def active_page(self): return Page(self.targets[0])
    async def attach(self, t): return Page(t)
    async def activate(self, page): self.went.append(page.target_id)

    async def send(self, method, params=None):
        assert method == "Target.closeTarget"
        self.closed.append(params["targetId"])


class Page:
    """Nothing that is looked for is on it."""
    def __init__(self, t): self.target_id, self.url, self.title = t["targetId"], t["url"], t["title"]
    async def send(self, method, params=None): return {}
    async def evaluate(self, js, await_promise=False): return None


JOBS = [("Inbox", "https://mail.example.org/"), ("Open roles", "https://careers.globex.com/"), ("Weather", "https://weather.example/"),
        ("A very long title for a page about gardening, Globex", "https://www.globex.com/")]


def on_screen(monkeypatch, tabs, strip, page_els=(), states=None):
    """The user's browser: its open tabs, and which are in sight in its window."""
    from voxdom.browser import session as bs

    async def snapshot(page, hung=None):
        els = {i: Element(i, r, n, None, [], None, i, None, None) for i, (r, n) in enumerate(page_els, 1)}
        return TreeSnapshot(page.url, page.title, page.target_id, [f'Page: "{page.title}"'], els)
    monkeypatch.setattr(bs, "snapshot", snapshot)
    web = BrowserSession(Tabs(tabs))
    s = session(web)

    async def request(kind, timeout=5.0, **kw):
        s.link.sent.append((kind, kw.get("action")))
        if kind == "ax_snapshot":
            st = states or {1: ["selected"]}
            els = {str(i): {"id": i, "role": "tab", "name": n, "states": st.get(i, [])} for i, n in enumerate(strip, 1)}
            return {"app": "Brave", "lines": ["App: Brave"] + [f'  [{i}] tab "{n}"' + (" (selected)" if st.get(i) else "")
                                                               for i, n in enumerate(strip, 1)], "elements": els}
        return {"ok": kind != "ax_action" or kw["action"]["tool"] in ("click", "close_tabs"), "detail": "native"}
    s.link.request = request
    return s, web, asyncio.run(s.snapshot())


def do(s, tool, eid=None, **more):
    return asyncio.run(s.execute({"tool": tool, "element_id": eid, "text": None, **more}))


def pressed(s):
    return [a for k, a in s.link.sent if k == "ax_action"]


def test_the_tabs_line_gives_the_site_and_can_still_be_read(monkeypatch):
    s, web, _ = on_screen(monkeypatch, JOBS, [])
    tree = asyncio.run(web.snapshot())
    assert next(ln for ln in tree.lines if ln.startswith("Tabs: ")) == "Tabs: 1. Inbox (mail.example.org) (this tab) · 2. Open roles (careers.globex.com) · 3. Weather" \
        " · 4. A very long title for a page about gardening, (globex.com)"     # its name was in the part cut off
    assert _tabs_line(tree)[1] == "Inbox (mail.example.org)" and _tabs_line(tree)[2] == "Open roles (careers.globex.com)"


def test_the_windows_tabs_give_their_site(monkeypatch):
    s, web, tree = on_screen(monkeypatch, JOBS, [t for t, _ in JOBS], page_els=[("link", "Open roles")])
    assert tree.find(3).name == "Open roles (careers.globex.com)" and '  [3] tab "Open roles (careers.globex.com)"' in tree.lines
    assert '  [2] tab "Inbox (mail.example.org)" (selected)' in tree.lines
    assert tree.find(1).name == "Open roles" and tree.find(5).name == JOBS[3][0]
    assert s._page_tabs([2, 3, 4, 5]) == {2: 1, 3: 2, 4: 3, 5: 4} and tree.far == {}


def test_tabs_out_of_sight_are_listed_and_used_through_the_extension(monkeypatch):
    s, web, tree = on_screen(monkeypatch, JOBS, ["Inbox", "Weather"], page_els=[("button", "Reply")])
    assert tree.lines[-3:] == ["more open tabs (not in sight):", '  [4] tab "Open roles (careers.globex.com)"',
                               '  [5] tab "A very long title for a page about gardening, (globex.com)"']
    assert tree.find(4).role == "tab" and tree.window_id(4) is not None and tree.window_id(1) is None and tree.window_id(6) is None
    for tool in ("switch_tab", "click"):
        r = do(s, tool, 4)
        assert r.ok and r.detail == 'switched to [4] "Open roles (careers.globex.com)"' and web.browser.went.pop() == "t2" and not pressed(s)
    assert not do(s, "right_click", 5).ok and not web.browser.went
    read = []

    async def read_tabs(tabs): read.extend(t["targetId"] for t in tabs); return "text"
    web.read_tabs = read_tabs
    assert do(s, "read_tabs", ids=[5, 3]).ok and read == ["t4", "t3"]


def test_closing_tabs_in_and_out_of_sight(monkeypatch):
    s, web, tree = on_screen(monkeypatch, JOBS, ["Inbox", "Weather"], page_els=[("tab", "Reviews")])
    assert do(s, "close_tabs", ids=[1, 4]).ok is False and not pressed(s) and not web.browser.closed   # 1 is on the page
    assert do(s, "close_tabs", ids=[3, 4, 5]).detail == "closed 3 tab(s)"
    assert [a["ids"] for a in pressed(s)] == [[2]] and web.browser.closed == ["t2", "t4"]


def test_a_tab_that_asks_before_closing_stops_the_rest(monkeypatch):
    s, web, _ = on_screen(monkeypatch, JOBS, ["Inbox", "Weather"])
    monkeypatch.setattr(s, "_execute_native", lambda a: asyncio.sleep(0, NativeResult(False, "stopped: closed 0 of 1")))
    assert not do(s, "close_tabs", ids=[2, 3]).ok and not web.browser.closed


SAME = [("Home", "https://a.example/"), ("New Tab", "chrome://newtab/"), ("Notes", "https://b.example/"),
        ("Shop", "https://one.example.com/"), ("Shop", "https://two.example.net/")]


def test_a_tab_is_never_taken_for_another_with_its_title(monkeypatch):
    s, _, tree = on_screen(monkeypatch, SAME, ["Home", "New Tab", "Notes", "Shop"])
    assert tree.find(4).name == "Shop" and s._page_tabs([4]) == {4: None}      # which of the two: not said, nor listed again
    assert tree.far == {} and set(tree.shown_as) == {1, 2, 3}
    s, _, tree = on_screen(monkeypatch, SAME, ["Home", "New Tab", "Notes", "Shop", "Shop - Audio playing"])
    assert [tree.find(i).name for i in (4, 5)] == ["Shop (one.example.com)", "Shop - Audio playing (two.example.net)"]
    assert s._page_tabs([4, 5]) == {4: 4, 5: 5}


def test_the_tab_in_front_and_the_neighbours_tell_equal_titles_apart(monkeypatch):
    twice = [("Shop", "https://one.example.com/"), ("Home", "https://a.example/"), ("Shop", "https://two.example.net/"), ("Notes", "https://b.example/")]
    _, _, tree = on_screen(monkeypatch, twice, ["Home", "Shop", "Notes"], states={2: []})
    assert tree.find(2).name == "Shop (two.example.net)" and tree.far == {}    # (the first is the page being read)
    _, _, tree = on_screen(monkeypatch, twice[:1] + twice[2:3], ["Shop"])
    assert tree.find(1).name == "Shop (one.example.com)" and tree.find(2).name == "Shop (two.example.net)" and tree.far == {2: 2}


def test_more_tabs_in_sight_than_the_extension_knows(monkeypatch):
    s, _, tree = on_screen(monkeypatch, SAME[:3], ["Home", "New Tab", "New Tab", "Notes"])   # one opened just now
    assert s._page_tabs([1, 2, 3, 4]) == {1: 1, 2: None, 3: None, 4: 3}


def test_words_of_an_open_tab_that_arent_on_the_page(monkeypatch):
    s, web, tree = on_screen(monkeypatch, JOBS, ["Inbox", "Open roles"], page_els=[("button", "Reply")])
    r = do(s, "find", text="Globex")
    assert not r.ok and r.detail == ("'Globex' is not on this page; tab [3] \"Open roles (careers.globex.com)\" matches: switch_tab [3]"
                                     '; tab [5] "A very long title for a page about gardening, (globex.com)" matches: switch_tab [5]')
    monkeypatch.setattr(s, "_execute_native", lambda a: asyncio.sleep(0, NativeResult(False, "not there")))
    assert "switch_tab [4]" in do(s, "click", text="weather").detail and not web.browser.went      # nothing is switched
    assert do(s, "find", text="inbox").detail.endswith("page") and do(s, "find", text="ex").detail.endswith("page")
    assert parse_action("switch_tab [3]")["element_id"] == 3
    asyncio.run(web.snapshot())                                                                  # without the window: as in the Tabs line
    assert 'tab 2 "Open roles (careers.globex.com)" matches: switch_tab 2' in asyncio.run(
        web.execute({"tool": "find", "element_id": None, "text": "globex"})).detail


def test_the_daemons_numbers_become_the_screens(monkeypatch):
    s, _, _ = on_screen(monkeypatch, JOBS, ["Inbox", "Weather"], page_els=[("button", f"B{i}") for i in range(4)])
    said = 'nothing typed: [1] is a tab, not a text field; the cursor is in [2] searchfield "Find "it [2]" here" (type into [2])'

    async def native(a): return NativeResult(False, said)
    monkeypatch.setattr(s, "_execute_native", native)
    assert do(s, "type", 5, text="hi").detail == \
        'nothing typed: [5] is a tab, not a text field; the cursor is in [6] searchfield "Find "it [2]" here" (type into [6])'
    assert do(s, "select", 5).detail == said     # only typing names elements; the rest can be screen text
    s.web = s.screen = None
    assert do(s, "type", 1, text="hi").detail == said              # an app: the numbers are its own


def test_open_tabs_says_what_is_wrong(monkeypatch):
    s, web, _ = on_screen(monkeypatch, JOBS, ["Inbox", "Weather"], page_els=[("link", "More")])
    assert "open already" in do(s, "open_tabs", ids=[2, 4]).detail
    assert "only links" in do(s, "open_tabs", ids=[1, 2]).detail
    # The browser's own list of its tabs: no page to read, though the extension is connected.
    rows = ["Open roles  careers.globex.com  5 minutes ago", "Weather  weather.example", "Recently closed"]
    s = session(None)
    s.hub = type("Hub", (), {"browsers": [Tabs(JOBS)]})()
    s.tree = NativeTree("Brave", "", [], {i: Element(i, "row", n, None, [], None, i, None, None) for i, n in enumerate(rows, 1)})
    assert "open already; click or switch_tab" in do(s, "open_tabs", ids=[1, 2]).detail
    r = do(s, "open_tabs", ids=[1, 3])
    assert not r.ok and "one at a time" in r.detail and not pressed(s)
    s.hub = None
    assert "one at a time" in do(s, "open_tabs", ids=[1]).detail


# ------------------------------------------------------------- scroll top / bottom

class Scrolled:
    """A page that answers each step of a scroll with the next of `steps`."""
    session_id = "s"

    def __init__(self, *steps):
        self.steps, self.modes, self.wheel, self.cdp = list(steps), [], [], self

    def on(self, event, handler): pass
    off = on

    async def corner(self): return 0.0, 0.0

    async def send(self, method, params=None):
        if method == "Input.dispatchMouseEvent":
            self.wheel.append(params["deltaY"])
        return {"cssVisualViewport": {"clientWidth": 800, "clientHeight": 600}}

    async def evaluate(self, js):
        self.modes.append(json.loads(js.split("] = [")[1].split("]")[0].split(", ")[4]))
        return self.steps.pop(0) if self.steps else False


def test_scrolling_to_an_end_is_bounded_and_says_where_it_got():
    go = lambda p, d, el=None: asyncio.run(A.scroll(p, d, el=el)).detail
    p = Scrolled(True, False, True)
    assert go(p, "bottom") == "scrolled to the bottom" and p.modes[0] == "any" and set(p.modes[1:]) == {"again"} and not p.wheel
    assert "what has loaded so far" in go(p := Scrolled(*[True] * 50), "bottom") and len(p.modes) == 1 + A.MORE_LOADS
    assert go(Scrolled(None), "top") == "already at the top"
    assert "towards" in go(p := Scrolled(False), "top") and p.wheel[0] < 0       # a canvas: only the wheel moves it
    go(p := Scrolled(True), "bottom", Element(1, "list", "Mail", None, [], None, 1, None, [0, 0, 10, 10]))
    assert p.modes[0] == "own"
    go(p := Scrolled(True), "down")
    assert p.modes == [None]


@live
@pytest.mark.parametrize("how", ["page", "element"])
def test_a_list_that_loads_more_is_scrolled_to_its_end(how):
    async def steps(s, page):
        if how == "element":
            await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div style=height:3000px>More below</div>')")
            r = await click_named(s, page, "Archive", "scroll", text="bottom")
        else:
            await page.evaluate("s.style.height = '430px'")
            r = await s.execute({"tool": "scroll", "element_id": None, "text": "bottom"})
        at = await page.evaluate("[l.children.length, s.scrollTop + s.clientHeight >= s.scrollHeight - 1, scrollY]")
        back = await s.execute({"tool": "scroll", "element_id": None, "text": "top"}) if how == "page" else None
        return r, at, back, await page.evaluate("s.scrollTop")
    r, at, back, top = on_page("<!doctype html>" + feed(35, SOON), steps)
    assert r.detail == "scrolled to the bottom" and at == [35, True, 0]
    assert back is None or (back.ok and top == 0)


@live
def test_the_page_goes_to_its_end_when_the_area_in_the_middle_is_at_its_own():
    html = "<!doctype html><div style='height:5000px;padding-top:200px'><div id=b style='height:400px;overflow:auto'><div style='height:900px'>x</div></div></div>"

    async def steps(s, page):
        out = []
        for d in ("bottom", "bottom", "bottom", "top"):
            r = await s.execute({"tool": "scroll", "element_id": None, "text": d})
            out.append((r.detail, await page.evaluate("[b.scrollTop, scrollY + innerHeight >= document.documentElement.scrollHeight - 1]")))
        return out
    assert on_page(html, steps) == [("scrolled to the bottom", [500, False]), ("scrolled to the bottom", [500, True]),
                                    ("already at the bottom", [500, True]), ("scrolled to the top", [500, False])]


@live
def test_an_endless_list_is_left_after_a_few_loads():
    async def steps(s, page):
        r = await s.execute({"tool": "scroll", "element_id": None, "text": "bottom"})
        return r, await page.evaluate("l.children.length")
    r, n = on_page("<!doctype html>" + feed(5000, SOON).replace("height:300px", "height:430px"), steps)
    assert "what has loaded so far" in r.detail and n <= 10 * (A.MORE_LOADS + 2)
