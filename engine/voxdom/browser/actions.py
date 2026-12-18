"""Browser actions executed through CDP.

All input goes through Chrome's real input pipeline (Input.* domain), so
pages see trusted events and frameworks like React register typed text.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from .cdp import CDPError, Page
from .tree import Element


class ActionError(RuntimeError):
    pass


class StaleElement(ActionError):
    pass


@dataclass
class ActionResult:
    ok: bool
    detail: str = ""


# --------------------------------------------------------------------------- keys

MODIFIERS = {"alt": 1, "option": 1, "opt": 1, "ctrl": 2, "control": 2,
             "meta": 4, "cmd": 4, "command": 4, "shift": 8}

SPECIAL = {
    "enter": ("Enter", "Enter", 13, "\r"), "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, None), "escape": ("Escape", "Escape", 27, None),
    "esc": ("Escape", "Escape", 27, None), "backspace": ("Backspace", "Backspace", 8, None),
    "delete": ("Delete", "Delete", 46, None), "space": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, None), "up": ("ArrowUp", "ArrowUp", 38, None),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, None), "down": ("ArrowDown", "ArrowDown", 40, None),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, None), "left": ("ArrowLeft", "ArrowLeft", 37, None),
    "arrowright": ("ArrowRight", "ArrowRight", 39, None), "right": ("ArrowRight", "ArrowRight", 39, None),
    "home": ("Home", "Home", 36, None), "end": ("End", "End", 35, None),
    "pageup": ("PageUp", "PageUp", 33, None), "pagedown": ("PageDown", "PageDown", 34, None),
    "/": ("/", "Slash", 191, "/"), ".": (".", "Period", 190, "."), ",": (",", "Comma", 188, ","),
    "-": ("-", "Minus", 189, "-"), "=": ("=", "Equal", 187, "="), ";": (";", "Semicolon", 186, ";"),
    "[": ("[", "BracketLeft", 219, "["), "]": ("]", "BracketRight", 221, "]"),
    "'": ("'", "Quote", 222, "'"), "\\": ("\\", "Backslash", 220, "\\"), "`": ("`", "Backquote", 192, "`"),
}
for i in range(1, 13):
    SPECIAL[f"f{i}"] = (f"F{i}", f"F{i}", 111 + i, None)

# macOS editing shortcuts must be sent as editor commands or Chrome ignores them.
MAC_COMMANDS = {
    (4, "a"): "selectAll", (4, "c"): "copy", (4, "x"): "cut", (4, "v"): "paste",
    (4, "z"): "undo", (12, "z"): "redo", (0, "backspace"): "deleteBackward",
    (4, "backspace"): "deleteToBeginningOfLine", (1, "backspace"): "deleteWordBackward",
    (0, "delete"): "deleteForward",
}


def parse_combo(combo: str) -> tuple[int, str]:
    parts = [p.strip() for p in combo.replace(" ", "").split("+")]
    if combo.endswith("++"):  # literal plus
        parts = parts[:-2] + ["+"]
    mods, key = 0, parts[-1]
    for p in parts[:-1]:
        m = MODIFIERS.get(p.lower())
        if m is None:
            raise ActionError(f"unknown modifier {p!r} in {combo!r}")
        mods |= m
    return mods, key


def key_event_params(mods: int, key: str) -> dict:
    lk = key.lower()
    if lk in SPECIAL:
        k, code, vk, text = SPECIAL[lk]
    elif len(key) == 1 and key.isalpha():
        k = key.upper() if mods & 8 else key.lower()
        code, vk, text = f"Key{key.upper()}", ord(key.upper()), k
    elif len(key) == 1 and key.isdigit():
        k, code, vk, text = key, f"Digit{key}", ord(key), key
    else:
        raise ActionError(f"unknown key {key!r}")
    if mods & (1 | 2 | 4):  # with Alt/Ctrl/Cmd nothing is typed
        text = None
    p = {"modifiers": mods, "key": k, "code": code, "windowsVirtualKeyCode": vk,
         "nativeVirtualKeyCode": vk}
    if text:
        p["text"] = text
        p["unmodifiedText"] = text
    cmd = MAC_COMMANDS.get((mods, lk))
    if cmd:
        p["commands"] = [cmd]
    return p


async def press_key(page: Page, combo: str) -> ActionResult:
    mods, key = parse_combo(combo)
    p = key_event_params(mods, key)
    down = dict(p, type="keyDown" if "text" in p else "rawKeyDown")
    await page.send("Input.dispatchKeyEvent", down)
    up = {k: v for k, v in p.items() if k not in ("text", "unmodifiedText", "commands")}
    await page.send("Input.dispatchKeyEvent", dict(up, type="keyUp"))
    return ActionResult(True, f"pressed {combo}")


# --------------------------------------------------------------------------- elements

async def _object_id(page: Page, el: Element) -> str:
    try:
        r = await page.send("DOM.resolveNode", {"backendNodeId": el.backend_id})
    except CDPError as e:
        raise StaleElement(f"element [{el.id}] is gone from the page") from e
    return r["object"]["objectId"]


async def _center(page: Page, el: Element) -> tuple[float, float]:
    try:
        await page.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": el.backend_id})
    except CDPError:
        pass
    try:
        r = await page.send("DOM.getContentQuads", {"backendNodeId": el.backend_id})
    except CDPError as e:
        raise StaleElement(f"element [{el.id}] has no layout") from e
    quads = [q for q in r.get("quads", []) if _quad_area(q) > 1]
    if not quads:
        raise ActionError(f"element [{el.id}] is not visible")
    q = max(quads, key=_quad_area)
    return sum(q[0::2]) / 4, sum(q[1::2]) / 4


def _quad_area(q: list[float]) -> float:
    xs, ys = q[0::2], q[1::2]
    return (max(xs) - min(xs)) * (max(ys) - min(ys))


async def _hit_ok(page: Page, obj: str, x: float, y: float) -> bool:
    """Is the element (or its descendant) the topmost thing at (x, y)?"""
    try:
        r = await page.send("Runtime.callFunctionOn", {
            "objectId": obj, "returnByValue": True, "arguments": [{"value": x}, {"value": y}],
            "functionDeclaration": """function(x, y) {
                // Translate main-frame coordinates into this frame's viewport.
                let w = window;
                try {
                    while (w !== w.top) {
                        const fe = w.frameElement, r = fe.getBoundingClientRect();
                        x -= r.left + fe.clientLeft; y -= r.top + fe.clientTop; w = w.parent;
                    }
                } catch (err) { return true; }  // cross-origin frame: trust the quads
                const e = document.elementFromPoint(x, y);
                if (!e) return false;
                const host = this.nodeType === 1 ? this : this.parentElement;
                return host === e || host.contains(e) || e.contains(host) && e.getRootNode() !== document;
            }"""})
        return bool(r.get("result", {}).get("value"))
    except CDPError:
        return True


async def mouse_click(page: Page, x: float, y: float, clicks: int = 1) -> None:
    await page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    for n in range(1, clicks + 1):
        base = {"x": x, "y": y, "button": "left", "clickCount": n}
        await page.send("Input.dispatchMouseEvent", dict(base, type="mousePressed"))
        await page.send("Input.dispatchMouseEvent", dict(base, type="mouseReleased"))


async def click(page: Page, el: Element, double: bool = False) -> ActionResult:
    obj = await _object_id(page, el)
    center: tuple[float, float] | None
    try:
        center = await _center(page, el)
    except StaleElement:
        raise
    except ActionError:
        center = None
    if center is not None and await _hit_ok(page, obj, *center):
        x, y = center
        await mouse_click(page, x, y, 2 if double else 1)
        return ActionResult(True, f"clicked [{el.id}] at ({x:.0f},{y:.0f})")
    # Covered or zero-size: fall back to a DOM click.
    await page.send("Runtime.callFunctionOn", {
        "objectId": obj, "functionDeclaration": "function(){ this.click(); }"})
    return ActionResult(True, f"clicked [{el.id}] via DOM (element covered or hidden)")


MEDIA_JS = """(() => {
    const out = [];
    for (const m of document.querySelectorAll("video, audio")) {
        const r = m.getBoundingClientRect();
        if (m.tagName === "VIDEO" && (r.width < 120 || r.height < 70)) continue;   // previews, ads
        if (m.tagName === "AUDIO" && m.paused) continue;
        let s = (m.tagName === "VIDEO" ? "video " : "audio ") + (m.paused ? "paused" : "playing");
        s += m.muted || m.volume === 0 ? ", muted" : ", sound on";
        if (m.playbackRate !== 1) s += ", speed " + m.playbackRate + "x";
        const tracks = [...(m.textTracks || [])].filter(t => t.mode === "showing");
        if (tracks.length) s += ", captions on";
        out.push(s);
        if (out.length >= 2) break;
    }
    return out.join("; ");
})()"""


async def link_href(page: Page, el: Element) -> str:
    """The address a link element points to ("" if it isn't a link)."""
    try:
        obj = await _object_id(page, el)
        r = await page.send("Runtime.callFunctionOn", {
            "objectId": obj, "returnByValue": True,
            "functionDeclaration": "function(){ const a = this.closest('a'); return a ? a.href : ''; }"})
        return (r.get("result") or {}).get("value") or ""
    except Exception:  # noqa: BLE001
        return ""


async def focus(page: Page, el: Element) -> None:
    try:
        await page.send("DOM.focus", {"backendNodeId": el.backend_id})
    except CDPError:
        await click(page, el)


FIELD_JS = """function() {
    const multi = this.tagName === 'TEXTAREA' || this.isContentEditable;
    const v = ('value' in this && this.tagName !== 'BUTTON') ? this.value : (this.innerText || '');
    const a = document.activeElement;
    return {value: (v || '').slice(0, 20000), multi: !!multi, focused: a === this || this.contains(a)};
}"""

# Put the caret after the existing text (DOM focus puts it at the start of a contenteditable).
CARET_END_JS = """function() {
    if ('selectionStart' in this && typeof this.value === 'string') {
        this.selectionStart = this.selectionEnd = this.value.length; return;
    }
    const r = document.createRange(); r.selectNodeContents(this); r.collapse(false);
    const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
}"""


def already_has(current: str, text: str) -> bool:
    """The field already holds this text (typed before, or a previous attempt that did work)."""
    t = " ".join(text.split()).lower()
    c = " ".join(current.split()).lower()
    return len(t) >= 8 and len(c) < 20000 and t[:60] in c


async def _field(page: Page, el: Element) -> dict:
    try:
        obj = await _object_id(page, el)
        r = await page.send("Runtime.callFunctionOn", {"objectId": obj, "returnByValue": True,
                                                       "functionDeclaration": FIELD_JS})
        return r.get("result", {}).get("value") or {}
    except (CDPError, StaleElement):
        return {}


async def type_text(page: Page, el: Element | None, text: str, clear: bool = False,
                    submit: bool = False) -> ActionResult:
    note = ""
    if el is not None:
        if el.sensitive:
            raise ActionError("refusing to type into a password/payment field")
        # Look at what is already in the field: typing used to add to it blindly
        # ("transcription modelgithub.com", the same message twice).
        f = await _field(page, el) if text else {}
        cur = (f.get("value") or "").strip()
        if cur and not clear and already_has(cur, text):
            await focus(page, el)
            if submit:
                await press_key(page, "Enter")
                return ActionResult(True, "the text was already in the field, so it was not typed again; pressed Enter"
                                    + await _after_submit(page, el))
            return ActionResult(True, "not typed: the field already contains this text")
        await focus(page, el)
        if cur and not clear:
            if not f.get("multi"):
                clear = True  # a one-line field: the new text replaces the old
                note = f' (replaced "{_clip_s(cur, 40)}")'
            else:
                if not f.get("focused"):
                    try:
                        obj = await _object_id(page, el)
                        await page.send("Runtime.callFunctionOn", {"objectId": obj, "functionDeclaration": CARET_END_JS})
                    except (CDPError, StaleElement):
                        pass
                note = f' after the text already there ("{_clip_s(cur, 40)}")'
    if clear:
        await press_key(page, "Meta+A")
        await press_key(page, "Backspace")
    if text:
        await page.send("Input.insertText", {"text": text})
    if submit:
        await press_key(page, "Enter")
        note += " and pressed Enter" + (await _after_submit(page, el) if el is not None else "")
    if clear and not text and not submit:
        return ActionResult(True, "cleared the field" + (f" [{el.id}]" if el else ""))
    detail = f"typed {len(text)} chars" + (f" into [{el.id}]" if el else "") + note
    if el is not None:
        try:
            obj = await _object_id(page, el)
            r = await page.send("Runtime.callFunctionOn", {
                "objectId": obj, "returnByValue": True,
                "functionDeclaration": "function(){ return ('value' in this ? this.value : this.innerText || '').slice(0, 200); }"})
            val = r.get("result", {}).get("value", "")
            if text and text[:20] not in (val or "") and not submit:
                return ActionResult(True, detail + " (field value not confirmed; app may use a custom editor)")
        except (CDPError, StaleElement):
            pass
    return ActionResult(True, detail)


async def _after_submit(page: Page, el: Element) -> str:
    """Say whether Enter sent it: chat and message boxes empty themselves when they send."""
    await asyncio.sleep(0.25)
    f = await _field(page, el)
    if "value" not in f:
        return ""
    return "; the field is empty now (sent)" if not f["value"].strip() else "; the text is still in the field"


def _clip_s(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


async def select_option(page: Page, el: Element, option: str) -> ActionResult:
    obj = await _object_id(page, el)
    r = await page.send("Runtime.callFunctionOn", {
        "objectId": obj, "returnByValue": True, "arguments": [{"value": option}],
        "functionDeclaration": """function(want) {
            if (this.tagName !== 'SELECT') return 'not-select';
            const w = want.trim().toLowerCase();
            const opts = [...this.options];
            const o = opts.find(o => o.text.trim().toLowerCase() === w)
                   || opts.find(o => o.text.toLowerCase().includes(w));
            if (!o) return 'no-match';
            this.value = o.value;
            this.dispatchEvent(new Event('input', {bubbles: true}));
            this.dispatchEvent(new Event('change', {bubbles: true}));
            return 'ok:' + o.text;
        }"""})
    v = r.get("result", {}).get("value")
    if v == "not-select":
        # Custom dropdown: open it; the agent picks the option on the next step.
        await click(page, el)
        return ActionResult(True, f"opened dropdown [{el.id}]; choose the option next")
    if v == "no-match":
        return ActionResult(False, f"no option matching {option!r} in [{el.id}]")
    return ActionResult(True, f"selected {v[3:]!r} in [{el.id}]")


async def scroll(page: Page, direction: str = "down", amount: float = 0.8,
                 el: Element | None = None) -> ActionResult:
    m = await page.send("Page.getLayoutMetrics")
    vp = m["cssVisualViewport"]
    if el is not None and el.bounds:
        x, y = el.bounds[0] + el.bounds[2] / 2, el.bounds[1] + el.bounds[3] / 2
    else:
        x, y = vp["clientWidth"] / 2, vp["clientHeight"] / 2
    dy = vp["clientHeight"] * amount
    dx = 0.0
    if direction == "up":
        dy = -dy
    elif direction in ("left", "right"):
        dx, dy = (vp["clientWidth"] * amount) * (1 if direction == "right" else -1), 0.0
    # Scroll the scrollable area under the point directly: instant, no animation to wait for.
    try:
        moved = await page.evaluate(SCROLL_JS % (x, y, dx, dy))
    except CDPError:
        moved = False
    if not moved:
        # Canvas apps and custom scrollers only react to real wheel events.
        await page.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y,
                                                     "deltaX": dx, "deltaY": dy})
        await asyncio.sleep(0.15)
    return ActionResult(True, f"scrolled {direction}")


