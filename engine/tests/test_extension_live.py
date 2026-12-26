"""The browser extension, end to end, in a real headless Brave (or Chrome).

Opt-in: VOXDOM_EXT_TEST=1 uv run pytest tests/test_extension_live.py
Starts its own headless browser with a throwaway profile, home folder and copies of the extension and
of the program that connects it, so it never touches your browser or a running Voxdom, and macOS has
nothing to ask permission for. The same tab is read
both through the extension and through a debug port: the model must see exactly the same page.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from voxdom.browser import actions as A
from voxdom.browser import host
from voxdom.browser.cdp import Browser, CDPError
from voxdom.browser.extension import ExtensionHub
from voxdom.browser.session import BrowserSession

pytestmark = pytest.mark.skipif(not os.environ.get("VOXDOM_EXT_TEST"), reason="set VOXDOM_EXT_TEST=1")

REPO = Path(__file__).resolve().parents[2]
BROWSERS = {
    "brave": "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def setup(tmp_path):
    cdp_port, site_port = _free_port(), _free_port()
    ext = tmp_path / "extension"
    shutil.copytree(REPO / "extension", ext)
    # The browser looks for the program in the home folder, whatever its profile. The venv's Python may
    # be in Documents, which would make macOS ask: use the one it was made from.
    support, script = tmp_path / "home/Library/Application Support", tmp_path / "host.py"
    (support / "Google/Chrome").mkdir(parents=True)
    shutil.copy(host.__file__, script)
    host.register(Path(os.path.realpath(sys.executable)), script, support)
    site = subprocess.Popen(["python3", "-m", "http.server", str(site_port), "-d", str(REPO / "eval/sites"),
                             "--bind", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    exe = BROWSERS[os.environ.get("VOXDOM_EXT_BROWSER", "brave")]
    browser = subprocess.Popen([
        exe, "--headless=new", f"--user-data-dir={tmp_path / 'profile'}", f"--load-extension={ext}",
        f"--disable-extensions-except={ext}", f"--remote-debugging-port={cdp_port}",
        "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
        "--window-size=1280,900", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=os.environ | {"CFFIXED_USER_HOME": str(tmp_path / "home")}, cwd=tmp_path)
    time.sleep(0.5)
    yield cdp_port, f"http://127.0.0.1:{site_port}"
    browser.terminate()
    site.terminate()
    browser.wait(10)
    site.wait(10)
    for _ in range(20):
        if not (left := subprocess.run(["pgrep", "-f", str(script)], capture_output=True, text=True).stdout.split()):
            break
        time.sleep(0.1)
    for pid in left:
        os.kill(int(pid), 9)
    assert not left     # the program ended with its browser


async def _stop(hub):
    hub._server.close()
    for b in list(hub.browsers):
        await b.close()


async def _run(cdp_port, site):
    hub = ExtensionHub()
    await hub.start()
    ext = await hub.wait_for_browser(30)
    assert not ext.outdated     # it says its version, and it's the one the engine expects
    web = BrowserSession(ext)
    page = await web.refresh_page()
    await A.navigate(page, site + "/form.html")
    await asyncio.sleep(0.4)
    via_ext = await web.snapshot()

    direct = BrowserSession(await Browser.connect(cdp_port))
    # The same tab through the debug port.
    targets = await direct.browser.page_targets()
    t = next(t for t in targets if t["url"].endswith("/form.html"))
    direct.page = await direct.browser.attach(t)
    from voxdom.browser.tree import snapshot
    via_port = await snapshot(direct.page)

    # Use it: type into a field, pick an option, press a button.
    first = next(e for e in via_ext.elements.values() if e.name == "First name")
    r1 = await web.execute({"tool": "type", "element_id": first.id, "text": "Ada"})
    country = next(e for e in via_ext.elements.values() if e.name == "Country")
    r2 = await web.execute({"tool": "select", "element_id": country.id, "text": "India"})
    value = await page.evaluate("document.querySelector('input').value")
    chosen = await page.evaluate("[...document.querySelectorAll('select')].map(s => s.value).join(',')")
    tabs_before = len(await ext.page_targets())
    await web.execute({"tool": "new_tab", "element_id": None, "text": site + "/inbox.html"})
    await asyncio.sleep(0.5)
    inbox = await web.snapshot()
    tabs_after = len(await ext.page_targets())
    await web.execute({"tool": "navigate", "text": site + "/form.html", "new_tab": True})
    form = await web.snapshot()
    kept = [t["url"].rsplit("/", 1)[-1] for t in await ext.page_targets()]
    # Whole lists, other tabs, and links opened behind this page.
    await web.execute({"tool": "navigate", "text": site + "/inbox.html"})
    await web.snapshot()
    mails = await web.items()
    archived = await web.click_in(next(m["text"] for m in mails if "GitHub" in m["text"]), "Archive")
    await asyncio.sleep(0.3)
    left = [m["text"][:6] for m in await web.items()]
    tree = await web.snapshot()
    here = tree.url
    others = await web.execute({"tool": "read_tabs", "ids": [i + 1 for i, t in enumerate(web._tabs) if "form" in t["url"]]})
    opened = await web.execute({"tool": "open_tabs", "urls": [site + "/shop.html", site + "/article.html"]})
    again = await web.execute({"tool": "open_tabs", "urls": [site + "/shop.html"]})
    await asyncio.sleep(0.5)
    lists = (len(mails), archived, left, others.detail, opened, again, (await web.snapshot()).url == here, len(await ext.page_targets()))
    # A frame from another site: read the same both ways, and used.
    await A.navigate(page, site + "/article.html?framed")
    await page.evaluate("""document.body.prepend(Object.assign(document.createElement("iframe"), {title: "Sign up", width: 600, height: 400,
        src: location.origin.replace("127.0.0.1", "localhost") + "/form.html"}))""")
    await asyncio.sleep(0.6)
    web.page, web.tree = page, await snapshot(page)
    direct.page = await direct.browser.attach(next(t for t in await direct.browser.page_targets() if t["url"].endswith("?framed")))
    framed = (web.tree.text(), (await snapshot(direct.page)).text())
    name = next(e for e in web.tree.elements.values() if e.name == "First name")
    await web.execute({"tool": "type", "element_id": name.id, "text": "Grace"})
    web.tree = await snapshot(page)
    lists += (framed, next(e.value for e in web.tree.elements.values() if e.name == "First name"))
    await direct.close()
    await _stop(hub)
    return via_ext, via_port, (r1, r2, value, chosen), (tabs_before, tabs_after, inbox), (form, kept), lists


def test_extension_reads_and_acts_like_the_debug_port(setup):
    via_ext, via_port, acted, tabs, (form, kept), lists = asyncio.run(_run(*setup))
    assert via_ext.text() == via_port.text()          # the model sees the same page either way
    assert "First name" in via_ext.text() and len(via_ext.elements) > 5
    r1, r2, value, chosen = acted
    assert r1.ok and value == "Ada", (r1, value)
    assert r2.ok and ("in" in chosen.lower().split(",") or "india" in chosen.lower()), (r2, chosen)
    print(f"\n{len(via_ext.elements)} elements, {len(via_ext.text())} chars, identical both ways; chose {chosen}")
    before, after, inbox = tabs
    assert after == before + 1 and "Reply" in inbox.text()
    assert "First name" in form.text() and sorted(kept) == ["form.html", "form.html", "inbox.html"]   # nothing replaced
    n, archived, left, others, opened, again, stayed, n_tabs, framed, typed = lists
    assert framed[0] == framed[1] and "First name" in framed[0] and typed == "Grace"
    assert n == 3 and archived.ok and left == ["Alex K", "Priya "], (n, archived, left)
    assert "First name" in others
    assert opened.ok and '"' in opened.detail and again.detail.startswith("not repeated") and stayed and n_tabs == 5, (opened, again, stayed, n_tabs)


async def _refused(ext, method, params=None, session=None):
    try:
        await ext.cdp.send(method, params, session)
    except CDPError as e:
        return str(e)


async def _limits(cdp_port, site):
    hub = ExtensionHub()
    await hub.start()
    ext = await hub.wait_for_browser(30)
    page = await ext.active_page()
    before = len(await ext.page_targets())
    assert "isn't available" in await _refused(ext, "Network.getAllCookies", {}, page.session_id)
    assert "isn't available" in await _refused(ext, "Browser.close")
    for url in ("file:///etc/hosts", "chrome://settings", "javascript:1", "data:text/html,x"):
        assert "only http(s)" in await _refused(ext, "Target.createTarget", {"url": url}), url
        assert "only http(s)" in await _refused(ext, "Page.navigate", {"url": url}, page.session_id), url
    assert "no session" in await _refused(ext, "Runtime.evaluate", {"expression": "1"}, "tab-999999")
    for tab in ("x", "-1", "1.5", ""):
        assert "no tab" in await _refused(ext, "Target.closeTarget", {"targetId": tab}), tab
    assert len(await ext.page_targets()) == before
    # Too much for one message: an error for that command, and the connection stays.
    assert await _refused(ext, "Runtime.evaluate", {"expression": "'x'.repeat(70 << 20)", "returnByValue": True}, page.session_id)
    assert await page.evaluate("1 + 1") == 2

    # Voxdom starts again: the extension comes back by itself.
    await _stop(hub)
    hub = ExtensionHub()
    await hub.start()
    ext = await hub.wait_for_browser(10)
    assert await (await ext.active_page()).evaluate("1 + 2") == 3
    await _stop(hub)


def test_the_extension_does_only_what_voxdom_needs_and_reconnects(setup):
    asyncio.run(_limits(*setup))


# It lets go of a tab after 15 s without a command.
LET_GO_S = 17


async def _after_letting_go(cdp_port, site):
    hub = ExtensionHub()
    await hub.start()
    ext = await hub.wait_for_browser(30)
    web = BrowserSession(ext)
    page = await web.refresh_page()
    await A.navigate(page, site + "/article.html?framed")
    await page.evaluate("""document.body.prepend(Object.assign(document.createElement("iframe"), {title: "Sign up", width: 600, height: 400,
        src: location.origin.replace("127.0.0.1", "localhost") + "/article.html"}))""")
    await asyncio.sleep(0.8)
    await web.snapshot()
    # A frame of a third one inside it: only the frame between them is asked about it.
    await page.within(web.tree.frames[0]).evaluate("""document.body.prepend(Object.assign(document.createElement("iframe"),
        {title: "Sign up", width: 500, height: 300, src: location.origin.replace("localhost", "127.0.0.1") + "/form.html"}))""")
    await asyncio.sleep(0.8)
    await web.snapshot()
    assert len(web.tree.frames) == 2, web.tree.frames
    reads = []
    for _ in range(2):   # several commands at once, on a tab to attach to again
        await asyncio.sleep(LET_GO_S)
        reads.append(len((await web.snapshot()).elements))
    field = next(e for e in web.tree.elements.values() if e.name == "First name")
    await asyncio.sleep(LET_GO_S)   # the user thinks about it, then answers
    clicked = await web.execute({"tool": "click", "element_id": field.id})
    await asyncio.sleep(LET_GO_S)
    await web.execute({"tool": "type", "element_id": field.id, "text": "Ada"})
    value = next(e.value for e in (await web.snapshot()).elements.values() if e.name == "First name")
    await _stop(hub)
    return reads, clicked, value


def test_a_tab_it_let_go_of_is_read_and_its_frames_used_again(setup):
    reads, clicked, value = asyncio.run(_after_letting_go(*setup))
    assert reads[0] == reads[1] > 0
    assert clicked.ok and "via DOM" not in clicked.detail and value == "Ada", (clicked, value)   # a real click, in the frame
