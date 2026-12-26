"""Browser actions executed through CDP.

All input goes through Chrome's real input pipeline (Input.* domain), so
pages see trusted events and frameworks like React register typed text.
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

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
    # No nativeVirtualKeyCode: with it, a key the page has no use for (Escape, arrows) went on to the
    # Mac menu bar, which took it for its first item and opened "About" in this tab.
    p = {"modifiers": mods, "key": k, "code": code, "windowsVirtualKeyCode": vk}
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


# The page's document and everything inside it with a document of its own: web components and frames of this site.
DEEP_JS = """
const innerOf = e => { if (e.shadowRoot) return e.shadowRoot; if (e.tagName !== "IFRAME") return null;
    try { return e.contentDocument && e.contentDocument.body ? e.contentDocument : null; } catch (_) { return null; } };
const rootsIn = from => { const all = [from];
    for (const r of all) for (const e of r.querySelectorAll("*")) { const i = innerOf(e); if (i) all.push(i); }
    return all; };
const deepAll = sel => rootsIn(document).flatMap(r => [...r.querySelectorAll(sel)]);
const placeOf = e => { const r = e.getBoundingClientRect(); let x = r.left, y = r.top, w = e.ownerDocument.defaultView;
    for (; w && w !== window && w.frameElement; w = w.parent) { const f = w.frameElement, b = f.getBoundingClientRect(); x += b.left + f.clientLeft; y += b.top + f.clientTop; }
    return {x: x + r.width / 2, y: y + r.height / 2}; };
