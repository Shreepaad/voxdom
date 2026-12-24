"""Native macOS environment: the agent's Env implemented by asking the Swift
daemon (which owns the accessibility API) over the engine socket."""
from __future__ import annotations

import asyncio
import itertools
import re
from dataclasses import dataclass, field, replace
from typing import Any

from ..browser.tree import Element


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

    def text(self) -> str:
        return "\n".join(self.lines)

    def find(self, element_id: int) -> Element | None:
        return self.elements.get(int(element_id))


class BrowserWindow:
    """A browser in front: the page (read by the extension) followed by the browser's own window
    (every tab, address bar, menus, pop-ups, read through Accessibility), numbered as one screen."""

    _ID = re.compile(r"^(\s*(?:Focused: )?\[)(\d+)(?=\])")

    def __init__(self, page, window: NativeTree):
        self.page, self.window = page, window
        self.url, self.title = page.url, page.title
        self.timings = {**page.timings, **window.timings}
        self.apps, self.front_app = window.apps, window.app
        self.offset = max(page.elements, default=0)
        self.elements = {**page.elements, **{k + self.offset: replace(e, id=k + self.offset)
                                             for k, e in window.elements.items()}}
        self.lines = [ln for ln in page.lines if not ln.startswith("Tabs: ")] + ["Browser window:"] + [
            self._ID.sub(lambda m: f"{m.group(1)}{int(m.group(2)) + self.offset}", ln) for ln in window.lines]

    def text(self) -> str:
        return "\n".join(self.lines)

    def find(self, element_id: int) -> Element | None:
        return self.elements.get(int(element_id))

    def window_id(self, element_id) -> int | None:
        """The daemon's own number for an element of the browser window; None for the page's."""
        n = int(element_id) - self.offset if element_id is not None else 0
        return n if n in self.window.elements else None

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
        if action.get("tool") != "key":
            return False
        key = (action.get("keys") or action.get("text") or "").split("+")[-1].strip().lower()
        return re.sub(r"^audio", "", re.sub(r"^media", "", re.sub(r"[_-]", "", key))) in cls.MEDIA_KEYS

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
                self.screen = BrowserWindow(page, window)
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
        return await self._execute_native(action)

    # Found by their text: on the page, or else in the browser's window.
    BY_TEXT = {"click", "double_click", "hover", "right_click", "find", "menu_search"}

    def _page_tabs(self, ids: list[int]) -> dict[int, int | None]:
        """The page list's number for each tab picked in the browser's window (None: can't tell).
        The window may shorten a title or add to it ("... - Audio playing"). Every tab of the window
        is matched, in order, so two with the same title stay apart and an exact title is never
        given to a tab that only starts with it."""
        flat = lambda s: " ".join(s.split())
        titles = [flat(t["title"]) for t in self.web._tabs]
        roles = {self.screen.find(i).role for i in ids}
        strip = [e for e in self.screen.elements.values() if self.screen.window_id(e.id) is not None and e.role in roles]
        found: dict[int, int | None] = {e.id: None for e in strip}
        cut = lambda n: n.endswith("…") and len(n) > 40
        exact = lambda n, t: t == n or (cut(n) and t.startswith(n[:-1]))
        longer = lambda n, t: bool(t) and re.match(r"\s+[-–—|•(]", n[len(t):]) is not None and n.startswith(t)
        for fits in (exact, longer):
            for e in strip:
                left = [i for i, t in enumerate(titles) if i + 1 not in found.values() and fits(flat(e.name), t)]
                if found[e.id] is None and left:
                    found[e.id] = 1 + max(left, key=lambda i: (len(titles[i]) if fits is longer else 0, -i))
        return {i: found.get(i) for i in ids}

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
            return NativeResult(False, "only links on the page can be opened in tabs, not parts of the browser's window")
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

    async def _execute_native(self, action: dict) -> NativeResult:
        tool, text, eid = action.get("tool"), (action.get("text") or "").strip(), action.get("element_id")
        if tool == "read_tabs":
            return await self._read_tabs(action["ids"])
        if tool == "open_tabs":
            return NativeResult(False, "needs Voxdom's browser extension; open them one at a time")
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
        elif tool in ("hover", "right_click") and eid is None and text:
            action = dict(action, tool=tool + "_text")
        r = await self.link.request("ax_action", action=action, pid=self.pid,
                                    timeout=8.0 + 3 * len(action.get("ids") or []))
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