SCROLL_JS = """(() => {
    const [x, y, dx, dy] = [%f, %f, %f, %f];
    const scrollable = e => {
        if (!(e instanceof Element)) return false;
        if (e === document.scrollingElement) return true;
        const s = getComputedStyle(e);
        return (dy && /(auto|scroll|overlay)/.test(s.overflowY) && e.scrollHeight > e.clientHeight + 1)
            || (dx && /(auto|scroll|overlay)/.test(s.overflowX) && e.scrollWidth > e.clientWidth + 1);
    };
    let e = document.elementFromPoint(x, y);
    while (e && !scrollable(e)) e = e.parentElement || (e.getRootNode && e.getRootNode().host) || null;
    const t = e || document.scrollingElement || document.documentElement;
    const [bx, by] = [t.scrollLeft, t.scrollTop];
    t.scrollBy({left: dx, top: dy, behavior: "instant"});
    return t.scrollLeft !== bx || t.scrollTop !== by;
})()"""


async def find(page: Page, query: str) -> ActionResult:
    """Jump to text anywhere on the page (also off screen) and center it."""
    if not query.strip():
        return ActionResult(False, "find needs the text to look for")
    try:
        r = await page.evaluate(FIND_JS % json.dumps(query))
    except CDPError as e:
        return ActionResult(False, f"find failed: {e}")
    if not r or not r.get("found"):
        return ActionResult(False, f"{query!r} is not on this page")
    more = f" ({r['matches']} matches; showing the closest)" if r.get("matches", 1) > 1 else ""
    return ActionResult(True, f"found {r['text']!r} and scrolled to it{more}")