"""


STILL_JS = """async function() {
    const el = this.nodeType === 1 ? this : this.parentElement, end = performance.now() + 600;
    const at = () => { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].join(); };
    for (let was = at(), now; performance.now() < end; was = now) {
        await new Promise(r => setTimeout(r, 20));
        if ((now = at()) === was) return;
    }
}"""


async def center_of(page: Page, el: Element) -> tuple[float, float]:
    try:
        await page.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": el.backend_id})
        # A menu that is still opening, a page still scrolling: the click would hit what comes next.
        await page.send("Runtime.callFunctionOn", {"objectId": await _object_id(page, el), "awaitPromise": True,
                                                   "functionDeclaration": STILL_JS}, timeout=2)
    except (CDPError, asyncio.TimeoutError):
        pass
    try:
        r = await page.send("DOM.getContentQuads", {"backendNodeId": el.backend_id})
    except CDPError as e:
        raise StaleElement(f"element [{el.id}] has no layout") from e
    quads = [q for q in r.get("quads", []) if _quad_area(q) > 1]
    if not quads:
        raise ActionError(f"element [{el.id}] is not visible")
    q = max(quads, key=_quad_area)
    x, y = await page.corner()
    return x + sum(q[0::2]) / 4, y + sum(q[1::2]) / 4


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
                const host = this.nodeType === 1 ? this : this.parentElement;
                const e = host.getRootNode().elementFromPoint(x, y);   // its web component's, if it's in one
                if (!e) return false;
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


OPENED_JS = """(async () => {
    const end = new Promise(r => setTimeout(r, 900));
    await new Promise(r => setTimeout(r, 300));   // menus wait a little, in case the pointer is only passing
    const moving = document.getAnimations().filter(a => a.playState === "running" && a.effect && a.effect.getComputedTiming().endTime < 2000);
    await Promise.race([end, Promise.allSettled(moving.map(a => a.finished))]);
})()"""


async def point_at(page: Page, x: float, y: float) -> None:
    """Rest the pointer there, and give what opens under it the time to."""
    if not await page.evaluate("window.__voxdomPointed || !(window.__voxdomPointed = true)"):
        # Some menus only open for a pointer that comes from somewhere, not for one that is suddenly there.
        for away in (60, 30):
            await page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y + away})
            await asyncio.sleep(0.03)
    await page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    try:
        await page.evaluate(OPENED_JS, await_promise=True)
    except CDPError:
        pass


async def click(page: Page, el: Element, double: bool = False) -> ActionResult:
    obj = await _object_id(page, el)
    center: tuple[float, float] | None
    try:
        center = await center_of(page, el)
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


async def link_href(page: Page, el: Element, only_goes: bool = False, unread: str | None = "") -> str | None:
    """The address a link element points to ("" if it isn't a link). `only_goes`: nor if it does something else
    than open that in this tab, as one that opens a menu does, or one in a frame."""
    try:
        obj = await _object_id(page, el)
        r = await page.send("Runtime.callFunctionOn", {
            "objectId": obj, "returnByValue": True, "arguments": [{"value": only_goes}],
            "functionDeclaration": """function(only) { const a = this.closest("a");
                return a && !(only && (window !== window.top || a.matches("[aria-haspopup]:not([aria-haspopup=false]),[aria-expanded],[role=button]"))) ? a.href : ""; }"""})
        return (r.get("result") or {}).get("value") or ""
    except Exception:  # noqa: BLE001
        return unread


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


# Why typing would do nothing, asked once the element has focus. "" if what has focus takes text: that may be
# another element (a search button that puts the cursor in its field) or a frame or canvas editor of its own.
NO_TEXT_JS = """function() {
    const el = this.nodeType === 1 ? this : this.parentElement;
    if (el.matches(":disabled")) return "is disabled";
    if (el.readOnly) return "is read-only";
    let a = document.activeElement;
    while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
    if (!a) return "doesn't take text";
    const keys = /^(button|submit|reset|image|checkbox|radio|file|color|range)$/;
    const takes = a.isContentEditable || document.designMode === "on" || a.editContext || /^(IFRAME|FRAME|OBJECT|EMBED)$/.test(a.tagName)
        || (a.tagName === "TEXTAREA" || a.tagName === "INPUT" && !keys.test(a.type)) && !a.disabled && !a.readOnly;
    return takes ? "" : "doesn't take text";
}"""
# Used by pressing them: typing into one must not press it when it can't get focus.
PRESSED = {"button", "link", "checkbox", "radio", "switch", "tab", "menuitem", "menuitemcheckbox", "menuitemradio"}


async def _no_text(page: Page, el: Element) -> str:
    """Put the cursor in the element. Why it can't be typed into, or ""."""
    if el.role in PRESSED:
        try:
            await page.send("DOM.focus", {"backendNodeId": el.backend_id})
        except CDPError:
            return "doesn't take text"
    else:
        await focus(page, el)
    try:
        r = await page.send("Runtime.callFunctionOn", {"objectId": await _object_id(page, el), "returnByValue": True,
                                                       "functionDeclaration": NO_TEXT_JS})
        return r.get("result", {}).get("value") or ""
    except (CDPError, StaleElement):
        return ""


async def _type_keys(page: Page, text: str) -> None:
    """Letter by letter: some fields put together what to suggest from the keys, not from what is in them."""
    sends = []
    for c in text:
        if c.isascii() and c.isalnum():
            p = key_event_params(8 if c.isupper() else 0, c)
        else:
            p = {"key": c, "text": c, "unmodifiedText": c}
        sends.append(page.send("Input.dispatchKeyEvent", dict(p, type="keyDown")))
        sends.append(page.send("Input.dispatchKeyEvent", {**{k: v for k, v in p.items() if "ext" not in k}, "type": "keyUp"}))
    await asyncio.gather(*sends)   # they go out in this order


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
        if not text and not clear:
            await focus(page, el)
        elif why := await _no_text(page, el):
            return ActionResult(False, f"nothing typed: [{el.id}] {el.role} {why}; type into a text field "
                                       "(if this opens one, click it first)")
        if cur and not clear and already_has(cur, text):
            if submit:
                await press_key(page, "Enter")
                return ActionResult(True, "the text was already in the field, so it was not typed again; pressed Enter"
                                    + await _after_submit(page, el))
            return ActionResult(True, "not typed: the field already contains this text")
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
    if text and el is not None and el.role in ("combobox", "searchbox") and len(text) <= 60 and text.isprintable():
        await _type_keys(page, text)
    elif text:
        await page.send("Input.insertText", {"text": text})
        # Some dropdowns filter on keyup. Never Enter: some chats send on that.
        last_key = "Unidentified" if text[-1] in "\n\r" else text[-1]
        try:
            await page.evaluate(
                "(() => { const a = document.activeElement;"
                " if (a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.isContentEditable"
                " || a.getAttribute('role') === 'combobox'))"
                f" a.dispatchEvent(new KeyboardEvent('keyup', {{key: {json.dumps(last_key)}, bubbles: true, composed: true}})); }})()"
            )
        except CDPError:
            pass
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


# What a slider stands at: its own value, or the number shown in the field it controls.
SLIDER_JS = """function() {
    const own = this.getAttribute("aria-valuenow") || ("value" in this ? this.value : null);
    if (own !== null && own !== "") return parseFloat(own);
    const near = this.closest("form,section,article,fieldset") || document.body;
    for (const f of near.querySelectorAll("input[readonly],output")) {
        const n = parseFloat((f.value || f.textContent || "").replace(/[^0-9.-]/g, ""));
        if (!isNaN(n)) return n;
    }
    return null;
}"""


async def set_slider(page: Page, el: Element, text: str) -> ActionResult:
    """Move a slider to a value with the arrow keys, as you would."""
    try:
        want = float("".join(c for c in text if c.isdigit() or c in ".-"))
    except ValueError:
        return ActionResult(False, "a slider needs a number")
    obj = await _object_id(page, el)

    async def now() -> float | None:
        r = await page.send("Runtime.callFunctionOn", {"objectId": obj, "returnByValue": True, "functionDeclaration": SLIDER_JS})
        return r.get("result", {}).get("value")
    await focus(page, el)
    at = await now()
    up, down = "Right", "Left"
    if at is None:
        return ActionResult(False, "can't tell where this slider stands; use key Right or key Left, or drag it")
    for _ in range(300):
        if at == want:
            return ActionResult(True, f"set to {at:g}")
        await press_key(page, up if at < want else down)
        new = await now()
        if new == at:   # some pages show the new value a moment later
            await asyncio.sleep(0.05)
            new = await now()
        if new is None or new == at:
            return ActionResult(False, f"it stays at {at:g}")
        if (at < want) != (new < want) and new != want:   # it moves in bigger steps: keep the closer one
            if abs(at - want) < abs(new - want):
                await press_key(page, down if at < want else up)
                new = at
            return ActionResult(True, f"set to {new:g}, the closest it goes to {want:g}")
        if abs(new - want) > abs(at - want):   # a slider that runs from right to left
            up, down = down, up
        at = new
    return ActionResult(True, f"moved to {at:g}; not at {want:g} yet")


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
        "functionDeclaration": """function(want) {""" + STARTS_JS + """
            if (this.tagName !== 'SELECT') return 'not-select';
            const w = want.trim().toLowerCase();
            const opts = [...this.options].filter(o => !o.disabled);
            const o = opts.find(o => o.text.trim().toLowerCase() === w)
                   || opts.find(o => starts(w)(o.text.toLowerCase()));   // "8 GB" isn't "128 GB"
            if (!o) return 'no-match';
            if (this.multiple) o.selected = true;
            else this.value = o.value;
            this.dispatchEvent(new Event('input', {bubbles: true}));
            this.dispatchEvent(new Event('change', {bubbles: true}));
            return 'ok:' + o.text;
        }"""})
    v = r.get("result", {}).get("value")
    if v == "not-select":
        return await _select_custom(page, el, obj, option)
    if v == "no-match":
        return ActionResult(False, f"no option matching {option!r} in [{el.id}]")
    return ActionResult(True, f"selected {v[3:]!r} in [{el.id}]")


