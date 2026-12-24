"""The items of a page's list (mails, search results, products, table rows), also those off screen,
so one instruction can go through all of them: "archive the newsletters", "which cost under 30?".

Nothing here knows a site: a list is several neighbours built the same way that hold most of the
page's text. Items are found again by their text just before each is used, because lists move up,
reload and are drawn as you scroll.
"""
from __future__ import annotations

import asyncio
import json
import time

from .actions import ActionResult, mouse_click
from .cdp import Page

MAX_ITEMS = 200
MAX_SECONDS = 15    # of scrolling to load more of them
QUIET = 0.4         # nothing asked for and nothing new for this long: that was all
MAX_WAIT = 5

_LIB = r"""
const clean = s => (s || "").replace(/\s+/g, " ").trim();
const shown = el => { const r = el.getBoundingClientRect(); return r.width > 40 && r.height > 8 && getComputedStyle(el).visibility !== "hidden"; };
const kind = el => el.tagName + "|" + (el.getAttribute("role") || "") + "|" + ([...el.classList].find(c => !/^(odd|even)$/i.test(c)) || "");
const deep = function*(root) {   // also inside web components
    for (const el of root.querySelectorAll("*")) { yield el; if (el.shadowRoot) yield* deep(el.shadowRoot); }
};
const text = el => {
    const t = clean(el.innerText), alt = t.length < 12 ? [...el.querySelectorAll("[aria-label],[title],img[alt]")]
        .map(x => x.getAttribute("aria-label") || x.title || x.alt).filter(Boolean).slice(0, 3).join(" ") : "";
    const cut = [...el.querySelectorAll("a[title]")].find(a => /(…|\.\.\.)$/.test(clean(a.innerText)));   // a shortened name
    return clean(t + " " + alt + (cut ? " " + cut.title : ""));
};
const listOf = few => {
    let best = [], most = 0;
    for (const box of deep(document)) {
        if (box.children.length < few) continue;
        const groups = {};
        for (const c of box.children) (groups[kind(c)] = groups[kind(c)] || []).push(c);
        for (const g of Object.values(groups)) {
            if (g.length < few) continue;
            const items = g.filter(shown).filter(el => clean(el.innerText).length > 2 || el.querySelector("img[alt],[aria-label]"));
            if (items.length < few || items[0].tagName === "P" || items[0].tagName === "BR") continue;
            const side = box.closest("nav,header,footer,aside,[role=navigation],[role=banner],[role=contentinfo],[role=tablist],[role=menubar],form select");
            const chars = items.reduce((n, el) => n + Math.min(clean(el.innerText).length, 300), 0);
            const row = /^(TR|LI|ARTICLE)$/.test(items[0].tagName) || /row|listitem|option|article/.test(items[0].getAttribute("role") || "");
            // A site map: several links in every item and nothing else.
            const links = items.map(el => [...el.querySelectorAll("a")]), inLinks = links.flat().reduce((n, a) => n + Math.min(clean(a.innerText).length, 300), 0);
            const map = links.every(l => new Set(l.map(a => a.href)).size > 3) && inLinks > 0.85 * chars;
            // Sections of the page, one of them holding most of it: the list is inside that one.
            const sizes = items.map(el => el.innerText.length), big = sizes.indexOf(Math.max(...sizes));
            if (sizes[big] > 0.5 * sizes.reduce((a, b) => a + b) && items[big].getBoundingClientRect().height > innerHeight) continue;
            // The list you're looking at, before a longer one further down (references, comments).
            const top = items[0].getBoundingClientRect().top, end = items[items.length - 1].getBoundingClientRect().bottom;
            const away = Math.max(0, top - innerHeight * 0.8, -end) / innerHeight;
            const score = chars * (side || map ? 0.1 : 1) * (items[0].tagName === "TR" && items[0].cells.length > 1 ? 4 : row ? 2 : 1)
                * (inLinks || items.some(el => el.querySelector("button,[role=button],input")) ? 1.5 : 1) / (1 + away);
            if (score > most) { most = score; best = items; }
        }
    }
    return best;   // in page order; header rows are left in, they never fit
};
const list = () => { const l = listOf(3); return l.length ? l : listOf(2); };
const same = (a, b) => a === b || (a.length > 20 && b.slice(0, 200) === a.slice(0, 200));
"""