async def center_of(page: Page, el: Element) -> tuple[float, float]:
    c = await _center(page, el)
    if c is None:
        raise ActionError(f"[{el.id}] has no position")
    return c


async def right_click(page: Page, el: Element) -> ActionResult:
    x, y = await center_of(page, el)
    await right_click_at(page, x, y)
    return ActionResult(True, f"right-clicked [{el.id}]")


async def right_click_at(page: Page, x: float, y: float) -> ActionResult:
    await page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    for kind in ("mousePressed", "mouseReleased"):
        await page.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "right", "clickCount": 1})
    return ActionResult(True, f"right-clicked at ({x:.0f},{y:.0f})")


async def drag(page: Page, x1: float, y1: float, x2: float, y2: float, steps: int = 12) -> ActionResult:
    send = page.send
    await send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x1, "y": y1})
    await send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x1, "y": y1, "button": "left",
                                            "buttons": 1, "clickCount": 1})
    for i in range(1, steps + 1):
        f = i / steps
        await send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x1 + (x2 - x1) * f,
                                                "y": y1 + (y2 - y1) * f, "button": "left", "buttons": 1})
        await asyncio.sleep(0.01)
    await send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x2, "y": y2, "button": "left",
                                            "buttons": 0, "clickCount": 1})
    return ActionResult(True, f"dragged from ({x1:.0f},{y1:.0f}) to ({x2:.0f},{y2:.0f})")