# Is this in a name, from the start of a word? "Follow" isn't in "Unfollow", nor "Like" in "Dislike".
# (Scripts written without spaces have no such starts.)
STARTS_JS = r"""
const starts = q => {
    const W = "[\\p{Script=Latin}\\p{Script=Greek}\\p{Script=Cyrillic}\\p{N}]", esc = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp((new RegExp("^" + W, "u").test(q) ? "(?<!" + W + ")" : "") + esc, "u");
    return name => re.test(name);
};
"""

# What a home-made dropdown or menu offers once it's open. First call: note what shows already.
CHOICES_JS = """function(want) {""" + DEEP_JS + STARTS_JS + """
    const all = deepAll("[role=option],[role^=menuitem],button,[role=button]").filter(e => e.getClientRects().length);
    if (want === null) {
        const open = this.getAttribute && this.getAttribute("aria-expanded") === "true";
        const other = all.filter(e => !/^(option|menuitem)/.test(e.getAttribute("role")));   // the page's own buttons
        window.__voxdomSeen = new WeakSet(!open ? all : other.length < all.length ? other : []);
        return open;
    }
    const name = e => (e.innerText || e.getAttribute("aria-label") || "").replace(/\\s+/g, " ").trim();
    const now = all.filter(e => !window.__voxdomSeen.has(e) && name(e)), w = want.trim().toLowerCase();
    // Only values are picked here. Commands ("Delete") and buttons are clicked by name, so they get checked.
    const values = now.filter(e => /^(option|menuitemradio)$/.test(e.getAttribute("role")));
    const part = values.filter(e => starts(w)(name(e).toLowerCase()));
    const hit = values.find(e => name(e).toLowerCase() === w) || (part.length === 1 && part[0]);
    const fits = e => starts(w)(name(e).toLowerCase());
    return hit || [...now.filter(fits), ...now.filter(e => !fits(e))].slice(0, 12).map(e => name(e).slice(0, 40)).join(" · ");
}"""


