"""Native macOS environment: the agent's Env implemented by asking the Swift
daemon (which owns the accessibility API) over the engine socket."""
from __future__ import annotations

import asyncio
import itertools
import re
from dataclasses import dataclass, field, replace
from typing import Any

from ..browser.session import with_site
from ..browser.tree import Element
from ..safety.guard import RISKY_WORDS


@dataclass
class NativeTree:
    app: str
    window: str
    lines: list[str]
    elements: dict[int, Element]
    url: str = ""
    title: str = ""
    timings: dict = field(default_factory=dict)   # where the daemon's read time went (ms)
    apps: list[str] = field(default_factory=list)  # running apps

    @property
    def front_app(self) -> str:
        return self.app

    @property
    def labels(self) -> list[str]:
        """The window's title, headings and named groups. The app puts text that looks like one of these in quotes."""
        out = []
        for ln in self.lines:
            t = ln.strip()
            if m := re.match(r'(?:Page: |App: .*\| Window: )"(.*?)"', t):
                out += re.split(r" [-–—|·] ", m.group(1))
            elif m := re.match(r'#+ (.+)|(?:dialog|group) "(.+?)":?$', t):
                out.append(m.group(1) or m.group(2))
        return out

    def text(self) -> str:
        return "\n".join(self.lines)

    def find(self, element_id: int) -> Element | None:
        return self.elements.get(int(element_id))