# The list found is remembered in the page, with every item seen in it so far: lists load more as you
# scroll, and some take the items out of the page again once they're out of sight.
_KNOWN = r"""
const parts = () => {   // its items in the page now; what loads can come in a new box next to the first
    const L = window.__voxdomList, all = [];
    if (!L) return all;
    for (const box of deep(document)) if (kind(box) === L.box && !L.others.has(box))
        all.push(...[...box.children].filter(el => kind(el) === L.item && shown(el) && (clean(el.innerText).length > 2 || el.querySelector("img[alt],[aria-label]"))));
    if (!all.length || getComputedStyle(all[0]).position !== "absolute") return all;
    const at = new Map(all.map(el => [el, el.getBoundingClientRect()]));   // placed by hand: in any order in the page
    return all.sort((a, b) => at.get(a).top - at.get(b).top || at.get(a).left - at.get(b).left);
};
// What it's called, to say it: its heading or first link, in full when the page shows it cut short ("The Road to ...").
const called = el => {
    const x = [...el.querySelectorAll("h1,h2,h3,h4,h5,h6"), ...el.querySelectorAll("a[href]")].find(x => clean(x.innerText).length > 2);
    if (!x) return "";
    const t = clean(x.innerText), full = clean(x.title || (x.querySelector("[title]") || {}).title);
    return (full.startsWith(t.replace(/\s*(\u2026|\.\.\.)$/, "")) ? full : t).slice(0, 120);
};
const info = el => { const a = [...el.querySelectorAll("a[href]")].concat(el.closest("a[href]") || [])
    .find(a => /^https?:/.test(a.href) && a.href.split("#")[0] !== location.href.split("#")[0]);
    return {text: text(el).slice(0, 400), name: called(el), href: a ? a.href : null}; };
const view = () => { const s = window.__voxdomList.scroller, r = s.getBoundingClientRect();
    return s === document.scrollingElement ? [0, innerHeight] : [r.top + s.clientTop, r.top + s.clientTop + s.clientHeight]; };
const scrollTo_ = top => { const s = window.__voxdomList.scroller, was = s.scrollTop; s.scrollTo({top, behavior: "instant"}); return Math.abs(s.scrollTop - was) > 1; };
"""

LIST_JS = "((op, up) => {" + _LIB + _KNOWN + r"""
    if (op === "start" || (op === "loaded" && !parts().includes(list()[0]))) {
        window.__voxdomList = null;
        const first = list();
        if (!first.length) return 0;
        const box = first[0].parentElement;
        let s = box;
        while (s && !(s !== document.body && /auto|scroll|overlay/.test(getComputedStyle(s).overflowY) && s.scrollHeight > s.clientHeight + 1))
            s = s.parentElement || s.getRootNode().host;
        s = !s || s === document.documentElement ? document.scrollingElement : s;
        window.__voxdomList = {box: kind(box), item: kind(first[0]), scroller: s, start: s.scrollTop, known: [],
                               others: new WeakSet([...deep(document)].filter(b => b !== box && kind(b) === kind(box)))};
    }
    const L = window.__voxdomList;
    if (op === "all") return L.known;
    if (op === "home") return scrollTo_(L.start);
    if (op === "end") return scrollTo_(L.scroller.scrollHeight);
    const now = parts();
    if (op === "loaded") {   // these, and whether the list clearly goes on
        const last = now[now.length - 1], box = last.parentElement, z = last.getBoundingClientRect(), a = now[0].getBoundingClientRect();
        const count = Math.max(...[last.getAttribute("aria-setsize"), (last.closest("[aria-rowcount]") || last).getAttribute("aria-rowcount")].map(n => +n < 0 ? 1e9 : +n));
        // Room kept for rows that aren't in the page, or something that shows it's loading, further down.
        const room = [...box.children].every(c => now.includes(c) || !clean(c.innerText)) && box.getBoundingClientRect().height - (z.bottom - a.top) > 3 * z.height;
        const loader = [...document.querySelectorAll("[role=progressbar],[aria-busy=true],[class*=spinner i],[class*=infinite i],[class*=loading i]")]
            .some(e => e.checkVisibility({opacityProperty: true, visibilityProperty: true}) && !e.closest("footer") && last.compareDocumentPosition(e) === Node.DOCUMENT_POSITION_FOLLOWING);
        if (!L.known.length) L.known = now.map(info);
        return [now.map(info), count > now.length + 1 || room || loader];
    }
    if (op === "step") {   // the last one goes to the top of the view, so none is passed over
        if (!now.length) return false;
        const [top, bottom] = view(), a = now[0].getBoundingClientRect(), z = now[now.length - 1].getBoundingClientRect();
        if (up ? a.top >= top : z.bottom <= bottom) return false;
        const tall = (up ? a : z).height > bottom - top;
        return scrollTo_(L.scroller.scrollTop + (up ? (tall ? a.top - top : a.bottom - bottom) : (tall ? z.bottom - bottom : z.top - top)));
    }
    // Two items can say the same: as many are kept as were there at one time.
    const key = x => x.text + "\n" + x.href, have = {}, fresh = [];
    for (const x of L.known) have[key(x)] = (have[key(x)] || 0) + 1;
    for (const x of now.map(info)) if (have[key(x)]) have[key(x)]--; else fresh.push(x);
    L.known = up ? fresh.concat(L.known) : L.known.concat(fresh);
    return L.known.length;
})(%s, %s)"""