async def _select_custom(page: Page, el: Element, obj: str, option: str) -> ActionResult:
    async def choices(want: str | None) -> dict:
        r = await page.send("Runtime.callFunctionOn", {"objectId": obj, "arguments": [{"value": want}],
                                                       "functionDeclaration": CHOICES_JS})
        return r.get("result", {})
    if not (await choices(None)).get("value"):   # a click on an open one would close it
        await click(page, el)
        await wait_settle(page, 100, 700)
    try:
        r = await choices(option)
    except CDPError:   # the click opened another page
        r = {}
    if r.get("objectId"):
        node = (await page.send("DOM.describeNode", {"objectId": r["objectId"]}))["node"]
        await click(page, replace(el, backend_id=node["backendNodeId"]))
        return ActionResult(True, f"chose {option!r} in [{el.id}]")
    if r.get("value"):
        return ActionResult(False, f"[{el.id}] is open, but nothing was chosen; click one of: {r['value']}")
    return ActionResult(True, f"opened dropdown [{el.id}]; choose the option next")


@asynccontextmanager
async def requests_of(page: Page):
    """What the page has begun to load since and hasn't got yet."""
    asked: set[str] = set()

    def on_ask(p, sid):
        if sid == page.session_id and p.get("type") in ("XHR", "Fetch", "Script"):
            asked.add(p["requestId"])

    def on_done(p, sid):
        asked.discard(p.get("requestId"))
    events = {"Network.requestWillBeSent": on_ask, "Network.loadingFinished": on_done, "Network.loadingFailed": on_done}
    for event, handler in events.items():
        page.cdp.on(event, handler)
    try:
        await page.send("Network.enable")
        yield asked
    finally:
        for event, handler in events.items():
            page.cdp.off(event, handler)
        await page.send("Network.disable")


MORE_LOADS = 8      # times a list may grow while scrolling to its end
END_SECONDS = 8     # of that at most
END_QUIET = 0.4     # nothing new for this long: that was the end
END_WAIT = 2        # the same while the page is still loading something