class BrowserWindow:
    """A browser in front: the page (read by the extension) followed by the browser's own window
    (every tab, address bar, menus, pop-ups, read through Accessibility), numbered as one screen.
    `tabs`: the open tabs as the extension lists them. It knows their sites, and also the tabs that are
    scrolled out of the strip or in another window: those are added at the end."""

    _ID = re.compile(r"^(\s*(?:Focused: )?\[)(\d+)(?=\])")

    def __init__(self, page, window: NativeTree, tabs: list[dict] | None = None):
        self.page, self.window = page, window
        self.url, self.title = page.url, page.title
        self.labels = page.labels + window.labels
        self.timings = {**page.timings, **window.timings}
        self.apps, self.front_app = window.apps, window.app
        self.offset = max(page.elements, default=0)
        self.elements = {**page.elements, **{k + self.offset: replace(e, id=k + self.offset)
                                             for k, e in window.elements.items()}}
        self.tabs = tabs or []
        self._this = next((i for i, t in enumerate(self.tabs, 1) if t.get("targetId") == page.target_id), 0)
        self._add_sites(could := self.could_be({"tab", "radio"}))
        self.lines = [ln for ln in page.lines if not ln.startswith("Tabs: ")] + ["Browser window:"] + [
            self._line(ln) for ln in window.lines]
        in_strip = {self._this, *itertools.chain(*could.values())}
        out = [i for i in range(1, len(self.tabs) + 1) if i not in in_strip]
        self.far = dict(enumerate(out, max(self.elements, default=0) + 1))   # their numbers on this screen -> in `tabs`
        for n, i in self.far.items():
            name = with_site(self.tabs[i - 1]["title"][:45] or "Untitled", self.tabs[i - 1])
            self.elements[n] = Element(n, "tab", name, None, [], None, n, None, None)
        if self.far:
            self.lines += ["more open tabs (not in sight):"] + [f'  [{n}] tab "{self.elements[n].name}"' for n in self.far]
        # Each tab's number on this screen, where that is certain.
        self.shown_as = {i: f"[{n}]" for n, i in [*self.far.items(), *((n, c[0]) for n, c in could.items() if len(c) == 1)]}

    def _line(self, line: str) -> str:
        """A line of the window, with the numbers and the tab names of this screen."""
        if line.lstrip().startswith("---"):   # "980 more rows in this list (scroll [20], or find)"
            return self.renumbered(line)
        m = self._ID.match(line)
        if not m:
            return line
        n = int(m.group(2))
        old, new = self.window.elements.get(n), self.elements.get(n + self.offset)
        if old is not None and old.name != new.name:
            line = line.replace(f'"{old.name}"', f'"{new.name}"', 1)
        return self._ID.sub(f"{m.group(1)}{n + self.offset}", line)

    def _add_sites(self, could: dict[int, list[int]]) -> None:
        for n, which in could.items():
            names = {with_site(self.elements[n].name, self.tabs[i - 1]) for i in which}
            if len(names) == 1:   # also when it could be one of several, all on the same site
                self.elements[n].name = names.pop()

    def could_be(self, roles: set[str]) -> dict[int, list[int]]:
        """For each part of the window with one of these roles, the tabs (as numbered in `tabs`) it can
        be: one when it's certain. The window may shorten a title or add to it ("... - Audio playing"),
        and an exact title is never given to a tab that only starts with it."""
        flat = lambda s: " ".join(s.split())
        titles = {i: flat(t["title"]) for i, t in enumerate(self.tabs, 1)}
        cut = lambda n, t: n.endswith("…") and len(n) > 40 and len(t) > len(n) and t.startswith(n[:-1])
        longer = lambda n, t: bool(t) and n.startswith(t) and re.match(r"\s+[-–—|•(]", n[len(t):]) is not None
        strip = {k + self.offset: e for k, e in sorted(self.window.elements.items()) if e.role in roles}
        found, exact = {}, set()
        for n, e in strip.items():
            name = flat(e.name)
            found[n] = [i for i, t in titles.items() if t == name or cut(name, t)]
            if found[n]:
                exact.add(n)
            elif best := max((t for t in titles.values() if longer(name, t)), key=len, default=""):
                found[n] = [i for i, t in titles.items() if t == best]
        # The tab in front is known, also among others with its title.
        front = next((n for n, e in strip.items() if self._this in found[n] and {"selected", "checked"} & set(e.states)), None)
        if front is not None:
            found = {n: [self._this] if n == front else [i for i in which if i != self._this] for n, which in found.items()}
        # Several with the same title: they are in order, if all of them are in sight.
        for which in {tuple(w) for w in found.values() if w}:
            same = [n for n in found if tuple(found[n]) == which]
            if len(same) > len(which):
                for n in set(same) - exact:
                    found[n] = []
                same = [n for n in same if n in exact]
            if len(same) >= len(which):
                found |= {n: [which[k]] if len(same) == len(which) else [] for k, n in enumerate(same)}
        # Otherwise their neighbours can tell which they are.
        sure = [(n, w[0]) for n, w in found.items() if len(w) == 1]
        if [i for _, i in sure] == sorted(i for _, i in sure):
            for n, which in found.items():
                low = max((i for m, i in sure if m < n), default=0)
                high = min((i for m, i in sure if m > n), default=len(titles) + 1)
                found[n] = [i for i in which if low < i < high] if len(which) > 1 else which
        only = [w[0] for w in found.values() if len(w) == 1]
        return {n: [] if len(w) == 1 and only.count(w[0]) > 1 else w for n, w in found.items()}

    def text(self) -> str:
        return "\n".join(self.lines)

    def find(self, element_id: int) -> Element | None:
        return self.elements.get(int(element_id))

    def window_id(self, element_id) -> int | None:
        """The daemon's own number for an element of the browser window, 0 for a tab only the extension
        can reach (see `far`); None for the page's."""
        if element_id is None:
            return None
        n = int(element_id) - self.offset
        return n if n in self.window.elements else 0 if int(element_id) in self.far else None

    def renumbered(self, detail: str) -> str:
        """The daemon's message with this screen's numbers for its own: "[2] is a button". Not in quotes:
        that is text from the screen."""
        return re.sub(r'".*?"(?=[\s;,.)]|$)|\[(\d+)\]', lambda m: f"[{int(m[1]) + self.offset}]" if m[1] else m[0], detail, flags=re.S)

    def typing_in_window(self) -> bool:
        return any("focused" in e.states for e in self.window.elements.values())


@dataclass
class NativeResult:
    ok: bool
    detail: str = ""


class DaemonLink:
    """Request/response over the daemon's connection."""

    def __init__(self, conn):
        self.conn = conn
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}

    async def request(self, kind: str, timeout: float = 5.0, **kw) -> dict:
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self.conn.send({"type": "request", "id": rid, "request": kind, **kw})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)

    def on_reply(self, msg: dict) -> None:
        fut = self._pending.get(msg.get("id"))
        if fut and not fut.done():
            fut.set_result(msg)

    def fail_all(self) -> None:
        for f in self._pending.values():
            if not f.done():
                f.set_exception(ConnectionError("daemon disconnected"))


