"""The small program the browser starts for the Voxdom extension (Chrome's "native messaging").

The browser runs it only for the extension named in its manifest and talks to it over stdin and
stdout. It passes everything on, unchanged, to the engine's socket in a folder only you can open,
so no port is open. It ends when the browser or the engine does; the extension then starts a new
one, which sleeps until there is an engine again.

`python -I -m voxdom.browser.host install` tells the browsers on this Mac about it (scripts/install.sh
does this). macOS counts the program as one of its own, not as Voxdom or the browser, so everything it
opens must be where no permission is needed: never in Documents. Standard library only.
"""
from __future__ import annotations

import json
import os
import select
import shlex
import socket
import sys
import threading
from pathlib import Path

NAME = "dev.voxdom.browser"                         # as in extension/background.js
EXTENSION_ID = "odbcipabonmpffcabpkioeanebhffgoi"   # fixed by the key in extension/manifest.json
HOME = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom"))
FOLDER = HOME / "browser"
SOCKET = FOLDER / "browser.sock"
BUFFER = 1024 * 1024     # macOS gives these sockets 8 KB, slow for a whole page
# In ~/Library/Application Support: where each browser keeps its data, and where it looks for such
# programs. Brave looks in Chrome's folder (seen in 159); its own is there in case that changes.
BROWSERS = {
    "BraveSoftware/Brave-Browser": ("Google/Chrome", "BraveSoftware/Brave-Browser"),
    "Google/Chrome": ("Google/Chrome",),
    "Microsoft Edge": ("Microsoft Edge",),
    "Arc/User Data": ("Arc/User Data",),
    "Chromium": ("Chromium",),
}


def register(python: Path, script: Path, support: Path) -> list[str]:
    """Write the program's start file and tell every browser on this Mac about it. Returns which."""
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    start = FOLDER / "host"
    # -I -S: nothing from the environment, the current folder or installed packages is looked at.
    start.write_text(f'#!/bin/sh\nexec {shlex.quote(str(python))} -I -S {shlex.quote(str(script))} "$@"\n')
    start.chmod(0o700)
    manifest = json.dumps({
        "name": NAME, "description": "Connects the Voxdom extension to Voxdom on this Mac",
        "path": str(start), "type": "stdio", "allowed_origins": [f"chrome-extension://{EXTENSION_ID}/"]}, indent=2)
    found = [b for b in BROWSERS if (support / b).is_dir()]
    for place in {p for b in found for p in BROWSERS[b]}:
        path = support / place / "NativeMessagingHosts" / f"{NAME}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(manifest)
    return found


def install(script: Path = Path(__file__).resolve()) -> None:
    """Only the engine installed in ~/.voxdom, never one run from the repo."""
    engine = HOME / "engine"
    if not script.is_relative_to(engine.resolve()):
        sys.exit("run scripts/install.sh: browsers can only start the installed engine")
    found = register(engine / "bin/python", script, Path.home() / "Library/Application Support")
    print("browsers set up for the extension: " + (", ".join(found) or "none found"))


def wait_for_engine() -> socket.socket | None:
    """Connected to the engine, or None when the browser has gone. Sleeps until one of the two."""
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = os.open(FOLDER, os.O_EVTONLY)
    gone = select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME
    events = select.kqueue()
    events.control([
        select.kevent(folder, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR, select.KQ_NOTE_WRITE | gone),
        select.kevent(0, select.KQ_FILTER_READ, select.KQ_EV_ADD | select.KQ_EV_CLEAR)], 0)
    while True:
        s = socket.socket(socket.AF_UNIX)
        try:
            s.connect(str(SOCKET))
            return s
        except OSError:
            s.close()
        for e in events.control(None, 2):
            if (e.ident == 0 and e.flags & select.KQ_EV_EOF) or (e.ident == folder and e.fflags & gone):
                return None


def main() -> None:
    if sys.argv[1:] == ["install"]:
        return install()
    engine = wait_for_engine()
    if engine is None:
        return
    engine.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, BUFFER)

    def to_browser() -> None:
        try:
            while data := memoryview(engine.recv(BUFFER)):
                while data:
                    data = data[os.write(1, data):]
        finally:
            os._exit(0)

    threading.Thread(target=to_browser, daemon=True).start()
    try:
        while data := os.read(0, BUFFER):
            engine.sendall(data)
    finally:
        os._exit(0)     # either side ending ends both


if __name__ == "__main__":
    main()