async def _scroll_to_end(page: Page, direction: str, x: float, y: float, own: bool) -> ActionResult:
    """`own`: only the area at that point, not what is around it."""
    far = 1e9 if direction == "bottom" else -1e9
    left, top = await page.corner()
    step = lambda mode: page.evaluate(SCROLL_JS % (x - left, y - top, 0, far, json.dumps(mode)))
    async with requests_of(page) as asked:   # before the first step, which can already make it load more
        moved = await step("own" if own else "any")
        if moved is None:
            return ActionResult(True, f"already at the {direction}")
        if not moved:   # canvas apps and custom scrollers, as in scroll()
            await page.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": far / 1e4})
            await asyncio.sleep(0.15)
            return ActionResult(True, f"scrolled towards the {direction}")
        began = last = time.monotonic()
        loads = 0
        while (idle := time.monotonic() - last) < END_QUIET or (asked and idle < END_WAIT):
            await asyncio.sleep(0.05)
            if await step("again"):
                loads, last = loads + 1, time.monotonic()
            if loads >= MORE_LOADS or time.monotonic() - began > END_SECONDS:
                return ActionResult(True, f"scrolled to the {direction} of what has loaded so far; it goes on after that")
    return ActionResult(True, f"scrolled to the {direction}")


async def scroll(page: Page, direction: str = "down", amount: float = 0.8,
                 el: Element | None = None) -> ActionResult:
    m = await page.send("Page.getLayoutMetrics")
    vp = m["cssVisualViewport"]
    if el is not None and el.bounds:
        x, y = el.bounds[0] + el.bounds[2] / 2, el.bounds[1] + el.bounds[3] / 2
    else:
        x, y = vp["clientWidth"] / 2, vp["clientHeight"] / 2
    if direction in ("top", "bottom"):
        return await _scroll_to_end(page, direction, x, y, own=el is not None)
    dy = vp["clientHeight"] * amount
    dx = 0.0
    if direction == "up":
        dy = -dy
    elif direction in ("left", "right"):
        dx, dy = (vp["clientWidth"] * amount) * (1 if direction == "right" else -1), 0.0
    elif direction != "down":
        return ActionResult(False, f"unknown scroll direction {direction!r}")
    # Scroll the scrollable area under the point directly: instant, no animation to wait for.
    try:
        left, top = await page.corner()
        moved = await page.evaluate(SCROLL_JS % (x - left, y - top, dx, dy, "null"))
    except CDPError:
        moved = False
    if not moved:
        # Canvas apps and custom scrollers only react to real wheel events.
        await page.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y,
                                                     "deltaX": dx, "deltaY": dy})
        await asyncio.sleep(0.15)
    return ActionResult(True, f"scrolled {direction}")


# To an end: "any" takes the first area around the point that can still move that way (null: all are at that
# end), "own" only the innermost one, "again" the same one as before (what is at the point has moved since).
SCROLL_JS = """(() => {""" + DEEP_JS.replace("%", "%%") + """
    const [x, y, dx, dy, toEnd] = [%f, %f, %f, %f, %s];
    const scrollable = e => {
        if (!e || e.nodeType !== 1) return false;
        if (e === document.scrollingElement) return true;
        if (e === e.ownerDocument.scrollingElement) return e.scrollHeight > e.clientHeight + 1;   // of a frame in the page
        const s = getComputedStyle(e);
        return (dy && /(auto|scroll|overlay)/.test(s.overflowY) && e.scrollHeight > e.clientHeight + 1)
            || (dx && /(auto|scroll|overlay)/.test(s.overflowX) && e.scrollWidth > e.clientWidth + 1);
    };
    const page = document.scrollingElement || document.documentElement;
    const around = e => e.parentElement || (e.getRootNode && e.getRootNode().host) || (e.ownerDocument.defaultView || {}).frameElement || null;
    const at = () => {   // the innermost thing there, also inside web components and frames
        let root = document, e = null, [px, py] = [x, y];
        for (let next; root && (next = root.elementFromPoint(px, py)) && next !== e; root = innerOf(e)) {
            e = next;
            if (e.tagName === "IFRAME") { const r = e.getBoundingClientRect(); px -= r.left + e.clientLeft; py -= r.top + e.clientTop; }
        }
        return e;
    };
    const area = e => { while (e && !scrollable(e)) e = around(e); return e || page; };
    const move = t => {
        const [bx, by] = [t.scrollLeft, t.scrollTop];
        t.scrollBy({left: dx, top: dy, behavior: "instant"});
        return t.scrollLeft !== bx || t.scrollTop !== by;
    };
    if (toEnd === "again") return move(window.__voxdomScrolled);
    let t = area(at()), long = false;
    for (;; t = area(around(t))) {
        window.__voxdomScrolled = t;
        if (move(t)) return true;
        long = long || t.scrollHeight > t.clientHeight + 1;
        if (toEnd !== "any" || t === page) return toEnd && long ? null : false;
    }
})()"""