# Scrolls towards an item that isn't in the page now, going by the ones that are. False: it's gone.
TOWARDS_JS = "(want => {" + _LIB + _KNOWN + r"""
    const L = window.__voxdomList, at = L ? L.known.findIndex(x => x.text === want) : -1;
    if (at < 0) return false;
    const now = parts(), nums = now.map(el => { const t = text(el).slice(0, 400); return L.known.findIndex(x => x.text === t); });
    const have = nums.filter(n => n >= 0);
    if (!have.length) return true;   // still being drawn
    const lo = Math.min(...have), hi = Math.max(...have);
    if (at >= lo && at <= hi) return false;
    const [top, bottom] = view(), a = now[nums.indexOf(lo)].getBoundingClientRect(), z = now[nums.indexOf(hi)].getBoundingClientRect();
    const each = Math.max(8, (z.bottom - a.top) / (hi - lo + 1));
    return scrollTo_(L.scroller.scrollTop + (at > hi ? z.top - top + (at - hi - 1) * each : a.bottom - bottom - (lo - at - 1) * each));
})(%s)"""

# Where to click for one item: its own button of that name, or the item itself (no name given).
SPOT_JS = "((want, button, link, press) => {" + _LIB + _KNOWN + r"""
    const is = el => same(text(el).slice(0, 400), want), all = [...new Set([...parts(), ...list()])];
    const linked = link ? all.filter(el => [...el.querySelectorAll("a[href]")].some(a => a.href === link)) : [];
    // Its text can change ("2 minutes ago"): then the one with its link. The last ones left no longer
    // look like a list: then the innermost thing with that text.
    const el = all.find(el => text(el).slice(0, 400) === want) || all.find(is) || (linked.length === 1 && linked[0])
        || [...deep(document)].filter(x => x.textContent.length < 4000 && x.children.length && shown(x) && is(x)).pop();
    if (!el) return {gone: true};
    let at = el, named = "";
    if (button) {
        const q = clean(button).toLowerCase(), name = x => clean(x.getAttribute("aria-label") || x.getAttribute("data-tooltip") || x.title || x.innerText || x.value).toLowerCase();
        const its = [...el.querySelectorAll("a,button,input,label,summary,[role],[aria-label],[data-tooltip],[title],[onclick]")].filter(x => x.getClientRects().length);
        // A longer name that starts with it ("Archive message"), but not "Undo like" or "Archive all".
        const longer = n => n.startsWith(q) && !/^[\p{Script=Latin}\p{Script=Greek}\p{Script=Cyrillic}\p{N}]/u.test(n.slice(q.length)) && (/\ball\b/.test(q) || !/\ball\b/.test(n));
        at = its.find(x => name(x) === q) || its.find(x => longer(name(x)))
            || (/^(check|tick|select|checkbox|mark)\b(?! as\b)/.test(q) && its.find(x => x.matches("input[type=checkbox],[role=checkbox]"))) || null;
        named = at ? name(at) : [...new Set(its.map(name).filter(Boolean))].slice(0, 6).map(n => n.slice(0, 40)).join(", ");
    }
    (at || el).scrollIntoView({block: "center", behavior: "instant"});
    const r = (at || el).getBoundingClientRect(), i = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    let top = document.elementFromPoint(x, y);
    while (top && top.shadowRoot && top.shadowRoot.elementFromPoint(x, y) && top.shadowRoot.elementFromPoint(x, y) !== top) top = top.shadowRoot.elementFromPoint(x, y);
    const within = (a, b) => { for (; b; b = b.parentNode || b.host) if (a === b) return true; return false; };
    // Under something of its own (a link over the whole card), or under something else (a dialog).
    const under = !at || !top || within(at, top) || within(top, at) ? "" : within(el, top) ? "own" : "other";
    if (press && at) at.click();
    return {missing: !at, named, x, y, w: r.width, under, over: [i.left + Math.min(i.width / 2, 200), i.top + i.height / 2]};
})(%s, %s, %s, %s)"""


