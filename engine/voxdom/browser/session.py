"""High-level browser session: snapshot the active tab and execute actions
expressed as the agent's action dicts."""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from ..safety.untrusted import shows
from . import actions as A
from . import items
from .cdp import Browser, Page
from .tree import Element, TreeSnapshot, snapshot

STATE_DIR = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom")) / "state"


LOADED_JS = "document.readyState === 'complete' && location.href !== 'about:blank'"

# Something in view that says more is coming: a spinner, a part marked busy, a bar without a value.
LOADING_JS = r"""(() => document.readyState === "loading" ||
    [...document.querySelectorAll("[role=progressbar]:not([aria-valuenow]),progress:not([value]),[aria-busy=true],[class*=spinner i],[class*=skeleton i]")].some(e => {
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth &&
            e.checkVisibility({opacityProperty: true, visibilityProperty: true});
    }))()"""


def _shares_a_word(a: str, b: str) -> bool:
    words = lambda t: {w for w in re.findall(r"\w+", t.lower()) if len(w) > 3}
    return not words(a) or bool(words(a) & words(b))


# "example.co.uk": the name comes before both parts.
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "ne", "or", "go"}


def _says(text: str, name: str) -> bool:
    """The name is in the text as words of its own, however it is spaced: "Acme Corp" says "acmecorp"."""
    letters = [re.escape(c) for c in name.lower() if c.isalnum()]
    return bool(letters) and re.search(r"(?<![^\W_])" + r"[\W_]*".join(letters) + r"(?![^\W_])", text.lower()) is not None


def _host(tab: dict) -> str:
    """The site a tab is on. Nothing for blank and browser pages, and for a bare address, which names no site."""
    u = urlsplit(tab.get("url") or "")
    host = (u.hostname or "").removeprefix("www.") if u.scheme in ("http", "https") else ""
    return "" if ":" in host or re.fullmatch(r"[\d.]+", host) else host


def with_site(title: str, tab: dict) -> str:
    """A tab's title as shown, with its site when the title doesn't say it: "Open roles (careers.example.com)".
    People ask for a tab by whose page it is, and many titles leave that out."""
    host = _host(tab)
    parts = host.split(".")
    if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        parts.pop()
    return title if not host or _says(title, parts[-2] if len(parts) > 1 else host) else f"{title} ({host})".strip()