def _element(d: dict) -> Element:
    return Element(id=int(d["id"]), role=d.get("role", ""), name=d.get("name", ""), value=d.get("value"),
                   states=d.get("states", []), context=d.get("context"), backend_id=int(d["id"]),
                   frame_id=None, bounds=d.get("bounds"), sensitive=bool(d.get("sensitive")),
                   options=d.get("options"))


class NativeSession:
    def __init__(self, link: DaemonLink, pid: int | None = None, hub=None):
        self.link = link
        self.pid = pid
        self.tree: NativeTree | None = None
        self._events: list[str] = []
        # With the browser extension installed, a browser in front is read and used through it
        # (the real page, like the debug Chrome the evals use) instead of Accessibility.
        self.hub = hub
        self.web = None          # BrowserSession while the screen being worked on is a web page
        self._web_by_browser: dict[int, object] = {}
        self._web_by_pid: dict[int, object] = {}   # which app each one is, learned while it's in front
        self.screen: BrowserWindow | None = None   # page + browser window, when both were read
        self._in_window = False                    # the last action was on the browser, not the page
        self._own_tabs: set[str] = set()           # tabs this command opened (it may reuse them)

    async def _web_in_front(self):
        if self.hub is None or not self.hub.browsers:
            return None
        b = await self.hub.in_front()
        if b is None:
            return None
        from ..browser.session import BrowserSession
        s = self._web_by_browser.get(id(b))
        if s is None:
            s = self._web_by_browser[id(b)] = BrowserSession(b)
        return s

    async def _task_web(self):
        """The browser this command is in (None: an app, or a page the extension can't use). The
        daemon says which app the command is in, so a browser you switch to yourself isn't taken
        for it, and one you switch away from is still used through the extension."""
        r = await self.link.request("task_app", pid=self.pid, timeout=2.0)
        self.pid = r.get("pid") or self.pid
        if "front" in r and r["front"] != self.pid:
            web = self._web_by_pid.get(self.pid)
            return web if web is not None and await self.hub.can_use(web.browser) else None
        web = await self._web_in_front()
        if web is not None:
            self._web_by_pid[self.pid] = web
        return web

    async def action_over(self) -> None:
        """The action's result has been read: from here on, switching apps is the user's doing."""
        await self.link.request("action_over", timeout=1.0)

    # Shortcuts the browser handles itself (tabs, windows, zoom, address bar): DevTools key events
    # only reach the page, so these are pressed for real.
    @staticmethod
    def _browser_level(action: dict) -> bool:
        tool = action.get("tool")
        if tool in ("open_app", "quit_app", "click_point", "close_tabs"):   # click_point: vision gives screen points
            return True
        combo = (action.get("keys") or action.get("text") or "") if tool == "key" else ""
        return any(m in combo for m in ("Meta+", "Ctrl+", "Control+", "Cmd+"))

    # The keyboard's special keys, as the daemon knows them (mediaKey in Input.swift): never the page's.
    MEDIA_KEYS = set("volumeup soundup volumedown sounddown mute volumemute unmute brightnessup brightnessdown play pause "
                     "playpause next nexttrack fastforward previous prev previoustrack prevtrack tracknext trackprevious "
                     "rewind".split())

    @classmethod
    def _media_key(cls, action: dict) -> bool:
        """Also Mission Control, and F3, which is its key (with Shift or Ctrl it's a shortcut like any other)."""
        if action.get("tool") != "key":
            return False
        combo = (action.get("keys") or action.get("text") or "").strip().lower()
        key = re.sub(r"[\s_-]", "", combo.split("+")[-1])
        return re.sub(r"^audio", "", re.sub(r"^media", "", key)) in cls.MEDIA_KEYS or key == "missioncontrol" or combo == "f3"

    def take_events(self) -> list[str]:
        """What the app reported since the last call (accessibility notifications)."""
        out, self._events = self._events[:12], []
        return out

    # Actions after which a different app is probably in front.
    SWITCHES_APP = {"open_app", "navigate", "new_tab", "quit_app"}

    async def snapshot(self):
        self.web = await self._task_web()
        if self.web is not None:
            self.screen, self._in_window = None, False
            try:
                page = await self.web.snapshot()
            except Exception:  # noqa: BLE001
                self.web = None  # a page the extension can't use: read it through Accessibility
            else:
                try:
                    window = await self._read(skip_url=page.url, skip_title=page.title)
                except Exception:  # noqa: BLE001
                    return page
                self.screen = BrowserWindow(page, window, getattr(self.web, "_tabs", None))
                self.web.shown_as = self.screen.shown_as
                self._in_window = self.screen.typing_in_window()
                return self.screen
        return await self._read()

    async def _read(self, **skip) -> NativeTree:
        r = await self.link.request("ax_snapshot", pid=self.pid, timeout=4.0, **skip)
        if r.get("error"):
            raise RuntimeError(r["error"])
        els = {int(k): _element(v) for k, v in r.get("elements", {}).items()}
        self.tree = NativeTree(r.get("app", ""), r.get("window", ""), r.get("lines", []), els,
                               title=r.get("window", ""))
        self.tree.apps = r.get("apps") or []
        # A page read through Accessibility. Only real sites: apps made of web pages have addresses of their own.
        if (r.get("url") or "").startswith(("http://", "https://")):
            self.tree.url = r["url"]
        self.tree.timings = {k: round(v, 1) for k, v in (r.get("timings") or {}).items()}
        if r.get("pid"):
            self.pid = r["pid"]
        return self.tree

    async def execute(self, action: dict) -> NativeResult:
        if self.web is not None:
            r = await self._execute_in_browser(action)
            if r is not None:
                return r
            if self.screen is not None:
                n = self.screen.window_id(action.get("element_id"))
                if n is not None:
                    action = dict(action, element_id=n)
                if action.get("ids"):   # a page has "tabs" of its own: those aren't the browser's
                    ids = [n for i in action["ids"] if (n := self.screen.window_id(i)) is not None]
                    if len(ids) < len(action["ids"]):
                        return NativeResult(False, "not done: some of these are parts of the page, not the browser's tabs")
                    action = dict(action, ids=ids)
                r = await self._execute_native(action)
                if action.get("tool") in ("type", "type_submit") or r.detail.startswith("nothing done:"):   # the only ones that name elements
                    r.detail = self.screen.renumbered(r.detail)
                return r
        return await self._execute_native(action)

    # Found by their text: on the page, or else in the browser's window.
    BY_TEXT = {"click", "double_click", "hover", "right_click", "find", "menu_search"}

    def _page_tabs(self, ids: list[int]) -> dict[int, int | None]:
        """The page list's number for each tab picked in the browser's window (None: can't tell)."""
        could = self.screen.could_be({self.screen.find(i).role for i in ids})
        return {i: self.screen.far.get(i) or (could[i][0] if len(could.get(i, [])) == 1 else None) for i in ids}

    async def _use_far_tab(self, action: dict) -> NativeResult:
        """A tab that isn't in sight: only the extension can go to it."""
        if action["tool"] not in ("click", "double_click", "switch_tab"):
            return NativeResult(False, "nothing done: that tab isn't in front; switch_tab to it first")
        await self._begins()
        self._in_window = False
        n = action["element_id"]
        r = await self.web.execute({"tool": "switch_tab", "element_id": None, "text": str(self.screen.far[n])})
        return NativeResult(r.ok, f'switched to [{n}] "{self.screen.find(n).name}"' if r.ok else r.detail)

    async def _close_with_far(self, action: dict) -> NativeResult:
        """Close tabs of which some aren't in sight. Those in the strip first: that stops at one that asks something."""
        far = [self.screen.far[i] for i in action["ids"] if i in self.screen.far]
        near = [i for i in action["ids"] if i not in self.screen.far]
        if near and not (r := await self.execute(dict(action, ids=near))).ok:
            return r
        await self.web.execute(dict(action, ids=far))
        self._in_window = bool(near)
        return NativeResult(True, f"closed {len(action['ids'])} tab(s)")

    async def _read_page_tabs(self, action: dict):
        """Tabs numbered as parts of the browser's window, read through the extension."""
        ids = [i for i in action["ids"] if self.screen.window_id(i) is not None]
        if not ids:
            return NativeResult(False, "these aren't the browser's tabs; use the numbers under \"Browser window:\"")
        tabs = self._page_tabs(ids)
        known = [n for n in tabs.values() if n]
        r = await self.web.execute(dict(action, ids=known)) if known else NativeResult(False)
        lost = [f'Tab "{self.screen.find(i).name[:60]}":\n(couldn\'t be read from here: switch_tab to it, then read)'
                for i, n in tabs.items() if not n]
        return NativeResult(r.ok, "\n\n".join([r.detail] * bool(known) + lost))

    async def _execute_in_browser(self, action: dict):
        """Run it on the page. None: it belongs to the browser itself (its tabs, menus, keys)."""
        tool, eid = action.get("tool"), action.get("element_id")
        if self._media_key(action):
            return None
        if tool == "read_tabs":
            return await (self.web.execute(action) if self.screen is None else self._read_page_tabs(action))
        if tool == "open_tabs" and self.screen is not None and \
                any(self.screen.window_id(i) is not None for i in action.get("ids") or []):
            if all(self.screen.window_id(i) is not None and self.screen.find(i).role in ("tab", "radio") for i in action["ids"]):
                return NativeResult(False, self.OPEN_ALREADY)
            return NativeResult(False, "only links on the page can be opened in tabs, not parts of the browser's window")
        if self.screen is not None and eid in self.screen.far:
            return await self._use_far_tab(action)
        if tool == "close_tabs" and self.screen is not None and any(i in self.screen.far for i in action["ids"]):
            return await self._close_with_far(action)
        if tool == "close_tabs" and self.screen is None:   # numbered by the page's "Tabs:" line
            return await self.web.execute(action)
        self._in_window = (self._browser_level(action)
                           or (self.screen is not None and self.screen.window_id(eid) is not None)
                           or (eid is None and self._in_window and tool in ("key", "type", "type_submit")))
        if self._in_window:
            return None
        await self._begins()
        page = getattr(self.web, "page", None)
        if tool == "navigate" and page is not None and page.url != "about:blank" and page.target_id not in self._own_tabs:
            # A new tab, as in apps without the extension: the open one may hold something half-written.
            action = dict(action, new_tab=True)
        r = await self.web.execute(action)
        if action.get("new_tab"):
            self._own_tabs.add(self.web.page.target_id)
        if not getattr(r, "ok", True) and self.screen is not None and eid is None and tool in self.BY_TEXT:
            there = await self._execute_native(action)
            if there.ok:
                self._in_window = True
                return there
        return r

    async def _begins(self) -> None:
        """Tells the daemon an action starts, so an app it opens is noticed."""
        try:
            await self.link.request("action_begins", timeout=1.0)
        except (asyncio.TimeoutError, ConnectionError):
            pass

    async def items(self, whole: bool = False) -> list[dict] | None:
        """The page's list. None in an app, or a browser without the extension: read its window's rows."""
        return await self.web.items(whole) if self.web is not None else None

    @property
    def items_more(self) -> bool:
        return getattr(self.web, "items_more", False)

    async def click_in(self, item: str, button: str, allow=None):
        await self._begins()
        self._in_window = False
        return await self.web.click_in(item, button, allow)

    OPEN_ALREADY = "not done: these are tabs that are open already; click or switch_tab one of them"

    async def _why_not_links(self, ids: list[int]) -> str:
        """Why open_tabs can't open these, in a window that is read through Accessibility."""
        els = [e for i in ids if self.tree is not None and (e := self.tree.find(i))]
        titles: list[str] = []   # a browser's own list of its tabs has rows, which begin with the title
        for b in getattr(self.hub, "browsers", []):
            try:
                titles += [" ".join(t["title"].split())[:40] for t in await b.page_targets()]
            except Exception:  # noqa: BLE001
                pass
        if els and all(e.role in ("tab", "radio") or any(t and " ".join(e.name.split()).startswith(t) for t in titles) for e in els):
            return self.OPEN_ALREADY
        return "needs a web page that Voxdom's browser extension can read, and this isn't one: click them one at a time"

    async def _execute_native(self, action: dict) -> NativeResult:
        tool, text, eid = action.get("tool"), (action.get("text") or "").strip(), action.get("element_id")
        if tool == "read_tabs":
            return await self._read_tabs(action["ids"])
        if tool == "open_tabs":
            return NativeResult(False, await self._why_not_links(action.get("ids") or []))
        if tool == "switch_tab":
            # In a native browser the tabs are on screen as buttons/radios: click it, or Cmd+N.
            if eid is not None:
                action = {"tool": "click", "element_id": eid, "text": None}
            elif text.isdigit() and 1 <= int(text) <= 9:
                action = {"tool": "key", "element_id": None, "text": f"Meta+{text}"}
            elif text:
                action = {"tool": "click", "element_id": None, "text": text}
            else:
                return NativeResult(False, "switch_tab needs the tab's ID from the screen")
        elif tool == "new_tab":
            if text:
                action = {"tool": "navigate", "element_id": None, "text": text}  # opens in a new tab
            else:
                action = {"tool": "key", "element_id": None, "text": "Meta+T"}
        elif tool == "drag":
            from ..brain.schema import parse_drag
            ends = parse_drag(eid, text)
            pts = [self._point(e) for e in ends] if ends else None
            if not pts or None in pts:
                return NativeResult(False, "drag needs: drag ID to ID, drag ID to X,Y or drag X,Y to X,Y")
            (x1, y1), (x2, y2) = pts
            action = {"tool": "drag", "element_id": None, "text": f"{x1:.0f},{y1:.0f} {x2:.0f},{y2:.0f}"}
        elif tool in ("click", "double_click") and eid is None and text:
            action = dict(action, tool="click_text", count=2 if tool == "double_click" else 1)
        elif tool == "menu_search":
            action = dict(action, risky=RISKY_WORDS)   # "Move to" finds "Move to Trash": it says so instead of choosing it
        elif tool in ("hover", "right_click") and eid is None and text:
            action = dict(action, tool=tool + "_text")
        r = await self.link.request("ax_action", action=action, pid=self.pid,
                                    timeout=(15.0 if action.get("tool") == "find" else 8.0) + 3 * len(action.get("ids") or []))
        ok = bool(r.get("ok"))
        if ok and action.get("tool") in self.SWITCHES_APP:
            # next snapshot: the app it opened, or whatever app is now in front
            # (one that is slow to start isn't in front yet, so its own id counts first)
            self.pid = (r.get("launched") or r.get("front") or None) if action.get("tool") == "open_app" else None
        return NativeResult(ok, r.get("detail", r.get("error", "")))

    async def _read_tabs(self, ids: list[int]) -> NativeResult:
        """Without the extension a tab can only be read by going to it. Ends on the tab it started from."""
        tabs = [self.tree.find(i) for i in ids]
        if not tabs or None in tabs:
            return NativeResult(False, "read_tabs needs the numbers of tabs on this screen")
        # The one in front, of the same row of tabs (a page can have tabs and radio buttons too).
        start = next((e.id for e in self.tree.elements.values() if (e.role, e.context) == (tabs[0].role, tabs[0].context)
                      and {"selected", "checked"} & set(e.states)), None)
        names, out, read = {e.id: e.name for e in tabs}, [], False
        for i in ids:
            r = await self._execute_native({"tool": "click", "element_id": i, "text": None})
            if r.ok:
                await self.settle("full")
                r = await self._execute_native({"tool": "read", "element_id": None, "text": ""})
                read = read or r.ok
            out.append(f'Tab "{names[i][:60]}":\n{r.detail[:12000 // len(ids)]}')
        if start is not None:
            await self._execute_native({"tool": "click", "element_id": start, "text": None})
        return NativeResult(read, "\n\n".join(out))

    def _point(self, end: tuple) -> tuple[float, float] | None:
        if end[0] == "pt":
            return end[1], end[2]
        el = self.tree.find(end[1]) if self.tree else None
        if el is None or not el.bounds:
            return None
        x, y, w, h = el.bounds
        return x + w / 2, y + h / 2

    SETTLE = {"none": (40, 250), "light": (100, 700), "full": (200, 1500)}

    async def settle(self, kind: str = "full") -> None:
        if self.web is not None and not self._in_window:
            return await self.web.settle(kind)
        quiet, cap = self.SETTLE.get(kind, self.SETTLE["full"])
        try:
            r = await self.link.request("ax_settle", quiet_ms=quiet, timeout_ms=cap, pid=self.pid,
                                        timeout=cap / 1000 + 1.5)
            self._events += [e for e in r.get("events") or [] if e not in self._events]
        except (asyncio.TimeoutError, ConnectionError):
            await asyncio.sleep(0.3)
        if self.web is not None:   # a tab switched or closed: the page in front may be another one now
            try:
                await self.web.refresh_page()
                await self.web.settle(kind)
            except Exception:  # noqa: BLE001
                pass

    async def loading(self) -> bool:
        """Whether a web page shows that more is coming. An app's window is judged by its text alone."""
        return self.web is not None and not self._in_window and await self.web.loading()
    async def has_address(self, url: str) -> bool:
        return self.web is not None and await self.web.has_address(url)
    async def hrefs(self, ids: list[int]) -> list[str]:
        """Where links of the page go, as far as the browser says."""
        if self.web is None:
            return []
        return await self.web.hrefs([i for i in ids if self.screen is None or self.screen.window_id(i) is None])

    async def label_at(self, point: str) -> str | None:
        """The name of the smallest thing at this place on the screen. A page read through the extension is asked
        itself (None: it can't tell); elsewhere it's of those that were read."""
        web = getattr(self, "web", None)
        if web is not None and (on_page := await web.label_at_screen(point)) is not False:
            return on_page
        return self._read_at(point)

    async def drop_label_at(self, point: str, source: int | None) -> str | None:
        """label_at for a point of a drag, which is the page's own unless it starts in the browser's window."""
        web = getattr(self, "web", None)
        if web is not None and not (self.screen is not None and self.screen.window_id(source) is not None):
            return await web.label_at(point)
        return self._read_at(point)

    def _read_at(self, point: str) -> str:
        web = getattr(self, "web", None)
        x, y = (float(v) for v in point.replace(" ", "").split(",")[:2])
        here = [e for e in (self.tree.elements.values() if self.tree else ()) if e.bounds and e.name
                and (web is None or self.screen is not None and self.screen.window_id(e.id) is not None)
                and e.bounds[0] <= x <= e.bounds[0] + e.bounds[2] and e.bounds[1] <= y <= e.bounds[1] + e.bounds[3]]
        return min(here, key=lambda e: e.bounds[2] * e.bounds[3]).name if here else ""

    async def screen_rect(self, el: Element) -> list[float] | None:
        if self.web is not None and not (self.screen and self.screen.window_id(el.id) is not None):
            return await self.web.screen_rect(el)
        return el.bounds

    async def read_selection(self) -> str:
        if self.web is None and self.hub is not None:
            self.web = await self._task_web()
        if self.web is not None:
            return await self.web.read_selection()
        r = await self.link.request("ax_selection", pid=self.pid)
        return r.get("text") or ""

    async def replace_selection(self, text: str) -> NativeResult:
        if self.web is not None:
            return await self.web.replace_selection(text)
        r = await self.link.request("ax_replace_selection", text=text, pid=self.pid)
        return NativeResult(bool(r.get("ok")), r.get("detail", ""))

    async def shortcuts(self) -> list[str]:
        """Every menu command with its keys ("Send Meta+Shift+D"), also those the screen leaves out."""
        return (await self.link.request("ax_shortcuts", pid=self.pid, timeout=2.0)).get("shortcuts") or []

    async def capture(self, max_width: int = 1280) -> dict[str, Any]:
        return await self.link.request("capture_window", max_width=max_width, pid=self.pid, timeout=6.0)

    async def activate(self, name: str) -> bool:
        r = await self.link.request("activate_app", name=name, timeout=5.0)
        return bool(r.get("ok"))