# The link or button to the next page of a list, if there is one.
NEXT_JS = """(() => {
    // Not "Next slide", "Next-day delivery" or a site's "More" menu.
    const name = e => (e.innerText || "").trim() || (e.getAttribute("aria-label") || "").trim();
    const next = /^(next|older)( (page|posts?|results|entries))?[\\s›»→>]*$|^[›»→]$|\\bnext\\b.{0,20}\\bpage\\b/i;
    const el = [...document.querySelectorAll("a[rel=next],[class*=pagina] a,[class*=pagina] button,[class*=pager] a,.next a,nav a,nav button,[role=navigation] a,a.next,[aria-label*=next i]")]
        .find(e => e.getClientRects().length && !e.disabled && e.getAttribute("aria-disabled") !== "true"
              && (next.test(name(e)) || (e.rel === "next" && /^more$/i.test(name(e)))));
    return el ? name(el).slice(0, 40) : null;
})()"""


async def find(page: Page, query: str) -> ActionResult:
    """Jump to text anywhere on the page (also off screen) and center it."""
    if not query.strip():
        return ActionResult(False, "find needs the text to look for")
    try:
        r = await page.evaluate(FIND_JS % (json.dumps(query), "false"))
    except CDPError as e:
        return ActionResult(False, f"find failed: {e}")
    if not r or not r.get("found"):
        nxt = await page.evaluate(NEXT_JS)
        return ActionResult(False, f"{query!r} is not on this page" + (
            f'; the list goes on, click "{nxt}" for its next page' if nxt else ""))
    more = f" ({r['matches']} matches; showing the closest)" if r.get("matches", 1) > 1 else ""
    return ActionResult(True, f"found {r['text']!r} and scrolled to it{more}")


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


READ_JS = r"""((q) => {""" + DEEP_JS + r"""
    const root = document.querySelector("article") || document.querySelector("main, [role=main]") || document.body;
    let t = (root.innerText || "").replace(/[ \t]+/g, " ").replace(/\n\s*\n+/g, "\n").trim();
    if (root !== document.body && t.length < 400) t = document.body.innerText.trim();
    for (const r of rootsIn(root).slice(1)) {   // web components and frames: not in the text of what is around them
        if (r.host ? !r.host.getClientRects().length : !r.defaultView.frameElement.getClientRects().length) continue;
        const more = [...(r.body || r).children].map(e => e.innerText || "").join("\n").replace(/[ \t]+/g, " ").replace(/\n\s*\n+/g, "\n").trim();
        if (more.length > 1 && !t.includes(more)) t += "\n" + more;
    }
    if (q) { const i = t.toLowerCase().indexOf(q.toLowerCase()); if (i >= 0) t = "…" + t.slice(Math.max(0, i - 200)); }
    return t.slice(0, 60000);
})(%s)"""


# The browser's own PDF viewer is a frame of its own: select everything there and take that.
PDF_JS = """(async () => {
    const viewer = (await import("./pdf_viewer_wrapper.js")).PluginController.getInstance();
    for (let i = 0; i < 12; i++) {
        viewer.selectAll();
        const text = (await viewer.getSelectedText()).selectedText;
        if (text) return text.slice(0, 60000);
        await new Promise(r => setTimeout(r, 250));
    }
    return "";
})()"""


