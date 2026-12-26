"""The Voxdom browser extension: DevTools commands for the user's everyday browser.

A debug port only works on a separate profile, so for your own Brave/Chrome the extension
(`extension/` in the repo) runs the same DevTools commands with chrome.debugger. The browser
connects it to a private socket here through a small program (host.py). To the rest of the engine
it is just another `Browser`: same page reading, same actions, same code the evals test.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import struct

from websockets.asyncio.server import ServerConnection, serve
from websockets.typing import Origin

from . import host
from .cdp import CDP, Browser, CDPError, Page

log = logging.getLogger("voxdom.extension")

VERSION = "0.3.1"   # as in extension/manifest.json; raise both when the extension changes
OLD_PORT = 47615    # where versions before 0.3.0 connect
OLD_SECONDS = 75    # they try every 5 s, or every 30 s when the browser has put them to sleep
TO_BROWSER = 1024 * 1024          # the longest message a browser takes from a program,
FROM_BROWSER = 64 * 1024 * 1024   # and the longest it gives to one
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


class Link:
    """One extension, used by CDP like a websocket. A message is its length (4 bytes) and its JSON,
    as browsers do it; the host passes both on as they are."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader, self.writer = reader, writer

    async def send(self, text: str) -> None:
        data = text.encode()
        if len(data) > TO_BROWSER:
            raise CDPError("too long to pass on to the browser")
        try:
            self.writer.write(struct.pack("=I", len(data)) + data)
            await self.writer.drain()
        except (ConnectionError, RuntimeError) as e:
            raise CDPError("the browser extension is no longer connected") from e

    async def recv(self) -> bytes:
        size, = struct.unpack("=I", await self.reader.readexactly(4))
        if size > FROM_BROWSER:
            raise ValueError(f"message too long: {size}")
        return await self.reader.readexactly(size)

    async def __aiter__(self):
        try:
            while True:
                yield await self.recv()
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass

    async def close(self) -> None:
        self.writer.close()


def usable(url: str) -> bool:
    return bool(url) and not url.startswith(_OFF_LIMITS)


class ExtensionHub:
    """Accepts the extension's connections (one per browser that has it installed)."""

    def __init__(self) -> None:
        self.browsers: list[ExtensionBrowser] = []
        self.too_old = ""       # the browser with an extension that can't connect any more
        self._changed = asyncio.Event()

    async def start(self) -> None:
        host.FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
        host.FOLDER.chmod(0o700)
        new = host.SOCKET.with_suffix(".new")
        new.unlink(missing_ok=True)
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(new))
        new.chmod(0o600)
        self._server = await asyncio.start_unix_server(self._handle, sock=s, limit=4 * host.BUFFER)
        new.rename(host.SOCKET)     # last: hosts waiting for it connect the moment it appears
        log.info("waiting for the browser extension on %s", host.SOCKET)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        link = Link(reader, writer)
        try:
            hello = json.loads(await asyncio.wait_for(link.recv(), 5))
            if hello.get("type") != "hello":
                raise ValueError("not the extension")
        except Exception:  # noqa: BLE001
            writer.close()
            return
        b = ExtensionBrowser(CDP(link), str(hello.get("browser", "browser")), str(hello.get("version") or ""))
        self.browsers.append(b)
        if self.too_old == b.name:
            self.too_old = ""
        self._changed.set()
        log.info("browser extension connected (%s)", b.name)
        try:
            await asyncio.wait([b.cdp._reader])
        finally:
            self.browsers.remove(b)
            writer.close()
            log.info("browser extension disconnected (%s)", b.name)

    async def look_for_old(self, port: int = OLD_PORT, seconds: float = OLD_SECONDS) -> None:
        """An extension from before 0.3.0 still tries the port it used, and nothing would say why it
        no longer works. For a short while after starting, see if one does. It is only noted, to tell
        the user how to update it: no command is ever sent there."""
        seen = asyncio.Event()

        async def note(ws: ServerConnection) -> None:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.too_old = re.sub(r"[^\w .]", "", str(hello.get("browser", "")))[:30] or "your browser"
            log.warning("the browser extension in %s is too old to connect: reload it", self.too_old)
            seen.set()
        try:
            async with serve(note, "127.0.0.1", port, origins=[Origin(f"chrome-extension://{host.EXTENSION_ID}")], max_size=4096):
                await asyncio.wait_for(seen.wait(), seconds)
        except (OSError, asyncio.TimeoutError):
            pass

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