READ_JS = r"""((q) => {
    const root = document.querySelector("article") || document.querySelector("main, [role=main]") || document.body;
    let t = (root.innerText || "").replace(/[ \t]+/g, " ").replace(/\n\s*\n+/g, "\n").trim();
    if (root !== document.body && t.length < 400) t = document.body.innerText.trim();
    if (q) { const i = t.toLowerCase().indexOf(q.toLowerCase()); if (i >= 0) t = "…" + t.slice(Math.max(0, i - 200)); }
    return t.slice(0, 60000);
})(%s)"""


async def read(page: Page, query: str = "") -> ActionResult:
    """The page's full text (main content first), not limited to what is on screen."""
    try:
        text = await page.evaluate(READ_JS % json.dumps(query or ""))
    except CDPError as e:
        return ActionResult(False, f"read failed: {e}")
    if not text:
        return ActionResult(False, "no readable text here (it may be an image or canvas: use look)")
    return ActionResult(True, text)


async def click_text(page: Page, query: str, double: bool = False) -> ActionResult:
    """Click the thing showing this text (for items the screen lists without an ID)."""
    try:
        r = await page.evaluate(FIND_JS % json.dumps(query))
    except CDPError as e:
        return ActionResult(False, f"click failed: {e}")
    if not r or not r.get("found"):
        return ActionResult(False, f"{query!r} is not on this page")
    await mouse_click(page, r["x"], r["y"], clicks=2 if double else 1)
    return ActionResult(True, f"clicked {r['text']!r}")