async def _pdf_text(page: Page) -> str:
    """Empty where that frame can't be reached (through the extension)."""
    cdp = page.cdp
    try:
        for _ in range(10):   # the viewer comes a moment after the page
            frame = next((t for t in (await cdp.send("Target.getTargets"))["targetInfos"] if t["type"] == "iframe"
                          and t.get("parentFrameId") == page.target_id and t["url"].startswith("chrome-extension:")), None)
            if frame:
                break
            await asyncio.sleep(0.2)
        else:
            return ""
        sid = (await cdp.send("Target.attachToTarget", {"targetId": frame["targetId"], "flatten": True}))["sessionId"]
        try:
            r = await cdp.send("Runtime.evaluate", {"expression": PDF_JS, "awaitPromise": True, "returnByValue": True}, session_id=sid)
            return r["result"].get("value") or ""
        finally:
            await cdp.send("Target.detachFromTarget", {"sessionId": sid})
    except (CDPError, KeyError, asyncio.TimeoutError):
        return ""


async def read(page: Page, query: str = "") -> ActionResult:
    """The page's full text (main content first), not limited to what is on screen."""
    try:
        text = await page.evaluate(READ_JS % json.dumps(query or ""))
    except CDPError as e:
        return ActionResult(False, f"read failed: {e}")
    if not text and await page.evaluate("document.contentType") == "application/pdf":
        text = await _pdf_text(page)
        if not text:
            return ActionResult(False, "this is a PDF and its text can't be read from here: use look")
        at = text.lower().find(query.lower()) if query else -1
        text = "…" + text[max(0, at - 200):] if at >= 0 else text
    if not text:
        return ActionResult(False, "no readable text here (it may be an image or canvas: use look)")
    return ActionResult(True, text)


async def click_text(page: Page, query: str, double: bool = False) -> ActionResult:
    return await on_text(page, query, "double_click" if double else "click")


async def on_text(page: Page, query: str, tool: str) -> ActionResult:
    """Click, right-click or point at the thing showing this text (for items the screen lists without an ID)."""
    try:
        r = await page.evaluate(FIND_JS % (json.dumps(query), "true"))
    except CDPError as e:
        return ActionResult(False, f"click failed: {e}")
    if not r or not r.get("found"):
        return ActionResult(False, f"{query!r} is not on this page")
    left, top = await page.corner()
    x, y = r["x"] + left, r["y"] + top
    if tool == "right_click":
        return await right_click_at(page, x, y)
    if tool == "hover":
        await point_at(page, x, y)
        return ActionResult(True, f"pointer over {r['text']!r}")
    await mouse_click(page, x, y, clicks=2 if tool == "double_click" else 1)
    return ActionResult(True, f"clicked {r['text']!r}")


FIND_JS = """((q, onScreenFirst) => {""" + (DEEP_JS + STARTS_JS).replace("%", "%%") + """
    const norm = s => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
    const Q = norm(q);
    const esc = Q.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&");
    const word = new RegExp("(^|[^a-z0-9])" + esc + "($|[^a-z0-9])");
    const begins = starts(Q);
    let best = null, bestScore = 0, matches = 0;
    // To click it, it's the one you can see: not the same word further up the page, or behind an open list.
    const seen = el => {
        const r = el.getBoundingClientRect(), at = el.getRootNode().elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !!at && (el.contains(at) || at === el.parentElement);
    };
    const a = document.activeElement || document.body;
    const consider = (el, text) => {
        const t = norm(text);
        if (onScreenFirst ? !begins(t) : !t.includes(Q)) return;
        matches++;
        // "find History" means the History heading, not the 30 other places the word appears.
        const kind = el.closest("h1,h2,h3,h4,h5,h6,[role=heading]") ? 2
                   : el.closest("a,button,[role=button],[role=tab],summary,label") ? 1 : 0;
        // A choice in a list that is open now, before the same word in closed lists and elsewhere.
        const list = el.closest("[role=listbox],ul,ol"), box = list && list.getBoundingClientRect();
        const scrollable = list && (list.getAttribute("role") === "listbox" || list.scrollHeight > list.clientHeight + 1
            || /^(auto|scroll)$/.test(getComputedStyle(list).overflowY));
        const open = box && box.height && a !== document.body && scrollable
            && seen(list) && Math.abs(box.top - a.getBoundingClientRect().bottom) < 120 ? 50 : 0;
        const score = open + (t === Q ? 3 : word.test(t) ? 2 : 1) * 3 + kind + (onScreenFirst && seen(el) ? 100 : 0);
        if (score > bestScore) { best = el; bestScore = score; }
    };
    for (const root of rootsIn(document)) {
        const walker = (root.ownerDocument || root).createTreeWalker(root.body || root, NodeFilter.SHOW_TEXT);
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            const el = n.parentElement;
            if (el && el.getClientRects().length) consider(el, n.textContent);
        }
        for (const el of root.querySelectorAll("[aria-label],[title],[placeholder]")) {
            if (el.getClientRects().length) consider(el, el.getAttribute("aria-label") || el.title || el.placeholder);
        }
    }
    if (!best) return {found: false};
    best.scrollIntoView({block: "center", inline: "nearest", behavior: "instant"});
    return {found: true, matches, ...placeOf(best), text: norm(best.innerText || best.textContent || best.getAttribute("aria-label")).slice(0, 80)};
})(%s, %s)"""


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


