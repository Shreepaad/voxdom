"""Native macOS environment: the agent's Env implemented by asking the Swift
daemon (which owns the accessibility API) over the engine socket."""
from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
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

    def text(self) -> str:
        return "\n".join(self.lines)

    def find(self, element_id: int) -> Element | None:
        return self.elements.get(int(element_id))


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
    def __init__(self, link: DaemonLink, pid: int | None = None):
        self.link = link
        self.pid = pid
        self.tree: NativeTree | None = None
        self._events: list[str] = []

    def take_events(self) -> list[str]:
        """What the app reported since the last call (accessibility notifications)."""
        out, self._events = self._events[:12], []
        return out

    # Actions after which a different app is probably in front.
    SWITCHES_APP = {"open_app", "navigate", "new_tab", "quit_app"}

    async def snapshot(self) -> NativeTree:
        r = await self.link.request("ax_snapshot", pid=self.pid, front=self.pid is None, timeout=4.0)
        if r.get("error"):
            raise RuntimeError(r["error"])
        els = {int(k): _element(v) for k, v in r.get("elements", {}).items()}
        self.tree = NativeTree(r.get("app", ""), r.get("window", ""), r.get("lines", []), els,
                               title=r.get("window", ""))
        self.tree.timings = {k: round(v, 1) for k, v in (r.get("timings") or {}).items()}
        if r.get("pid"):
            self.pid = r["pid"]
        return self.tree

    async def execute(self, action: dict) -> NativeResult:
        tool, text, eid = action.get("tool"), (action.get("text") or "").strip(), action.get("element_id")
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
        r = await self.link.request("ax_action", action=action, pid=self.pid, timeout=8.0)
        ok = bool(r.get("ok"))
        if ok and action.get("tool") in self.SWITCHES_APP:
            self.pid = None  # next snapshot: whatever app is now in front
        return NativeResult(ok, r.get("detail", r.get("error", "")))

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
        quiet, cap = self.SETTLE.get(kind, self.SETTLE["full"])
        try:
            r = await self.link.request("ax_settle", quiet_ms=quiet, timeout_ms=cap, pid=self.pid,
                                        timeout=cap / 1000 + 1.5)
            self._events += [e for e in r.get("events") or [] if e not in self._events]
        except (asyncio.TimeoutError, ConnectionError):
            await asyncio.sleep(0.3)

    async def screen_rect(self, el: Element) -> list[float] | None:
        return el.bounds

    async def read_selection(self) -> str:
        r = await self.link.request("ax_selection", pid=self.pid)
        return r.get("text") or ""

    async def replace_selection(self, text: str) -> NativeResult:
        r = await self.link.request("ax_replace_selection", text=text, pid=self.pid)
        return NativeResult(bool(r.get("ok")), r.get("detail", ""))

    async def capture(self, max_width: int = 1280) -> dict[str, Any]:
        return await self.link.request("capture_window", max_width=max_width, pid=self.pid, timeout=6.0)

    async def activate(self, name: str) -> bool:
        r = await self.link.request("activate_app", name=name, timeout=5.0)
        return bool(r.get("ok"))