FIND_JS = """((q) => {
    const norm = s => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
    const Q = norm(q);
    const esc = Q.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&");
    const word = new RegExp("(^|[^a-z0-9])" + esc + "($|[^a-z0-9])");
    let best = null, bestScore = 0, matches = 0;
    const consider = (el, text) => {
        const t = norm(text);
        if (!t.includes(Q)) return;
        matches++;
        // "find History" means the History heading, not the 30 other places the word appears.
        const kind = el.closest("h1,h2,h3,h4,h5,h6,[role=heading]") ? 2
                   : el.closest("a,button,[role=button],[role=tab],summary,label") ? 1 : 0;
        const score = (t === Q ? 3 : word.test(t) ? 2 : 1) * 3 + kind;
        if (score > bestScore) { best = el; bestScore = score; }
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const el = n.parentElement;
        if (el && el.getClientRects().length) consider(el, n.textContent);
    }
    for (const el of document.querySelectorAll("[aria-label],[title],[placeholder]")) {
        if (el.getClientRects().length) consider(el, el.getAttribute("aria-label") || el.title || el.placeholder);
    }
    if (!best) return {found: false};
    best.scrollIntoView({block: "center", inline: "nearest", behavior: "instant"});
    const r = best.getBoundingClientRect();
    return {found: true, matches, x: r.left + r.width / 2, y: r.top + r.height / 2, text: norm(best.innerText || best.textContent || best.getAttribute("aria-label")).slice(0, 80)};
})(%s)"""


