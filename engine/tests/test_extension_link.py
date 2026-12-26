"""How the extension and the engine are connected: only to each other, and only for what the engine uses."""
import ast
import asyncio
import json
import os
import re
import stat
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from voxdom.browser import host
from voxdom.browser.cdp import CDPError
from voxdom.browser.extension import TO_BROWSER, VERSION, ExtensionHub

REPO = Path(__file__).resolve().parents[2]
PYTHON = Path(os.path.realpath(sys.executable))     # not the venv's: a repo in Documents would make macOS ask


@pytest.fixture
def home(monkeypatch, tmp_path_factory):
    import shutil, tempfile
    d = Path(tempfile.mkdtemp(prefix="vx-"))        # short: a socket's path has at most 104 characters
    monkeypatch.setenv("VOXDOM_HOME", str(d))
    for name, path in {"HOME": d, "FOLDER": d / "browser", "SOCKET": d / "browser/browser.sock"}.items():
        monkeypatch.setattr(host, name, path)
    yield d
    shutil.rmtree(d)


def test_the_extension_allows_exactly_what_the_engine_uses():
    js = (REPO / "extension/background.js").read_text()
    names = lambda name: set(re.findall(r'"([\w.]+)"', js.split(f"const {name} = new Set([")[1].split("]")[0]))
    allowed = names("COMMANDS") | names("EVENTS") | set(re.findall(r'case "([\w.]+)"', js)) | {"Target.detachedFromTarget"}
    used = {n.value for d in ("browser", "native") for f in (REPO / "engine/voxdom" / d).glob("*.py")
            for n in ast.walk(ast.parse(f.read_text()))
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r"[A-Z]\w+\.[a-z]\w+", n.value)}
    # Only with a debug port: the engine does without them here.
    assert used - {"SystemInfo.getProcessInfo", "Target.detachFromTarget"} == allowed


def test_browsers_start_the_installed_program_never_the_repos(home, monkeypatch, tmp_path):
    support = tmp_path / "Library/Application Support"
    (support / "BraveSoftware/Brave-Browser").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with pytest.raises(SystemExit):
        host.install()                              # this one runs from the repo
    assert not list(support.rglob("*.json"))
    script = home.resolve() / "engine/lib/python3.12/site-packages/voxdom/browser/host.py"
    host.install(script)
    files = list(support.rglob("*.json"))
    assert support / "Google/Chrome/NativeMessagingHosts/dev.voxdom.browser.json" in files     # where Brave looks
    assert not (support / "Microsoft Edge").exists()                                            # not on this Mac
    for f in files:
        m = json.loads(f.read_text())
        assert m["path"] == str(home / "browser/host") and m["name"] == f.stem
        assert m["allowed_origins"] == [f"chrome-extension://{host.EXTENSION_ID}/"]
    start = (home / "browser/host").read_text()
    assert f"exec {home}/engine/bin/python -I -S {script} " in start and str(REPO) not in start
    assert os.access(home / "browser/host", os.X_OK)
    assert '"$ENGINE_ENV/bin/python" -I -m voxdom.browser.host install' in (REPO / "scripts/install.sh").read_text()


def test_the_program_needs_nothing_but_python_itself():
    imported = {(n.module if isinstance(n, ast.ImportFrom) else n.names[0].name).split(".")[0]
                for n in ast.walk(ast.parse(Path(host.__file__).read_text())) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert imported <= sys.stdlib_module_names


class Browser:
    """The browser's side: starts the program as a browser does and speaks for the extension."""
    def __init__(self):
        self.p = subprocess.Popen([PYTHON, "-I", "-S", host.__file__, "chrome-extension://x/"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd="/")
        self.post({"type": "hello", "browser": "Brave", "version": VERSION})

    def post(self, msg):
        data = json.dumps(msg).encode()
        self.p.stdin.write(struct.pack("=I", len(data)) + data)
        self.p.stdin.flush()

    def get(self):
        return json.loads(self.p.stdout.read(struct.unpack("=I", self.p.stdout.read(4))[0]))

    async def ended(self):
        return await asyncio.to_thread(self.p.wait, 5)


async def stop(hub):
    hub._server.close()
    for b in list(hub.browsers):
        await b.close()


def test_the_extension_finds_the_engine_whenever_it_starts(home):
    async def go():
        early = Browser()                           # before the engine
        await asyncio.sleep(0.5)
        assert early.p.poll() is None
        hub = ExtensionHub()
        await hub.start()
        mode = lambda p: stat.S_IMODE(p.stat().st_mode)
        assert mode(home / "browser") == 0o700 and mode(home / "browser/browser.sock") == 0o600
        b = await hub.wait_for_browser(5)
        assert b.name == "Brave" and not b.outdated
        asked = asyncio.ensure_future(b.cdp.send("Runtime.evaluate", {"expression": "é"}))
        m = await asyncio.to_thread(early.get)
        assert m["method"] == "Runtime.evaluate" and m["params"] == {"expression": "é"}
        page = "é" * 9_000_000                      # as large as a very long page
        await asyncio.to_thread(early.post, {"id": m["id"], "result": {"value": page}})
        assert (await asked)["value"] == page
        with pytest.raises(CDPError):               # the browser would end the connection
            await b.cdp.send("Input.insertText", {"text": "x" * TO_BROWSER})
        assert b in hub.browsers

        await stop(hub)                             # the engine goes: so does the program
        assert await early.ended() == 0 and hub.browsers == []
        with pytest.raises(CDPError):
            await b.cdp.send("Runtime.evaluate")
        again, hub = Browser(), ExtensionHub()
        await hub.start()                           # the file of the one before is still there
        await hub.wait_for_browser(5)
        await stop(hub)
        await again.ended()
    asyncio.run(go())


def test_the_program_ends_with_the_browser(home):
    async def go():
        waiting = Browser()
        await asyncio.sleep(0.5)
        waiting.p.stdin.close()
        assert await waiting.ended() == 0
        hub = ExtensionHub()
        await hub.start()
        connected = Browser()
        await hub.wait_for_browser(5)
        connected.p.stdin.close()
        assert await connected.ended() == 0
        for _ in range(50):
            if not hub.browsers:
                break
            await asyncio.sleep(0.02)
        assert hub.browsers == []
        await stop(hub)
    asyncio.run(go())


def test_an_extension_too_old_to_connect_is_noticed_and_sent_nothing():
    async def go():
        hub, port = ExtensionHub(), 47000 + os.getpid() % 600
        looking = asyncio.ensure_future(hub.look_for_old(port, 5))
        await asyncio.sleep(0.2)
        with pytest.raises(WebSocketException):
            async with connect(f"ws://127.0.0.1:{port}", origin="https://example.com"):
                pass
        assert hub.too_old == ""
        got = []
        async with connect(f"ws://127.0.0.1:{port}", origin=f"chrome-extension://{host.EXTENSION_ID}") as ws:
            await ws.send(json.dumps({"type": "hello", "voxdom": 1, "browser": "Brave", "version": "0.2.0"}))
            async for m in ws:
                got.append(m)
        await looking
        assert hub.too_old == "Brave" and got == [] and hub.browsers == []
        with pytest.raises(OSError):                # the port is closed again
            await connect(f"ws://127.0.0.1:{port}")
        await ExtensionHub().look_for_old(port, 0.1)    # and it doesn't stay open for nothing
    asyncio.run(go())