async def items(page: Page, whole: bool = False) -> tuple[list[dict], bool]:
    """The list's items, and whether there are more than that. `whole`: scrolls it to its end, as far
    as the limits allow, and back to where it was; otherwise only what is loaded now."""
    async def do(op: str, up: bool = False):
        return await page.evaluate(LIST_JS % (json.dumps(op), json.dumps(up)))

    if not whole:
        found, more = await do("loaded") or ([], False)
        return found[:MAX_ITEMS], more or len(found) > MAX_ITEMS
    asked: set[str] = set()   # what the page has begun to load since

    def on_ask(p, sid):
        if sid == page.session_id and p.get("type") in ("XHR", "Fetch", "Script"):
            asked.add(p["requestId"])

    def on_done(p, sid):
        asked.discard(p.get("requestId"))
    events = {"Network.requestWillBeSent": on_ask, "Network.loadingFinished": on_done, "Network.loadingFailed": on_done}

    if not await do("start"):
        return [], False
    n, more, until = await do("scan"), False, time.monotonic() + MAX_SECONDS
    for event, handler in events.items():
        page.cdp.on(event, handler)
    try:
        await page.send("Network.enable")
        for up in (False, True):   # to the end, then from where it was to the beginning
            grew = ended = False
            while not more:
                if n >= MAX_ITEMS or time.monotonic() > until:
                    more = True
                    break
                if not await do("end" if ended else "step", up) and not grew and not asked:
                    if ended or up:
                        break
                    ended = True   # what loads more can be further down, below something else
                    continue
                before, began = n, time.monotonic()
                quiet = began
                while n == before and time.monotonic() - quiet < QUIET:
                    await asyncio.sleep(0.05)
                    n = await do("scan", up)
                    if asked:
                        quiet = time.monotonic()
                        if quiet - began > MAX_WAIT:   # still loading
                            more = True
                            break
                grew = n > before
                if not grew and (ended or up):
                    break
                ended = not grew and not up
            if await do("home"):
                await asyncio.sleep(0.1)
    finally:
        for event, handler in events.items():
            page.cdp.off(event, handler)
        await do("home")
        await page.send("Network.disable")
    return (await do("all"))[:MAX_ITEMS], more or n > MAX_ITEMS


async def _bring_back(page: Page, item: str) -> None:
    still = 0
    for _ in range(15):
        moved = await page.evaluate(TOWARDS_JS % json.dumps(item))
        still = 0 if moved else still + 1
        if still == 2:
            return
        await asyncio.sleep(0.12)


async def click_in(page: Page, item: str, button: str, link: str | None = None, allow=None) -> ActionResult:
    """`allow`: asked with the name of the button found, which can say more than the one asked for."""
    async def spot(press: bool = False) -> dict:
        return await page.evaluate(SPOT_JS % tuple(json.dumps(v) for v in (item, button, link, press))) or {"gone": True}
    at = await spot()
    if at.get("gone"):
        await _bring_back(page, item)
        at = await spot()
    if not at.get("gone"):
        # Pointing at the row first: some lists only show an item's buttons then.
        x, y = at["over"]
        await page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    for _ in range(10):   # until it's there and stands still: rows slide up when one above them goes
        was = at
        await asyncio.sleep(0.03)
        at = await spot()
        if at.get("gone") or (not at["missing"] and at["w"] >= 1 and (at["x"], at["y"]) == (was.get("x"), was.get("y"))):
            break
    if at.get("gone"):
        return ActionResult(False, "that item is no longer in the list")
    if at["missing"] or at["w"] < 1:
        return ActionResult(False, f"this item has no {button!r} button" + (f", only: {at['named']}" if at["missing"] and at["named"] else ""))
    if button and allow and not allow(at["named"]):
        return ActionResult(False, f"\"{at['named'][:80]}\" needs its own yes")
    if at["under"] == "other":
        return ActionResult(False, "something is in front of it")
    if at["under"] == "own":
        await spot(press=True)
    else:
        await mouse_click(page, at["x"], at["y"])
    return ActionResult(True, f"clicked {button!r}")
