"""Minimal async Chrome DevTools Protocol client.

One browser-level websocket; pages are attached in "flat" mode so every
command is routed by sessionId over the same socket.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import urllib.request
from collections import defaultdict
from typing import Any, Awaitable, Callable

import websockets

DEFAULT_PORT = int(os.environ.get("VOXDOM_CDP_PORT", "9222"))


class CDPError(RuntimeError):
    pass


class CDP:
    def __init__(self, ws):
        self._ws = ws
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._listeners: dict[str, list[Callable[[dict, str | None], Any]]] = defaultdict(list)
        self._reader = asyncio.create_task(self._read_loop())

    @classmethod
    async def connect(cls, port: int = DEFAULT_PORT) -> "CDP":
        url = f"http://127.0.0.1:{port}/json/version"
        try:
            info = await asyncio.to_thread(lambda: json.load(urllib.request.urlopen(url, timeout=2)))
        except Exception as e:  # noqa: BLE001
            raise CDPError(
                f"Chrome debug endpoint not reachable on port {port}. "
                "Start it with scripts/chrome-debug.sh"
            ) from e
        if not str(info.get("webSocketDebuggerUrl")).startswith((f"ws://127.0.0.1:{port}/", f"ws://localhost:{port}/")):
            raise CDPError(f"what answers on port {port} isn't Chrome's debug port")
        ws = await websockets.connect(info["webSocketDebuggerUrl"], max_size=256 * 1024 * 1024)
        return cls(ws)

    async def close(self) -> None:
        self._reader.cancel()
        await self._ws.close()

    async def send(self, method: str, params: dict | None = None, session_id: str | None = None,
                   timeout: float = 10.0) -> dict:
        msg_id = next(self._ids)
        msg: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        await self._ws.send(json.dumps(msg))
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(msg_id, None)

    def on(self, event: str, handler: Callable[[dict, str | None], Any]) -> None:
        self._listeners[event].append(handler)

    def off(self, event: str, handler: Callable[[dict, str | None], Any]) -> None:
        if handler in self._listeners.get(event, []):
            self._listeners[event].remove(handler)

    async def wait_for_event(self, event: str, predicate: Callable[[dict, str | None], bool] | None = None,
                             timeout: float = 5.0) -> dict:
        fut = asyncio.get_running_loop().create_future()

        def handler(params, sid):
            if not fut.done() and (predicate is None or predicate(params, sid)):
                fut.set_result(params)

        self.on(event, handler)
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.off(event, handler)

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut and not fut.done():
                        if "error" in msg:
                            fut.set_exception(CDPError(f"{msg['error'].get('message')} ({msg['error'].get('code')})"))
                        else:
                            fut.set_result(msg.get("result", {}))
                elif "method" in msg:
                    for h in list(self._listeners.get(msg["method"], [])):
                        r = h(msg.get("params", {}), msg.get("sessionId"))
                        if isinstance(r, Awaitable):
                            asyncio.ensure_future(r)
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(CDPError("CDP connection closed"))


class Page:
    """An attached page target."""

    def __init__(self, cdp: CDP, target_id: str, session_id: str, url: str, title: str):
        self.cdp = cdp
        self.target_id = target_id
        self.session_id = session_id
        self.url = url
        self.title = title

    async def send(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        return await self.cdp.send(method, params, self.session_id, timeout=timeout)

    async def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        r = await self.send("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": await_promise,
        })
        if "exceptionDetails" in r:
            raise CDPError(r["exceptionDetails"].get("text", "evaluate failed"))
        return r.get("result", {}).get("value")


class Browser:
    def __init__(self, cdp: CDP):
        self.cdp = cdp
        self._sessions: dict[str, str] = {}  # targetId -> sessionId
        cdp.on("Target.detachedFromTarget", self._on_detached)

    @classmethod
    async def connect(cls, port: int = DEFAULT_PORT) -> "Browser":
        return cls(await CDP.connect(port))

    async def close(self) -> None:
        await self.cdp.close()

    def _on_detached(self, params, _sid):
        for tid, sid in list(self._sessions.items()):
            if sid == params.get("sessionId"):
                del self._sessions[tid]

    async def page_targets(self) -> list[dict]:
        r = await self.cdp.send("Target.getTargets")
        return [t for t in r["targetInfos"] if t["type"] == "page" and not t["url"].startswith("devtools://")]

    async def attach(self, target: dict) -> Page:
        tid = target["targetId"]
        sid = self._sessions.get(tid)
        if sid is None:
            r = await self.cdp.send("Target.attachToTarget", {"targetId": tid, "flatten": True})
            sid = r["sessionId"]
            self._sessions[tid] = sid
        return Page(self.cdp, tid, sid, target["url"], target["title"])

    async def active_page(self) -> Page:
        """The tab the user is looking at: visible + focused window wins, else any visible tab."""
        targets = await self.page_targets()
        if not targets:
            return await self.new_tab("about:blank")
        pages = await asyncio.gather(*(self.attach(t) for t in targets))

        async def state(p: Page):
            try:
                return await asyncio.wait_for(
                    p.evaluate("[document.visibilityState, document.hasFocus()]"), 1.0)
            except Exception:  # noqa: BLE001
                return ["hidden", False]

        states = await asyncio.gather(*(state(p) for p in pages))
        for p, (vis, focus) in zip(pages, states):
            if vis == "visible" and focus:
                return p
        for p, (vis, _f) in zip(pages, states):
            if vis == "visible":
                return p
        return pages[0]

    async def new_tab(self, url: str) -> Page:
        r = await self.cdp.send("Target.createTarget", {"url": url})
        targets = await self.page_targets()
        t = next(t for t in targets if t["targetId"] == r["targetId"])
        return await self.attach(t)

    async def activate(self, page: Page) -> None:
        await self.cdp.send("Target.activateTarget", {"targetId": page.target_id})