class BrowserSession:
    def __init__(self, browser: Browser):
        self.browser = browser
        self.page: Page | None = None
        self.tree: TreeSnapshot | None = None
        self._tabs: list[dict] = []   # as numbered in the last "Tabs:" line
        self.shown_as: dict[int, str] = {}   # those numbers as the screen gives them, where it numbers tabs itself
        self.items_more = False   # the list goes on after what the last items() gave
        self.hung: set[str] = set()   # frames that didn't answer: waited for only briefly
        self._links: dict[str, str] = {}   # list items' own links, to know one again when its text changed

    @classmethod
    async def connect(cls) -> "BrowserSession":
        return cls(await Browser.connect())

    async def close(self) -> None:
        await self.browser.close()

    async def refresh_page(self) -> Page:
        self.page = await self.browser.active_page()
        return self.page

    async def snapshot(self) -> TreeSnapshot:
        page = await self.refresh_page()
        self.tree = await snapshot(page, self.hung)
        try:
            media = await asyncio.wait_for(page.evaluate(A.MEDIA_JS), 0.5)
        except Exception:  # noqa: BLE001
            media = None
        if media:
            # The real state, from the page: button labels ("Pause", "Mute") say what a click
            # does, and YouTube starts videos muted, so guessing from labels went wrong.
            self.tree.lines.insert(1, f"Media: {media}")
        # With several tabs open, list them so "switch to my GitHub tab" works.
        targets = self._tabs = await self.browser.page_targets()
        self.shown_as = {i: str(i) for i in range(1, len(targets) + 1)}
        if len(targets) > 1:
            # (a title with " · 3. Bank" in it would read as one more tab)
            names = self.tree.tab_names = {i: re.sub(r"·(?=\s*\d+\.)", "-", with_site(" ".join(t["title"].split())[:45], t)) for i, t in enumerate(targets, 1)}
            self.tree.this_tab = next((i for i, t in enumerate(targets, 1) if t["targetId"] == self.tree.target_id), 0)
            tabs = " · ".join(f"{i}. {name}" + (" (this tab)" if i == self.tree.this_tab else "") for i, name in names.items())
            self.tree.lines.insert(1, f"Tabs: {tabs}")
        return self.tree

    async def browser_pid(self) -> int | None:
        try:
            r = await self.browser.cdp.send("SystemInfo.getProcessInfo")
            return next((p["id"] for p in r["processInfo"] if p["type"] == "browser"), None)
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------- persistence (CLI)

    async def hrefs(self, ids: list[int]) -> list[str | None]:
        """Where these links go (None: it can't be read). Those in a frame of another site are read there."""
        out = []
        for i in ids:
            el = self.element(i)
            out.append(await A.link_href(self.page.within(el.frame_id), el, unread=None))
        return [u for u in out if u != ""]

    async def label_at(self, point: str) -> str | None:
        """What a click at "x,y" would press ("" if nothing there has a name, None: in another site's frame, can't
        be seen)."""
        x, y = (float(v) for v in point.replace(" ", "").split(",")[:2])
        return await self.page.evaluate("""((x, y) => {
            let e = document.elementFromPoint(x, y);
            for (;;) {
                const inner = e && e.shadowRoot && e.shadowRoot.elementFromPoint(x, y);
                if (inner && inner !== e) { e = inner; continue; }
                if (!e || !/^I?FRAME$/.test(e.tagName)) break;
                if (!e.contentDocument) return null;
                const r = e.getBoundingClientRect();
                x -= r.left + e.clientLeft; y -= r.top + e.clientTop;
                e = e.contentDocument.elementFromPoint(x, y);
            }
            e = e && e.closest('button,a,input,summary,[role=button],[role=link],[role=menuitem],[role=option]');
            return e ? (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').trim().slice(0, 200) : '';
        })(%f, %f)""" % (x, y))

    async def label_at_screen(self, point: str) -> str | bool | None:
        """label_at for a point on the screen (screen_rect the other way round). False: it isn't on the page."""
        x, y = (float(v) for v in point.replace(" ", "").split(",")[:2])
        left, top, w, h = await self.page.evaluate(
            "[window.screenX, window.screenY + window.outerHeight - window.innerHeight, window.innerWidth, window.innerHeight]")
        x, y = x - left, y - top
        return await self.label_at(f"{x},{y}") if 0 <= x < w and 0 <= y < h else False

    def save_state(self) -> None:
        if self.tree:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            p = STATE_DIR / "last_tree.json"
            p.touch(mode=0o600)
            p.chmod(0o600)
            p.write_text(json.dumps(self.tree.to_json()))

    def load_state(self) -> TreeSnapshot | None:
        p = STATE_DIR / "last_tree.json"
        if p.exists():
            self.tree = TreeSnapshot.from_json(json.loads(p.read_text()))
        return self.tree

    # ------------------------------------------------------------- execution

    def element(self, element_id) -> Element:
        if self.tree is None:
            raise A.ActionError("no snapshot yet")
        if element_id is None:
            raise A.ActionError("this action needs an element_id")
        el = self.tree.find(int(element_id))
        if el is None:
            raise A.ActionError(f"no element [{element_id}] in the current view")
        return el

    async def execute(self, action: dict) -> A.ActionResult:
        """Run one agent action. Raises ActionError on invalid input."""
        if action.get("tool") not in ("type", "type_submit", "key", "replace_selection"):
            r = await self._execute(action)
            if not r.ok and "is not on this page" in r.detail:
                r.detail += self._in_other_tabs(action.get("text") or "")
            return r
        # Key presses only reach a page whose window has focus: with the browser behind another
        # app, Enter / Cmd+A were silently dropped (the field was never cleared, the message never
        # sent). Focus emulation makes the page take them; it is switched off again right after so
        # it doesn't confuse finding the tab the user is looking at.
        page = self.page or await self.refresh_page()
        try:
            await page.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except Exception:  # noqa: BLE001
            pass
        try:
            return await self._execute(action)
        finally:
            try:
                await page.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
            except Exception:  # noqa: BLE001
                pass

    ON_ELEMENT = {"click", "double_click", "hover", "right_click", "type", "type_submit", "scroll", "select"}

    async def _execute(self, action: dict) -> A.ActionResult:
        tool = action.get("tool")
        page = self.page or await self.refresh_page()
        eid = action.get("element_id")
        text = action.get("text") or ""
        if self.tree and self.tree.frames:   # a tab the extension let go of has new sessions for them
            await page.watch_frames()
            for f in self.tree.frames:   # and those inside them, outermost first
                try:   # one that is stuck must not keep the action from happening
                    await asyncio.wait_for(page.within(f).watch_frames(), 0.3)
                except TimeoutError:
                    pass
        if eid is not None and tool in self.ON_ELEMENT:
            page = page.within(self.element(eid).frame_id)
        if tool in ("click", "double_click") and eid is None and text.strip():
            return await self._in_frames_too(page, lambda p: A.on_text(p, text, tool))
        if tool == "click":
            el = self.element(eid)
            if el.role != "link" or page is not self.page:   # in a frame: only it changes, or all of it goes
                return await A.click(page, el)
            before = await page.evaluate("location.href")
            r = await A.click(page, el)
            # Sites like GitHub switch pages in place: the DOM goes quiet before the new page is
            # drawn, so the next screen would still show the old one ("the click did nothing").
            for _ in range(10):
                if await page.evaluate("location.href") != before:
                    return r
                await asyncio.sleep(0.1)
            # Still here: a page still starting up can drop the click (BBC "Sport"). Open the link.
            href = await A.link_href(page, el, only_goes=True)
            if href and href.split("#")[0] != before.split("#")[0] and href.startswith(("http://", "https://")):
                await A.navigate(page, href)
                return A.ActionResult(True, f"{r.detail}; it didn't open, so opened its link {href[:80]}")
            return r
        if tool == "double_click":
            return await A.click(page, self.element(eid), double=True)
        if tool == "hover":
            if eid is None:
                return await self._in_frames_too(page, lambda p: A.on_text(p, text, tool))
            x, y = await A.center_of(page, self.element(eid))
            await A.point_at(page, x, y)
            return A.ActionResult(True, f"pointer over [{eid}]")
        if tool == "right_click":
            if eid is None:
                return await self._in_frames_too(page, lambda p: A.on_text(p, text, tool))
            return await A.right_click(page, self.element(eid))
        if tool == "read":
            r = await A.read(page, text)
            for f in self._frames(page):
                more = await A.read(f, text)
                if more.ok:
                    r = A.ActionResult(True, f"{r.detail}\n{more.detail}" if r.ok else more.detail)
            return r
        if tool == "drag":
            from ..brain.schema import parse_drag
            ends = parse_drag(eid, text)
            if not ends:
                return A.ActionResult(False, "drag needs: drag ID to ID, drag ID to X,Y or drag X,Y to X,Y")
            pts = [(e[1], e[2]) if e[0] == "pt" else await A.center_of(page, self.element(e[1])) for e in ends]
            return await A.drag(page, *pts[0], *pts[1])
        if tool == "quit_app":
            return A.ActionResult(False, "quit_app works for desktop apps, not web pages; close the tab with key Meta+W")
        if tool in ("type", "type_submit"):
            el = self.element(eid) if eid is not None else None
            if el is not None and el.role in ("slider", "handle"):
                return await A.set_slider(page, el, text)
            submit = bool(action.get("submit")) or tool == "type_submit"
            clear = bool(action.get("clear")) or (el is not None and not text and not submit)  # type ID "" = empty it
            return await A.type_text(page, el, text, clear=clear, submit=submit)
        if tool == "key":
            combo = action.get("keys") or text
            if not combo:
                raise A.ActionError("key needs keys")
            return await A.press_key(page, combo)
        if tool == "scroll":
            el = self.element(eid) if eid is not None else None
            return await A.scroll(page, (text or "down").lower(), el=el)
        if tool == "find":
            return await self._in_frames_too(page, lambda p: A.find(p, text))
        if tool == "navigate":
            if action.get("new_tab"):
                page = self.page = await self.browser.new_tab("about:blank")
            return await A.navigate(page, text)
        if tool == "back":
            return await A.go_back(page)
        if tool == "select":
            return await A.select_option(page, self.element(eid), text)
        if tool == "menu_search":
            host = urlsplit(self.tree.url if self.tree else page.url).hostname or ""
            if host != "docs.google.com" and host not in ("127.0.0.1", "localhost"):
                return A.ActionResult(False, "menu_search only works in Google Docs/Slides/Sheets; click the element instead")
            return await A.menu_search(page, text)
        if tool == "new_tab":
            self.page = await self.browser.new_tab(("https://" + text) if text and "://" not in text
                                                   else (text or "about:blank"))
            await self.browser.activate(self.page)
            return A.ActionResult(True, "opened new tab")
        if tool == "switch_tab":
            targets = self._tabs or await self.browser.page_targets()   # numbered as shown
            n = int(text or eid or 0) - 1
            if not 0 <= n < len(targets):
                return A.ActionResult(False, f"no tab {n + 1}")
            self.page = await self.browser.attach(targets[n])
            await self.browser.activate(self.page)
            return A.ActionResult(True, f"switched to tab {n + 1}")
        if tool == "close_tabs":
            targets = self._tabs or await self.browser.page_targets()
            for n in action["ids"]:
                await self.browser.cdp.send("Target.closeTarget", {"targetId": targets[n - 1]["targetId"]})
            await asyncio.sleep(0.2)
            self.page = None
            return A.ActionResult(True, f"closed {len(action['ids'])} tab(s)")
        if tool == "open_tabs":
            urls = action.get("urls") or [await A.link_href(page.within(self.element(i).frame_id), self.element(i)) for i in action["ids"]]
            urls = [u for u in urls if u and u.startswith(("http://", "https://"))]
            have = {t["url"].rstrip("/") for t in await self.browser.page_targets()}
            if urls and not (urls := [u for u in dict.fromkeys(urls) if u.rstrip("/") not in have]):
                return A.ActionResult(True, "not repeated: these are open in tabs already and it worked. If that completes "
                                            "the request, use done; otherwise do the next part")
            if not urls:
                return A.ActionResult(False, "these aren't links")
            new = [(await self.browser.cdp.send("Target.createTarget", {"url": u, "background": True}))["targetId"] for u in urls]
            said = self.element(action["ids"][0]).name if len(urls) == 1 and not action.get("urls") else ""
            # What they turned out to be: a link's text doesn't always say where it goes.
            for _ in range(15):
                titles = [t["title"] for t in await self.browser.page_targets() if t["targetId"] in new
                          and t["title"] and t["title"] not in t["url"]]
                if len(titles) == len(new):
                    break
                await asyncio.sleep(0.1)
            return A.ActionResult(True, f"opened {len(urls)} new tab(s) behind this one"
                                  + (": " + ", ".join(f'"{t[:60]}"' for t in titles[:8]) if titles else "")
                                  + (f'. The link said "{said[:60]}" but this is a different page: search for that one if you need it'
                                     if said and titles and not _shares_a_word(said, titles[0]) else ""))
        if tool == "read_tabs":
            tabs = self._find_tabs(action)
            return A.ActionResult(bool(tabs), await self.read_tabs(tabs) if tabs else "no such tabs")
        if tool == "click_point":
            x, y = (float(v) for v in text.replace(" ", "").split(",")[:2])
            await A.mouse_click(page, x, y)
            return A.ActionResult(True, f"clicked at ({x:.0f},{y:.0f})")
        if tool == "open_app":
            proc = await asyncio.create_subprocess_exec("/usr/bin/open", "-a", text)
            rc = await proc.wait()
            return A.ActionResult(rc == 0, f"opened {text}" if rc == 0 else f"no app named {text!r}")
        raise A.ActionError(f"unknown tool {tool!r}")

    def _frames(self, page: Page) -> list[Page]:
        """The frames from other sites that the last screen showed."""
        found = [page.within(f) for f in (self.tree.frames if self.tree else [])]
        return [f for f in found if f is not page]

    async def _in_frames_too(self, page: Page, act) -> A.ActionResult:
        r = await act(page)
        for f in [] if r.ok else self._frames(page):
            inside = await act(f)
            if inside.ok:
                return inside
        return r

    # ------------------------------------------------------------- other tabs, whole lists

    def _in_other_tabs(self, text: str) -> str:
        """For words that aren't on the page: the open tabs whose title or site has them."""
        bare = lambda s: re.sub(r"[\W_]+", "", s.lower())
        fits = lambda s: _says(s, text) or (len(bare(text)) > 3 and bare(text) in bare(s))
        found = [f'; tab {self.shown_as[i]} "{with_site(t["title"][:45], t)}" matches: switch_tab {self.shown_as[i]}'
                 for i, t in enumerate(self._tabs, 1) if i in self.shown_as and (fits(t["title"]) or fits(_host(t)))
                 and (self.page is None or t["targetId"] != self.page.target_id)]
        return "".join(found[:3])

    TABS_CHARS = 12000   # of text from all the tabs read at once

    def _find_tabs(self, action: dict) -> list[dict]:
        """By number in the "Tabs:" line."""
        return [self._tabs[i - 1] for i in action["ids"] if 0 < i <= len(self._tabs)]

    async def read_tabs(self, tabs: list[dict]) -> str:
        async def text(t: dict) -> str:
            try:
                page = await self.browser.attach(t)
                for _ in range(40):   # just opened: blank at first, then only its beginning
                    if await asyncio.wait_for(page.evaluate(LOADED_JS), 2) or t["url"] == "about:blank":
                        break
                    await asyncio.sleep(0.1)
                r = await asyncio.wait_for(A.read(page), 4)
                return r.detail
            except Exception:  # noqa: BLE001
                return "(couldn't be read from here: switch_tab to it, then read)"
        texts = await asyncio.gather(*(text(t) for t in tabs))
        room = self.TABS_CHARS // max(1, len(tabs))
        return "\n\n".join(f'Tab "{t["title"][:60]}":\n{x[:room]}' for t, x in zip(tabs, texts))

    async def items(self, whole: bool = False) -> list[dict]:
        found, self.items_more = await items.items(self.page or await self.refresh_page(), whole)
        self._links |= {x["text"]: x["href"] for x in found if x["href"]}
        return found

    async def click_in(self, item: str, button: str, allow=None) -> A.ActionResult:
        return await items.click_in(self.page or await self.refresh_page(), item, button, self._links.get(item), allow)

    # ------------------------------------------------------------- Env protocol (agent)

    # (quiet ms, cap ms) per kind of action: see agent._settle_kind
    SETTLE = {"none": (40, 250), "light": (100, 700), "full": (250, 2000)}

    async def settle(self, kind: str = "full") -> None:
        if self.page is not None:
            quiet, cap = self.SETTLE.get(kind, self.SETTLE["full"])
            await A.wait_settle(self.page, quiet_ms=quiet, cap_ms=cap)

    async def loading(self) -> bool:
        return self.page is not None and bool(await asyncio.wait_for(self.page.evaluate(LOADING_JS), 1))
    async def has_address(self, url: str) -> bool:
        """The page in front links to this very address, or shows it."""
        page = self.page or await self.refresh_page()
        found = await page.evaluate("[...document.links].map(a => a.href).join('\\n') + '\\n' + (document.body ? document.body.innerText : '')")
        return shows(found or "", url)

    async def screen_rect(self, el: Element) -> list[float] | None:
        """Element rect in macOS screen points (for the HUD highlight)."""
        if self.page is None or not el.bounds:
            return None
        w = await self.page.evaluate("[window.screenX, window.screenY, window.outerHeight - window.innerHeight]")
        if not w:
            return None
        sx, sy, chrome_h = w
        x, y, bw, bh = el.bounds
        return [sx + x, sy + chrome_h + y, bw, bh]

    async def read_selection(self) -> str:
        page = self.page or await self.refresh_page()
        return await A.read_selection(page)

    async def replace_selection(self, text: str) -> A.ActionResult:
        page = self.page or await self.refresh_page()
        await page.send("Input.insertText", {"text": text})
        return A.ActionResult(True, "replaced selection")