MENU_SEARCH_STATE_JS = """(() => {
    const a = document.activeElement;
    const tagName = a && a.tagName ? a.tagName.toUpperCase() : "";
    const role = a && a.getAttribute ? (a.getAttribute("role") || "").toLowerCase() : "";
    const editable = !!(a && (tagName === "INPUT" || tagName === "TEXTAREA" || a.isContentEditable || role === "combobox"));
    const count = [...document.querySelectorAll(
        "[role=menu],[role=listbox],[role=combobox],[role=dialog],input,textarea"
    )].filter(e => e.getClientRects().length > 0).length;
    return {
        tagName,
        role,
        id: a ? (a.id || "") : "",
        label: a && a.getAttribute ? (a.getAttribute("aria-label") || "") : "",
        editable,
        count,
    };
})()"""


async def menu_search(page: Page, command: str) -> ActionResult:
    """Google Docs/Slides/Sheets 'Search the menus' (Option+/)."""
    before = await page.evaluate(MENU_SEARCH_STATE_JS)
    await press_key(page, "Alt+/")
    await asyncio.sleep(0.35)
    after = await page.evaluate(MENU_SEARCH_STATE_JS)
    if not isinstance(before, dict) or not isinstance(after, dict):
        return ActionResult(False, "no menu search box opened on this page")
    before_active = (before.get("tagName"), before.get("role"), before.get("id"), before.get("label"))
    after_active = (after.get("tagName"), after.get("role"), after.get("id"), after.get("label"))
    focused_entry = bool(after.get("editable")) and (not before.get("editable") or after_active != before_active)
    popup_opened = (after.get("count") or 0) > (before.get("count") or 0)
    if not focused_entry and not popup_opened:
        return ActionResult(False, "no menu search box opened on this page")
    await page.send("Input.insertText", {"text": command})
    await asyncio.sleep(0.7)
    await press_key(page, "Enter")
    return ActionResult(True, f"ran menu command {command!r}")


async def read_selection(page: Page) -> str:
    return await page.evaluate("""(() => {
        const a = document.activeElement;
        if (a && (a.type === 'password' || /(^|\\s)(cc-|one-time-code)/i.test(a.autocomplete || ''))) return '';
        if (a && 'selectionStart' in a && a.selectionStart !== a.selectionEnd)
            return a.value.slice(a.selectionStart, a.selectionEnd);
        return String(window.getSelection() || '');
    })()""") or ""


SETTLE_JS = """new Promise(resolve => {""" + DEEP_JS.replace("%", "%%") + """
    let timer; const quiet = %d, cap = %d;
    const done = (why) => { obs.disconnect(); clearTimeout(timer); clearTimeout(capT); resolve(why); };
    const obs = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(() => done('quiet'), quiet); });
    for (const root of rootsIn(document)) obs.observe(root, {subtree: true, childList: true, attributes: true, characterData: true});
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
