"""The Voxdom browser extension: DevTools commands for the user's everyday browser.

A debug port only works on a separate profile, so for your own Brave/Chrome the extension
(`extension/` in the repo) connects here and runs the same DevTools commands with
chrome.debugger. To the rest of the engine it is just another `Browser`: same page reading,
same actions, same code the evals test.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re

from websockets.asyncio.server import ServerConnection, serve
from websockets.typing import Origin

from .cdp import CDP, Browser, Page

log = logging.getLogger("voxdom.extension")

PORT = int(os.environ.get("VOXDOM_EXT_PORT", "47615"))
EXTENSION_ID = "odbcipabonmpffcabpkioeanebhffgoi"   # fixed by the key in extension/manifest.json
VERSION = "0.3.0"   # as in extension/manifest.json; raise both when the extension changes
ORIGIN = f"chrome-extension://{EXTENSION_ID}"
# Pages a browser won't let extensions use: these stay on Accessibility.
_OFF_LIMITS = ("chrome://", "brave://", "edge://", "arc://", "chrome-extension://", "devtools://",
               "view-source:", "https://chrome.google.com/webstore", "https://chromewebstore.google.com")


class ExtensionBrowser(Browser):
    """A browser reached through the extension."""

    def __init__(self, cdp: CDP, name: str, version: str = ""):
        super().__init__(cdp)
        self.name = name
        number = lambda v: [int(n) for n in re.findall(r"\d+", v)]
        self.outdated = number(version) < number(VERSION)   # still works; browsers don't update it themselves

    async def active(self) -> dict:
        """The tab in front in this browser, with focused = this browser is the app in front."""
        return await self.cdp.send("Voxdom.activeTab", timeout=1.5)

    async def active_page(self) -> Page:
        t = await self.active()
        if not t.get("targetId"):
            return await self.new_tab("about:blank")
        return await self.attach(t)


def usable(url: str) -> bool:
    return bool(url) and not url.startswith(_OFF_LIMITS)


class ExtensionHub:
    """Accepts the extension's connections (one per browser that has it installed)."""

    def __init__(self) -> None:
        self.browsers: list[ExtensionBrowser] = []
        self._changed = asyncio.Event()

    async def start(self, port: int = PORT) -> None:
        # origins=[ORIGIN]: web pages can open sockets to 127.0.0.1 too, but they can't fake the
        # Origin header, so only the extension gets in.
        self._server = await serve(self._handle, "127.0.0.1", port, origins=[Origin(ORIGIN)],
                                   max_size=256 * 1024 * 1024, ping_interval=None)
        log.info("waiting for the browser extension on 127.0.0.1:%d", port)

    async def _handle(self, ws: ServerConnection) -> None:
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
        except Exception:  # noqa: BLE001
            return
        if hello.get("type") != "hello":
            return
        b = ExtensionBrowser(CDP(ws), str(hello.get("browser", "browser")), str(hello.get("version") or ""))
        self.browsers.append(b)
        self._changed.set()
        log.info("browser extension connected (%s)", b.name)
        try:
            await ws.wait_closed()
        finally:
            self.browsers.remove(b)
            log.info("browser extension disconnected (%s)", b.name)

    async def wait_for_browser(self, timeout: float = 20) -> ExtensionBrowser:
        async def first():
            while not self.browsers:
                self._changed.clear()
                await self._changed.wait()
            return self.browsers[0]
        return await asyncio.wait_for(first(), timeout)

    async def can_use(self, b: ExtensionBrowser) -> bool:
        """Whether its current tab can be used, in front or not."""
        try:
            return b in self.browsers and usable((await b.active()).get("url", ""))
        except Exception:  # noqa: BLE001
            return False

    async def in_front(self) -> ExtensionBrowser | None:
        """The browser you're using right now, if it has the extension and its tab is usable."""
        async def ask(b):
            try:
                return b, await b.active()
            except Exception:  # noqa: BLE001
                return b, {}
        for b, t in await asyncio.gather(*(ask(b) for b in list(self.browsers))):
            if t.get("focused") and usable(t.get("url", "")):
                return b
        return None