async def navigate(page: Page, url: str) -> ActionResult:
    if "://" not in url:
        url = "https://" + url
    if not url.startswith(("http://", "https://")):
        raise ActionError("only http(s) URLs are allowed")
    await page.send("Page.enable")
    waiter = asyncio.ensure_future(page.cdp.wait_for_event(
        "Page.loadEventFired", lambda _p, sid: sid == page.session_id, timeout=10))
    r = await page.send("Page.navigate", {"url": url})
    if r.get("errorText"):
        waiter.cancel()
        return ActionResult(False, f"navigation failed: {r['errorText']}")
    try:
        await waiter
    except asyncio.TimeoutError:
        pass
    return ActionResult(True, f"opened {url}")


async def go_back(page: Page) -> ActionResult:
    h = await page.send("Page.getNavigationHistory")
    i = h["currentIndex"]
    if i <= 0:
        return ActionResult(False, "no previous page")
    await page.send("Page.navigateToHistoryEntry", {"entryId": h["entries"][i - 1]["id"]})
    await asyncio.sleep(0.5)
    return ActionResult(True, "went back")


async def menu_search(page: Page, command: str) -> ActionResult:
    """Google Docs/Slides/Sheets 'Search the menus' (Option+/)."""
    await press_key(page, "Alt+/")
    await asyncio.sleep(0.35)
    await page.send("Input.insertText", {"text": command})
    await asyncio.sleep(0.7)
    await press_key(page, "Enter")
    return ActionResult(True, f"ran menu command {command!r}")


async def read_selection(page: Page) -> str:
    return await page.evaluate("""(() => {
        const a = document.activeElement;
        if (a && 'selectionStart' in a && a.selectionStart !== a.selectionEnd)
            return a.value.slice(a.selectionStart, a.selectionEnd);
        return String(window.getSelection() || '');
    })()""") or ""


SETTLE_JS = """new Promise(resolve => {
    let timer; const quiet = %d, cap = %d;
    const done = (why) => { obs.disconnect(); clearTimeout(timer); clearTimeout(capT); resolve(why); };
    const obs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(() => done('quiet'), quiet); });
    obs.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
    timer = setTimeout(() => done('quiet'), quiet);
    const capT = setTimeout(() => done('cap'), cap);
})"""


async def wait_settle(page: Page, quiet_ms: int = 250, cap_ms: int = 2000) -> str:
    """Wait until the DOM stops changing (or a navigation finishes)."""
    for _ in range(3):
        try:
            return await asyncio.wait_for(
                page.evaluate(SETTLE_JS % (quiet_ms, cap_ms), await_promise=True), cap_ms / 1000 + 1)
        except (CDPError, asyncio.TimeoutError):
            # Context destroyed by a navigation: give the new page a moment and retry.
            await asyncio.sleep(0.4)
    return "timeout"
