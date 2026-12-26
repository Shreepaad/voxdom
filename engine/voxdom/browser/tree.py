"""Fetch a page's accessibility tree over CDP, prune it, and serialize it
into the compact text the LLM sees.

Pipeline: Accessibility.getFullAXTree (per frame) + DOMSnapshot (bounds,
attributes, clickability) -> walk with visibility culling, container
flattening, role whitelisting -> numbered elements + text lines.
"""
from __future__ import annotations

import asyncio
import gc
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ..safety.untrusted import as_text
from .cdp import Page

INTERACTIVE = {
    "button", "link", "textbox", "searchbox", "combobox", "checkbox", "radio", "switch",
    "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "slider", "spinbutton",
    "treeitem", "ListBoxOption", "MenuItem", "PopUpButton", "ToggleButton", "textField",
    "DisclosureTriangle", "colorwell", "Date", "DateTime", "InputTime",
}
# Containers rendered as an indented header line.
SECTIONS = {"dialog", "alertdialog", "menu", "menubar", "listbox", "toolbar", "tablist",
            "navigation", "form", "alert", "tree", "grid", "search"}
# Ancestors that give a duplicate element its context label.
CONTEXT_ROLES = {"listitem", "row", "article", "region", "dialog", "alertdialog", "group",
                 "form", "tabpanel", "gridcell", "cell", "complementary", "treeitem", "figure"}
# Block-level roles: text inside one block is merged into one line.
BLOCKS = {"paragraph", "listitem", "cell", "gridcell", "row", "columnheader", "rowheader",
          "caption", "Figcaption", "blockquote", "article", "LabelText", "label", "note",
          "status", "alert", "term", "definition", "DescriptionListTerm", "DescriptionListDetail",
          "section", "region", "main", "banner", "contentinfo", "complementary",
          "group", "legend", "figure", "list", "tabpanel", "dialog", "alertdialog", "form",
          "navigation", "toolbar", "menu", "menubar", "listbox", "table", "rowgroup", "search"}
CLIPPERS = {"generic", "list", "grid", "listbox", "tree", "main", "region", "navigation",
            "complementary", "menu", "dialog", "table", "rowgroup", "document", "article"}
CITATION = re.compile(r"^\[(\d+|[a-z]|note \d+|citation needed)\]$")
_CLIPPED_AWAY = re.compile(r"rect\(0px,? 0px,? 0px,? 0px\)|.*\|inset\((50|100)%")
SKIP = {"InlineTextBox", "ListMarker", "LineBreak"}
STATE_PROPS = ("focused", "checked", "pressed", "expanded", "selected", "disabled", "required",
               "invalid", "readonly", "haspopup", "multiselectable")

STYLES = ["visibility", "opacity", "overflow-x", "overflow-y", "clip", "clip-path",
          "position", "pointer-events", "background-color", "background-image", "cursor"]

MAX_ELEMENTS = 150
# What opens on top of the page often comes last in it: it's kept when the page alone fills the limit.
IN_FRONT = {"dialog": 1, "alertdialog": 1, "menu": 2, "listbox": 2}
MAX_IN_FRONT = 100   # of those, so an endless menu leaves some of the page
MAX_TEXT_LINES = 70
MAX_TEXT = 100
MAX_NAME = 80


@dataclass
class Element:
    id: int
    role: str
    name: str
    value: str | None
    states: list[str]
    context: str | None
    backend_id: int
    frame_id: str | None
    bounds: list[float] | None  # x, y, w, h in viewport CSS px
    sensitive: bool = False
    options: list[str] | None = None


@dataclass
class TreeSnapshot:
    url: str
    title: str
    target_id: str
    lines: list[str]
    elements: dict[int, Element]
    timings: dict[str, float] = field(default_factory=dict)
    frames: list[str] = field(default_factory=list)   # those from other sites that are in it
    labels: list[str] = field(default_factory=list)   # the title's parts, headings, and names of dialogs and groups
    tab_names: dict[int, str] = field(default_factory=dict)   # as numbered in the `Tabs:` line
    this_tab: int = 0

    def text(self) -> str:
        return "\n".join(self.lines)

    def to_json(self) -> dict:
        return {"url": self.url, "title": self.title, "target_id": self.target_id,
                "lines": self.lines, "timings": self.timings,
                "elements": {k: asdict(v) for k, v in self.elements.items()}}

    @classmethod
    def from_json(cls, d: dict) -> "TreeSnapshot":
        els = {int(k): Element(**v) for k, v in d["elements"].items()}
        return cls(d["url"], d["title"], d["target_id"], d["lines"], els, d.get("timings", {}))

    def find(self, element_id: int) -> Element | None:
        return self.elements.get(element_id)


# ---------------------------------------------------------------- fetching

async def fetch_raw(page: Page, hung: set[str] | None = None) -> dict:
    """Everything needed for pruning, in one dict (also what fixtures store)."""
    t0 = time.perf_counter()
    raw = await _fetch_one(page)
    raw["inner"] = await _fetch_inner(page, raw, set() if hung is None else hung)
    t1 = time.perf_counter()
    info = await page.evaluate("[location.href, document.title]")
    return {**raw, "url": info[0] if info else page.url, "title": info[1] if info else page.title,
            "fetch_ms": (t1 - t0) * 1000}


async def _fetch_one(page: Page) -> dict:
    """A page, or a frame of another site in it, with the frames that share its process."""
    _, _, frame_tree, metrics = await asyncio.gather(
        page.send("Accessibility.enable"), page.watch_frames(),
        page.send("Page.getFrameTree"), page.send("Page.getLayoutMetrics"))
    frame_ids = []

    def collect(ft):
        frame_ids.append(ft["frame"]["id"])
        for c in ft.get("childFrames", []):
            collect(c)
    collect(frame_tree["frameTree"])

    async def ax_for(fid):
        try:
            return fid, (await page.send("Accessibility.getFullAXTree", {"frameId": fid}))["nodes"]
        except Exception:  # noqa: BLE001  (a frame that has just gone)
            return fid, []

    ax_task = asyncio.gather(*(ax_for(f) for f in frame_ids))
    snap_task = page.send("DOMSnapshot.captureSnapshot", {
        "computedStyles": STYLES, "includeDOMRects": True, "includePaintOrder": True})
    ax_frames, snap = await asyncio.gather(ax_task, snap_task)
    return {"main_frame": frame_ids[0], "frames": {fid: nodes for fid, nodes in ax_frames},
            "snapshot": snap, "metrics": metrics}


MAX_INNER = 6
FRAME_WAIT_S = 3
HUNG_WAIT_S = 0.3   # for one that didn't answer in that: it may have been loading
_AD = re.compile(r"(?<![a-z])(ad|ads|advert\w*|sponsor\w*)(?![a-z])", re.I)


async def _fetch_inner(page: Page, raw: dict, hung: set[str], depth: int = 2) -> list[dict]:
    """The frames in view that come from other sites (a cookie notice, a player, a form). They run in processes
    of their own, so the page's tree doesn't have them. One that doesn't answer is added to `hung`: waited for only briefly until it does."""
    snap, m = raw["snapshot"], raw["metrics"]["layoutViewport"]   # in the same dots as the boxes
    if not page.cdp.frames or "IFRAME" not in snap["strings"]:
        return []
    s, iframe = snap["strings"], snap["strings"].index("IFRAME")
    seen = []
    for di, d in enumerate(snap["documents"]):
        nodes, layout = d["nodes"], d["layout"]
        have = set(nodes.get("contentDocumentIndex", {}).get("index", []))
        for li, ni in enumerate(layout["nodeIndex"]):
            if nodes["nodeName"][ni] != iframe or ni in have:
                continue
            x, y, w, h = layout["bounds"][li]
            vw, vh = m["clientWidth"], m["clientHeight"]
            if w < 60 or h < 30 or di == 0 and not _intersects((x - m["pageX"], y - m["pageY"], w, h), (0, 0, vw, vh)):
                continue
            a = nodes["attributes"][ni]
            about = " ".join(s[a[i + 1]] for i in range(0, len(a) - 1, 2) if s[a[i]] in ("title", "aria-label", "name", "id"))
            if _AD.search(about.replace("_", " ")) and w * h < 0.5 * vw * vh:
                continue   # an ad, unless it's in the way
            seen.append(nodes["backendNodeId"][ni])

    async def one(bid: int) -> dict | None:
        try:
            frame = page.within((await page.send("DOM.describeNode", {"backendNodeId": bid}))["node"].get("frameId"))
            if frame is page:
                return None
            try:
                r = await asyncio.wait_for(_fetch_one(frame), HUNG_WAIT_S if frame.frame_id in hung else FRAME_WAIT_S)
                hung.discard(frame.frame_id)
            except TimeoutError:
                hung.add(frame.frame_id)
                return None
            page.cdp.frames.update({f: frame.session_id for f in r["frames"]})
            return {**r, "at": bid, "inner": await _fetch_inner(frame, r, hung, depth - 1) if depth else []}
        except Exception:  # noqa: BLE001  (gone meanwhile, or it doesn't answer)
            return None
    return [f for f in await asyncio.gather(*(one(b) for b in seen[:MAX_INNER])) if f]


async def snapshot(page: Page, hung: set[str] | None = None) -> TreeSnapshot:
    gc.disable()   # a big page is a hundred thousand small objects: looking for garbage among them took longer than the rest
    try:
        raw = await fetch_raw(page, hung)
        t0 = time.perf_counter()
        snap = build(raw, target_id=page.target_id)
    finally:
        gc.enable()
    snap.timings = {"fetch_ms": round(raw["fetch_ms"], 1),
                    "prune_ms": round((time.perf_counter() - t0) * 1000, 1)}
    return snap


# ---------------------------------------------------------------- snapshot index

class Attrs(dict):
    """A node's attributes, taken out of the page's list of strings when one is asked for: few of them are."""

    def __init__(self, strings: list[str], raw: list[int]):
        self._raw = (strings, raw)

    def __bool__(self) -> bool:
        return True

    def get(self, name, default=None):
        if self._raw:
            (s, raw), self._raw = self._raw, None
            self.update({s[raw[i]]: s[raw[i + 1]] for i in range(0, len(raw) - 1, 2)})
        return super().get(name, default)


SIDE = 1 << 40   # node numbers are only unique within a process: added to those of each frame from another one


class DomIndex:
    """backendNodeId -> bounds / attributes / clickability, across documents."""

    def __init__(self) -> None:
        self.info: dict[int, dict] = {}
        self.docs = 0
        # What is drawn over the rest of the page: (box, document, paint order, the fixed or sticky thing it is in).
        self.covers: list[tuple[tuple, int, int, int]] = []

    def add(self, snap: dict, scroll_x: float, scroll_y: float, dpr: float = 1.0, side: int = 0, frame: dict | None = None) -> None:
        """`frame`: the <iframe> that this is the inside of."""
        s, first = snap["strings"], self.docs
        self.docs += len(snap["documents"])
        owner = {0: frame} if frame else {}   # a child document -> its <iframe>
        # Document offsets: a child document is placed at its <iframe>'s box, less what is scrolled out of it.
        doc_offset = {0: (-scroll_x, -scroll_y)}
        if frame:
            doc_offset[0] = (frame["bounds"][0] - scroll_x, frame["bounds"][1] - scroll_y)
        for di, d in enumerate(snap["documents"]):
            nodes, layout = d["nodes"], d["layout"]
            bounds_by_node = {ni: layout["bounds"][li] for li, ni in enumerate(layout["nodeIndex"])}
            styles_by_node = {ni: layout["styles"][li] for li, ni in enumerate(layout["nodeIndex"])}
            paint_by_node = dict(zip(layout["nodeIndex"], layout.get("paintOrders", [])))
            clickable = set(nodes.get("isClickable", {}).get("index", []))
            content_doc = dict(zip(nodes.get("contentDocumentIndex", {}).get("index", []),
                                   nodes.get("contentDocumentIndex", {}).get("value", [])))
            ox, oy = doc_offset.get(di, (0.0, 0.0))
            above = owner.get(di, {})
            by_node: list[dict] = []
            attributes, parents = nodes["attributes"], nodes.get("parentIndex", [])
            for ni, bid in enumerate(nodes["backendNodeId"]):
                b = bounds_by_node.get(ni)
                if b and dpr != 1.0:
                    b = [v / dpr for v in b]
                st = styles_by_node.get(ni)
                hidden, cuts, closed, vals = False, True, False, []
                if st:
                    vals = [s[x] if x >= 0 else "" for x in st]
                    hidden = (len(vals) > 0 and vals[0] == "hidden") or (len(vals) > 1 and vals[1] == "0")
                    if len(vals) > 5:
                        cuts = vals[2:4] != ["visible", "visible"]   # what sticks out of it isn't shown
                        # Laid out at full size but nothing of it is drawn: a closed dropdown's list.
                        closed = bool(b and b[2] > 4 and b[3] > 4 and _CLIPPED_AWAY.match(f"{vals[4]}|{vals[5]}"))
                up = parents[ni] if ni < len(parents) else -1
                parent = by_node[up] if up >= 0 else above
                self.info[bid + side] = info = {
                    "bounds": [b[0] + ox, b[1] + oy, b[2], b[3]] if b else None,
                    "attrs": Attrs(s, attributes[ni]) if ni < len(attributes) and attributes[ni] else {},
                    "clickable": ni in clickable, "hidden": hidden, "cuts": cuts, "closed": closed,
                    "hand": vals[10:11] == ["pointer"], "hand_above": parent.get("hand", False),
                    "tag": s[nodes["nodeName"][ni]], "kids": [],
                    "layers": parent.get("layers", ()), "clip": parent.get("clip"),
                    "paint": {**above.get("paint", {}), first + di: paint_by_node[ni]} if ni in paint_by_node else parent.get("paint", {}),
                }
                by_node.append(info)
                if up >= 0:
                    parent["kids"].append(info)
                self._layer(info, bid + side, first + di, vals[6:10])
                if ni in content_doc and b:
                    inner = snap["documents"][content_doc[ni]]
                    doc_offset[content_doc[ni]] = (b[0] + ox - inner.get("scrollOffsetX", 0) / dpr, b[1] + oy - inner.get("scrollOffsetY", 0) / dpr)
                    owner[content_doc[ni]] = info

    def _layer(self, info: dict, bid: int, di: int, style: list[str]) -> None:
        """Remember a box drawn on top of the page: a pop-up, the dimmed page behind it, a header that stays put."""
        if len(style) < 4 or not info["bounds"]:
            return
        position, pointer, color, image = style
        if position in ("fixed", "sticky"):
            info["layers"], info["clip"] = (*info["layers"], bid), None
        if not info["layers"]:
            return
        x, y, w, h = info["bounds"]
        box = (x, y, x + w, y + h) if not info["closed"] else (0, 0, 0, 0)
        if c := info["clip"]:
            box = (max(box[0], c[0]), max(box[1], c[1]), min(box[2], c[2]), min(box[3], c[3]))
        if info["cuts"] or info["closed"]:
            info["clip"] = box
        # What nothing is drawn in (it only takes the clicks) doesn't hide the page.
        drawn = image not in ("none", "") or not (color == "transparent" or re.match(r"rgba\(.*, 0\)", color)) \
            or info["tag"] in ("IMG", "VIDEO", "CANVAS", "IFRAME")
        if drawn and pointer != "none" and not info["hidden"] and box[2] - box[0] > 4 and box[3] - box[1] > 4 and di in info["paint"]:
            self.covers.append((box, di, info["paint"][di], info["layers"][-1]))

    def covered(self, info: dict, clip) -> bool:
        """Is all of it that is in view behind something else?"""
        if not self.covers or not info["bounds"]:
            return False
        x, y, w, h = info["bounds"]
        x1, y1, x2, y2 = max(x, clip[0]), max(y, clip[1]), min(x + w, clip[2]), min(y + h, clip[3])
        mine = [c for c in self.covers if c[1] in info["paint"] and c[2] > info["paint"][c[1]] and c[3] not in info["layers"]
                and c[0][0] < x2 and c[0][2] > x1 and c[0][1] < y2 and c[0][3] > y1]
        return bool(mine) and all(
            any(b[0] <= px <= b[2] and b[1] <= py <= b[3] for b, *_ in mine)
            for px, py in ((x1 + (x2 - x1) * a, y1 + (y2 - y1) * b) for a, b in ((.5, .5), (.1, .2), (.9, .2), (.1, .8), (.9, .8))))

    def get(self, bid: int | None) -> dict | None:
        return self.info.get(bid) if bid is not None else None


# ---------------------------------------------------------------- pruning

def _prop(node: dict, name: str) -> Any:
    for p in node.get("properties", []):
        if p["name"] == name:
            return p.get("value", {}).get("value")
    return None


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _intersects(b, vp) -> bool:
    x, y, w, h = b
    return w > 0 and h > 0 and x < vp[2] and y < vp[3] and x + w > vp[0] and y + h > vp[1]


def build(raw: dict, target_id: str = "", keep: set[str] | None = None) -> TreeSnapshot:
    """`keep`: nodes that get their number whatever comes before them (see the end)."""
    m = raw["metrics"]["cssVisualViewport"]
    vp = (0.0, 0.0, float(m["clientWidth"]), float(m["clientHeight"]))
    dom = DomIndex()
    nodes: dict[str, dict] = {}
    sides: dict[str, int] = {}             # frame id -> what is added to its node numbers
    iframe_to_frame: dict[int, str] = {}   # iframe element backend id -> child frame root

    def add(part: dict, m: dict, side: int, frame: dict | None) -> None:
        lv, clv = part["metrics"].get("layoutViewport", {}), part["metrics"].get("cssLayoutViewport", {})
        dpr = (lv.get("clientWidth", 1) / clv.get("clientWidth", 1)) if clv.get("clientWidth") else 1.0
        dom.add(part["snapshot"], m["pageX"], m["pageY"], dpr, side, frame)
        frame_roots: dict[str, str] = {}
        for fid, fnodes in part["frames"].items():
            sides[fid] = side
            for n in fnodes:
                key = f"{fid}:{n['nodeId']}"
                n["_key"] = key
                n["_frame"] = fid
                nodes[key] = n
            if fnodes:
                frame_roots[fid] = f"{fid}:{fnodes[0]['nodeId']}"
        docs, strings = part["snapshot"]["documents"], part["snapshot"]["strings"]
        for d in docs:
            cdi = d["nodes"].get("contentDocumentIndex", {})
            for ni, child_doc in zip(cdi.get("index", []), cdi.get("value", [])):
                fid = strings[docs[child_doc]["frameId"]] if docs[child_doc].get("frameId", -1) >= 0 else None
                if fid and fid in frame_roots:
                    iframe_to_frame[d["nodes"]["backendNodeId"][ni] + side] = frame_roots[fid]
        for inner in part.get("inner", []):
            at = dom.get(inner["at"] + side)
            if at and at["bounds"]:
                add(inner, inner["metrics"]["cssLayoutViewport"], (len(set(sides.values())) + 1) * SIDE, at)
                if inner["frames"][inner["main_frame"]]:
                    iframe_to_frame[inner["at"] + side] = f"{inner['main_frame']}:{inner['frames'][inner['main_frame']][0]['nodeId']}"
    add(raw, m, 0, None)

    def bid(node: dict) -> int | None:
        n = node.get("backendDOMNodeId")
        return None if n is None else n + sides[node["_frame"]]

    unsaid = _hidden_popup(raw, dom, nodes, bid, vp)

    lines: list[str] = []
    labels = re.split(r" [-–—|·] ", _clip(raw["title"], 80))
    elements: dict[int, Element] = {}
    pending_ctx: list[tuple[Element, dict | None]] = []
    text_buf: list[str | Element] = []   # plain text segments and inline links
    counts = {"text": 0, "above": 0, "below": 0, "dropped": 0, "kept": 0, "covered": 0}
    focused_id: list[int] = []
    front = 0   # inside something of IN_FRONT
    away = False   # inside something that is out of view
    inside: list[str] = []   # the names of the widgets it is in
    seen: list[tuple[int, str]] = []   # (how far in front, node) of everything that asked for a number

    def flush(indent: int):
        if not text_buf:
            return
        segs = list(text_buf)
        text_buf.clear()
        has_links = any(isinstance(x, Element) for x in segs)
        if counts["text"] >= MAX_TEXT_LINES * (2 if front else 1):
            for x in segs:
                if isinstance(x, Element):
                    lines.append("  " * indent + _fmt(x))
            return
        if not has_links:
            t = as_text(_clip(" ".join(segs), MAX_TEXT))  # type: ignore[arg-type]
            t = "" if FRAGMENT.match(t) else t
            prev = lines[-1].strip() if lines else ""
            if t and prev != t and not prev.endswith(f'"{t}"') and f'"{t}" (' not in prev:
                lines.append("  " * indent + t)
                counts["text"] += 1
            return
        out = []
        for x in segs:
            if isinstance(x, Element):
                out.append(f'[{x.id}]"{x.name}"')
            else:
                out.append(_clip(x, 60))
        t = " ".join(o for o in out if o)
        lines.append("  " * indent + (t if isinstance(segs[0], Element) else as_text(t)))
        counts["text"] += 1

    def closed(node: dict) -> bool:
        return bool((dom.get(bid(node)) or {}).get("closed"))

    def in_clickable_list(node: dict) -> bool:
        """A list that takes the clicks for its items: the choices of a home-made dropdown."""
        for _ in range(3):
            node = nodes.get(f"{node['_frame']}:{node.get('parentId')}")
            if node is None or not node.get("ignored"):
                break
        return node is not None and node.get("role", {}).get("value") == "list" \
            and bool((dom.get(bid(node)) or {}).get("clickable"))

    def first_text(node: dict, budget: int = 60) -> str:
        out: list[str] = []
        stack = [node]
        seen = 0
        while stack and seen < 80 and sum(len(x) for x in out) < budget:
            n = stack.pop()
            seen += 1
            if closed(n):
                continue
            r = n.get("role", {}).get("value")
            if r == "StaticText" and not n.get("ignored"):
                nm = (n.get("name") or {}).get("value", "").strip()
                if nm:
                    out.append(nm)
            if n is not node and r in INTERACTIVE and not n.get("ignored"):
                continue
            for c in reversed(n.get("childIds", [])):
                cn = nodes.get(f"{n['_frame']}:{c}")
                if cn:
                    stack.append(cn)
        return _clip(" ".join(out), budget)

    def has_interactive_desc(node: dict) -> bool:
        for k in _descendants(node, nodes, limit=300, skip=closed):
            n = nodes.get(k) or {}
            if not n.get("ignored") and n.get("role", {}).get("value") in INTERACTIVE:
                return True
        return False

    def is_inline(node: dict) -> bool:
        parent = nodes.get(f"{node['_frame']}:{node.get('parentId')}")
        if not parent:
            return False
        for c in parent.get("childIds", []):
            n = nodes.get(f"{node['_frame']}:{c}") or {}
            if n.get("role", {}).get("value") == "StaticText" and not n.get("ignored"):
                return True
        return False

    def visibility(node: dict, role: str, clip) -> tuple[bool | None, dict | None]:
        info = dom.get(bid(node))
        if not info or not info["bounds"]:
            return None, info
        b = info["bounds"]
        if role in ("checkbox", "radio", "switch") or (info["tag"] == "INPUT" and info["attrs"].get("type") in ("checkbox", "radio")):
            # Custom-styled inputs are often visually hidden behind their label;
            # treat them as visible when they sit inside the viewport.
            x, y = b[0], b[1]
            return (clip[0] - 2 <= x <= clip[2] and clip[1] - 2 <= y <= clip[3]), info
        if info["hidden"]:
            return False, info
        if not _intersects(b, clip):
            return False, info
        if role in ("link", "button") and b[2] <= 2 and b[3] <= 2:   # "Skip to content", only there for the Tab key
            info["hidden"] = True
            return False, info
        if role not in CLIPPERS and dom.covered(info, clip):
            info["covered"] = True
            return False, info
        return True, info

    def count_offscreen(info: dict | None, clip, n: int = 1):
        if info and info.get("covered"):
            counts["covered"] += n
        elif info and info["bounds"] and info["bounds"][3] > 0 and not info["hidden"]:
            if info["bounds"][1] >= clip[3]:
                counts["below"] += n
            elif info["bounds"][1] + info["bounds"][3] <= clip[1]:
                counts["above"] += n

    def someones(node: dict) -> bool:
        """In a list, a table or a chat's messages: what is written there doesn't say where you are."""
        while node is not None:
            if node.get("role", {}).get("value") in ("listitem", "row", "log", "feed"):
                return True
            node = nodes.get(f"{node['_frame']}:{node.get('parentId')}")
        return False

    def sorted_way(node: dict) -> str | None:
        """How a table is sorted now, told on the column's heading."""
        for _ in range(4):
            if node is None:
                return None
            way = ((dom.get(bid(node)) or {}).get("attrs") or {}).get("aria-sort")
            if way or node.get("role", {}).get("value") == "columnheader":
                return way if way in ("ascending", "descending") else None
            node = nodes.get(f"{node['_frame']}:{node.get('parentId')}")
        return None

    def make_element(node: dict, role: str, label: str, info: dict | None) -> Element | None:
        seen.append((0 if _prop(node, "focused") else front or 9, node["_key"]))
        kept = keep or set()
        room = MAX_ELEMENTS if node["_key"] in kept else MAX_ELEMENTS - len(kept) + counts["kept"]
        counts["kept"] += node["_key"] in kept
        if len(elements) >= room:
            counts["dropped"] += 1
            return None
        eid = len(elements) + 1
        attrs = (info or {}).get("attrs", {})
        sensitive = attrs.get("type", "").lower() == "password" or any(
            w.startswith("cc-") or w == "one-time-code" for w in attrs.get("autocomplete", "").lower().split())
        value = (node.get("value") or {}).get("value")
        value = None if value is None else str(value)
        if sensitive:
            value = "••••" if value else ""
        states = []
        if way := sorted_way(node):
            states.append(f"sorted {way}")
        for p in STATE_PROPS:
            v = _prop(node, p)
            if v in (None, False, "false", ""):
                continue
            if p == "selected" and role == "option" and info and info["tag"] != "OPTION" \
                    and attrs.get("aria-selected") != "true":
                p = "highlighted"   # only where the arrow keys are; the browser calls that selected too
            states.append(p if v in (True, "true") else f"{p}={v}")
            if p == "focused":
                focused_id.append(eid)
        if sensitive:
            states.append("password" if attrs.get("type") == "password" else "sensitive")
        options = None
        if info and info["tag"] == "SELECT":
            opts = [((nodes.get(k) or {}).get("name") or {}).get("value", "") for k in _descendants(node, nodes)
                    if (nodes.get(k) or {}).get("role", {}).get("value") in ("MenuListOption", "option")]
            options = [o for o in opts if o][:12]
        el = Element(eid, role, _clip(label, MAX_NAME), value, states, None,
                     int(node.get("backendDOMNodeId") or 0), node["_frame"],
                     (info or {}).get("bounds"), sensitive, options)
        elements[eid] = el
        return el

    def walk(key: str, indent: int, clip, in_widget: bool, ctx: list[dict]):
        nonlocal front, away
        node = nodes.get(key)
        if node is None:
            return
        role = (node.get("role") or {}).get("value", "")
        if role in SKIP:
            return
        if not front and role in IN_FRONT and not node.get("ignored"):
            front = IN_FRONT[role]
            walk(key, indent, clip, in_widget, ctx)
            front = 0
            return
        if bid(node) in iframe_to_frame:
            child_root = iframe_to_frame.pop(bid(node))
            flush(indent)
            box = (dom.get(bid(node)) or {}).get("bounds")
            if box and _intersects(box, clip):   # its page goes on below its box
                clip = (max(clip[0], box[0]), max(clip[1], box[1]), min(clip[2], box[0] + box[2]), min(clip[3], box[1] + box[3]))
            walk(child_root, indent, clip, in_widget, ctx)
            return
        ignored = node.get("ignored", False)
        name = ((node.get("name") or {}).get("value") or "").strip()
        vis, info = visibility(node, role, clip)
        children = [f"{node['_frame']}:{c}" for c in node.get("childIds", [])]

        if closed(node):
            return
        # Scroll containers clip their descendants.
        child_clip = clip
        if info and info["bounds"] and info["tag"] not in ("HTML", "BODY") and (ignored or role in CLIPPERS) \
                and info["cuts"]:
            b = info["bounds"]
            cc = (max(clip[0], b[0]), max(clip[1], b[1]),
                  min(clip[2], b[0] + b[2]), min(clip[3], b[1] + b[3]))
            if cc[2] > cc[0] and cc[3] > cc[1]:
                child_clip = cc
            elif min(b[2:]) < 1 and role not in ("document", "main"):
                return   # folded up: a closed part of a menu, an accordion
        if ignored:
            for c in children:
                walk(c, indent, child_clip, in_widget, ctx)
            return

        if role == "StaticText":
            if not in_widget and vis is not False and name and not (vis is None and away):
                text_buf.append(name)
            return

        clickable_generic = (
            (role in ("generic", "image", "img", "listitem", "row", "cell", "gridcell")
             or role not in INTERACTIVE and (info or {}).get("tag") in ("A", "BUTTON"))
            and not in_widget and info is not None and info["bounds"] is not None
            and (info["clickable"] or (role == "listitem" and in_clickable_list(node))
                 or info["hand"] and not info["hand_above"])   # the page listens for its clicks higher up
            and info["bounds"][2] * info["bounds"][3] < 0.25 * vp[2] * vp[3]
            and not has_interactive_desc(node)
        )

        # A small picture with a name is mostly an icon to use, and its menu may only open under the pointer.
        icon = role in ("image", "img") and name and vis and not in_widget and info["tag"] not in ("IMG", "svg") \
            and max(info["bounds"][2:]) <= 64 and bool(info["attrs"].get("aria-label"))

        # Something you can tab to but that says nothing about itself: a home-made slider's handle.
        handle = role in ("generic", "none", "group") and vis and not in_widget \
            and info["attrs"].get("tabindex") == "0" and info["bounds"][2] * info["bounds"][3] < 2500 \
            and not name and not first_text(node) and not has_interactive_desc(node)
        if handle:
            el = make_element(node, "handle", " ".join(re.findall(r"[a-z]{4,}", info["attrs"].get("class", "").lower())[:3]), info)
            if el is not None:
                flush(indent)
                lines.append("  " * indent + _fmt(el))
            return

        # An editor that doesn't say it is one: only the page's own mark that it can be written in.
        editor = role not in INTERACTIVE and not in_widget and info is not None and info["bounds"] is not None \
            and info["attrs"].get("contenteditable", "false") in ("", "true", "plaintext-only")
        if editor:
            role, clickable_generic = "textbox", False
            node["value"] = {"value": first_text(node, 300)}
            name = name or info["attrs"].get("data-placeholder") or "text editor"

        if role in INTERACTIVE or clickable_generic or icon:
            if role == "MenuListOption" or (role == "option" and in_widget and vis is None):
                return   # the browser's own dropdown: its choices are in options=[...]
            if vis is False or (vis is None and away):
                count_offscreen(info, clip)
                return
            label = name if not clickable_generic else (name or first_text(node))
            if clickable_generic and not label:
                for c in children:   # a slider's track: its handle is inside
                    walk(c, indent, child_clip, in_widget, ctx)
                return
            if role == "link" and CITATION.match(label):
                return
            if role == "link" and FRAGMENT.match(label):
                return  # ")" or "(" left over from a link split around other links
            if in_widget and role in ("link", "button") and [label] == inside[-1:]:
                for c in children:
                    walk(c, indent, child_clip, True, ctx)
                return
            el = make_element(node, "clickable" if clickable_generic else role, label if re.search(r"\w", label) else _made_name(info) or label, info)
            if el is None:
                for c in children:   # a list that's open inside it can still be kept
                    walk(c, indent, child_clip, True, ctx)
                return
            pending_ctx.append((el, ctx[-1] if ctx else None))
            if role == "link" and not in_widget and is_inline(node) and not has_interactive_desc(node):
                text_buf.append(el)
                return
            flush(indent)
            lines.append("  " * indent + _fmt(el))
            inside.append(label)
            for c in children:  # only nested widgets get emitted below a widget
                walk(c, indent + 1, child_clip, True, ctx)
            inside.pop()
            flush(indent + 1)
            return

        # <html>/<body> boxes are often only one window tall (height: 100%) while the page
        # overflows them: culling by their box blanked the screen once scrolled past it.
        if vis is False and role not in ("RootWebArea", "WebArea") and (info or {}).get("tag") not in ("HTML", "BODY"):
            # What sticks out of it can still be in view: an app box one window tall, a bar that stays put.
            if info and info["bounds"] and info["bounds"][2] > 0 and info["bounds"][3] > 0 and (info["cuts"] or info["hidden"]):
                n_int = sum(1 for k in _descendants(node, nodes)
                            if (nodes.get(k) or {}).get("role", {}).get("value") in INTERACTIVE
                            and not (nodes.get(k) or {}).get("ignored"))
                count_offscreen(info, clip, n_int)
                return
            if not away and info and info["bounds"] and info["bounds"][2] > 0 and info["bounds"][3] > 0:
                away = True
                walk(key, indent, clip, in_widget, ctx)
                away = False
                return

        if role == "heading":
            flush(indent)
            level = _prop(node, "level")
            text = _clip(name or first_text(node), MAX_TEXT)
            if text and vis is not False and not in_widget:
                lines.append("  " * indent + ("#" * int(level or 2)) + " " + text)
                if not someones(node):
                    labels.append(text)
            for c in children:
                walk(c, indent, child_clip, True, ctx)  # nested links still emitted; text suppressed
            return

        if role in ("image", "img"):
            if name and vis and not in_widget:
                flush(indent)
                lines.append("  " * indent + f'image "{_clip(name, MAX_NAME)}"')
            return

        # A named box too ("Video Player"), and the page's own header: both can have a "Settings".
        new_ctx = ctx + [node] if role in CONTEXT_ROLES or role == "banner" or (name and role == "generic") else ctx
        sub_indent = indent
        is_section = role in SECTIONS and vis is not False and not in_widget
        if is_section:
            flush(indent)
            lines.append("  " * indent + (f'{role} "{_clip(name, MAX_NAME)}":' if name else f"{role}:"))
            sub_indent = indent + 1
            if name and role == "dialog" and not someones(node):
                labels.append(_clip(name, MAX_NAME))
        block = role in BLOCKS
        if block:
            flush(indent)
        # What a list has scrolled out of its own box is said right there, with how to get to it.
        inner = role in ("list", "listbox", "menu", "tree") and child_clip != clip
        first, below = len(elements) + 1, counts["below"]
        if role == "row":
            lines.append(ROW)
        for c in children:
            walk(c, sub_indent, child_clip, in_widget, new_ctx)
        if block or is_section:
            flush(sub_indent)
        if role == "row":
            lines.pop() if lines[-1] == ROW else lines.append(ROW_END)
        if inner and counts["below"] > below and len(elements) >= first:
            lines.append("  " * sub_indent + f"--- {counts['below'] - below} more elements below in this list: "
                         f"find, or scroll [{first}] down ---")
            counts["below"] = below
        if is_section and lines and lines[-1].endswith(":"):
            lines.pop()  # empty section

    if raw["frames"].get(raw["main_frame"]):
        walk(raw["frames"][raw["main_frame"]][0]["_key"], 0, vp, False, [])
    if unsaid:
        walk(unsaid, 0, vp, False, [])
    flush(0)
    if counts["dropped"] and keep is None:
        keep = {k for rank, k in sorted(seen, key=lambda s: s[0])[:MAX_IN_FRONT] if rank < 9}
        if keep:
            return build(raw, target_id, keep)

    _assign_context(pending_ctx, first_text)
    # Re-render element lines now that contexts are known.
    by_prefix = {f"[{e.id}] ": e for e in elements.values()}
    for i, ln in enumerate(lines):
        stripped = ln.lstrip(" ")
        if stripped.startswith("["):
            pref = stripped.split(" ", 1)[0] + " "
            el = by_prefix.get(pref)
            if el:
                lines[i] = ln[: len(ln) - len(stripped)] + _fmt(el)

    lines = _join_rows(_tidy(lines, elements))

    u = urlsplit(raw["url"])
    where = u.path + (f"?{u.query}" if u.query else "")   # page 2 of a list differs only here
    header = [f'Page: "{_clip(raw["title"], 80)}" | {u.netloc}{_clip(where, 80)}']
    if focused_id:
        header.append(f"Focused: [{focused_id[-1]}]")
    footer = []
    if counts["above"]:
        footer.append(f"--- {counts['above']} more interactive elements above (scroll up) ---")
    if counts["below"]:
        footer.append(f"--- {counts['below']} more interactive elements below (scroll down) ---")
    if counts["covered"]:
        footer.append(f"--- {counts['covered']} more interactive elements are behind what is in front of the page ---")
    if counts["dropped"]:
        footer.append(f"--- {counts['dropped']} more elements omitted (too many) ---")
    inner = lambda part: [f for i in part.get("inner", []) for f in (i["main_frame"], *inner(i))]
    return TreeSnapshot(raw["url"], raw["title"], target_id, header + lines + footer, elements, labels=labels, frames=inner(raw))


_NOT_A_NAME = re.compile(r"icons?|buttons?|btns?|inputs?|fields?|text|wrapper|container|root|primary|secondary|default|outline|"
                         r"small|medium|large|solid|regular|svg|headlessui|radix")
# Classes are mostly about looks; these say what the icon or button is: "fa-trash", "icon-search", "close-btn".
_ICON_CLASS = re.compile(r"(?<![^\W_])(?:icons?|fa|bi|mdi|glyphicon|lucide|btn|button)[-_]+([a-z][a-z_-]+)|([a-z][a-z-]*?)[-_]*(?:icon|btn|button)(?![a-z])", re.I)


def _made_name(info: dict | None) -> str:
    """For an icon or a field without a name: what its title or the page's own names for it say it is ("trash")."""
    parts = [info] if info else []
    for p in parts:
        parts += p["kids"][:max(0, 6 - len(parts))]
    attrs = [p["attrs"] for p in parts]
    for a in attrs:
        for key in ("title", "placeholder", "aria-placeholder", "data-tooltip", "alt"):
            if said := (a.get(key) or "").strip():
                return said
    words: list[str] = []
    for a in attrs:
        for key in ("name", "id", "data-icon", "data-testid", "class"):
            said = a.get(key) or ""
            if key == "class":
                only = re.fullmatch(r"\s*[a-z]{2,3}-([a-z][a-z-]+)\s*", said)   # "ql-bold" and nothing else
                said = only[1] if only else " ".join(x or y for x, y in _ICON_CLASS.findall(said))
            split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", said)
            words += [w for w in re.findall(r"(?<![^\W_])[a-z]{3,}(?![^\W_])", split.lower().replace("_", " "))
                      if not _NOT_A_NAME.fullmatch(w) and w not in words]
    return " ".join(words[:3])


_TAG_ROLES = {"BUTTON": "button", "SELECT": "combobox", "TEXTAREA": "textbox", "INPUT": "textbox", "IMG": "image",
              **{f"H{i}": "heading" for i in range(1, 7)}}
_INPUT_ROLES = {"checkbox": "checkbox", "radio": "radio", "button": "button", "submit": "button", "image": "button"}


def _hidden_popup(raw: dict, dom: DomIndex, nodes: dict[str, dict], bid, vp) -> str | None:
    """A pop-up over the middle of the page that is marked as hidden from screen readers though everyone sees it, as
    some cookie notices are: the accessibility tree then has neither it nor the page behind it. Its nodes are made
    here from the page itself. Returns the first one's key."""
    x, y = vp[2] / 2, vp[3] / 2
    over = [c for c in dom.covers if c[1] == 0 and c[0][0] <= x <= c[0][2] and c[0][1] <= y <= c[0][3]]
    if not over:
        return None
    root = max(over, key=lambda c: c[2])[3]
    for n in nodes.values():
        if not n.get("ignored") and n.get("role", {}).get("value") in INTERACTIVE and root in (dom.get(bid(n)) or {}).get("layers", ()):
            return None
    d, s, fid = raw["snapshot"]["documents"][0]["nodes"], raw["snapshot"]["strings"], raw["main_frame"]
    made: dict[int, dict] = {}
    for ni, b in enumerate(d["backendNodeId"]):
        info = dom.info[b]
        if root not in info["layers"] or not info["bounds"]:
            continue
        get = info["attrs"].get
        role = "StaticText" if info["tag"] == "#text" else get("role") or _TAG_ROLES.get(info["tag"], "generic")
        if info["tag"] == "INPUT":
            role = _INPUT_ROLES.get(get("type"), role)
        elif info["tag"] == "A" and get("href") and not get("role"):
            role = "link"
        name = s[d["nodeValue"][ni]] if role == "StaticText" else get("aria-label") or get("alt") or get("title") or get("placeholder") or ""
        made[ni] = {"nodeId": f"dom{b}", "_key": f"{fid}:dom{b}", "_frame": fid, "role": {"value": role}, "name": {"value": name},
                    "backendDOMNodeId": b, "childIds": [], "properties": [{"name": "level", "value": {"value": info["tag"][1:]}}] if role == "heading" else []}
        if up := made.get(d["parentIndex"][ni]):
            up["childIds"].append(f"dom{b}")
            made[ni]["parentId"] = up["nodeId"]
    nodes.update({n["_key"]: n for n in made.values()})
    for n in made.values():   # called by what is written in it
        if n["role"]["value"] in INTERACTIVE and not n["name"]["value"]:
            n["name"]["value"] = " ".join(nodes[k]["name"]["value"] for k in _descendants(n, nodes) if nodes[k]["role"]["value"] == "StaticText")
    return next(iter(made.values()))["_key"] if made else None


def _descendants(node: dict, nodes: dict[str, dict], limit: int = 2000, skip=lambda n: False):
    stack = [f"{node['_frame']}:{c}" for c in reversed(node.get("childIds", []))]
    seen = 0
    while stack and seen < limit:
        k = stack.pop()
        seen += 1
        yield k
        n = nodes.get(k)
        if n and not skip(n):
            stack.extend(f"{n['_frame']}:{c}" for c in reversed(n.get("childIds", [])))


def _assign_context(pending: list[tuple[Element, dict | None]], first_text) -> None:
    """Give context labels only to elements whose (role, name) is ambiguous."""
    groups: dict[tuple[str, str], list[tuple[Element, dict | None]]] = {}
    for el, ctx in pending:
        groups.setdefault((el.role, el.name), []).append((el, ctx))
    for (_role, _name), items in groups.items():
        if len(items) < 2:
            continue
        for el, ctx in items:
            if ctx is None:
                continue
            label = ((ctx.get("name") or {}).get("value") or "").strip()
            if not label or label == el.name:
                label = "page header" if ctx["role"]["value"] == "banner" else first_text(ctx)
            if label and not _same_text(label, el.name):
                el.context = _clip(label, 30)


def _same_text(a: str, b: str) -> bool:
    """True when one is the other, or a clipped start of it (no information added)."""
    a, b = a.strip().rstrip("…").strip(), b.strip().rstrip("…").strip()
    return a == b or (len(a) >= 8 and b.startswith(a)) or (len(b) >= 8 and a.startswith(b))


ROW, ROW_END = "\x02", "\x03"   # around the lines of a table's row, until they are joined
MAX_ROW = 600


def _join_rows(lines: list[str]) -> list[str]:
    """A table's row on one line. With each cell on its own, nothing said which email "3:41 PM" belongs
    to, and "open the newest email" opened another one. Rows that hold more than cells stay as they are."""
    out: list[str] = []
    starts: list[int] = []
    for ln in lines:
        if ln == ROW:
            starts.append(len(out))
        elif ln == ROW_END:
            at = starts.pop()
            cells = [c.strip() for c in out[at:]]
            if len(cells) > 1 and sum(map(len, cells)) < MAX_ROW and not any(c.endswith(":") or c.startswith(("#", "---")) for c in cells):
                indent = out[at][: len(out[at]) - len(out[at].lstrip(" "))]
                out[at:] = [indent + " · ".join(cells)]
        else:
            out.append(ln)
    return out


_EL_LINE = re.compile(r'^\s*\[(\d+)\] ')
FRAGMENT = re.compile(r'^[\s()\[\]{},.;:·|-]*$')


def _tidy(lines: list[str], elements: dict[int, Element]) -> list[str]:
    """Drop label lines that just repeat the next element's name, and context
    labels that repeat a text line printed right above the element."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        m_next = _EL_LINE.match(nxt)
        if not _EL_LINE.match(ln) and m_next:
            el = elements.get(int(m_next.group(1)))
            said = ln.strip().lstrip("#").rstrip(":*").strip()   # also a heading that is a link itself
            if el and said and (said == el.name or ln.lstrip().startswith("#") and _same_text(said, el.name)):
                i += 1
                continue
            # A row: a text line followed by its buttons, each labelled with that same text.
            # Print it once: `Ada Lovelace 1: [1] button "Call" · [2] button "Message"`.
            row = ln.strip()
            members = []
            j = i + 1
            while j < len(lines) and (m := _EL_LINE.match(lines[j])):
                e = elements.get(int(m.group(1)))
                if e is None or not e.context or e.context != _clip(row, 30):
                    break
                members.append(e)
                j += 1
            if members and not row.endswith(":"):
                indent = ln[: len(ln) - len(ln.lstrip(" "))]
                out.append(indent + row + ": " + " · ".join(_fmt(e, context=False) for e in members))
                i = j
                continue
        out.append(ln)
        i += 1
    return out


_TEXT_ROLES = {"textbox", "searchbox", "combobox", "textarea"}


def _field_text(v: str, n: int = 300) -> str:
    v = " ".join(v.split())
    return v if len(v) <= n else v[: n // 3] + " … " + v[-(2 * n // 3):]  # start and the end, where the cursor usually is


def _fmt(el: Element, context: bool = True) -> str:
    s = f'[{el.id}] {el.role} "{el.name}"'
    if el.value is not None and el.role not in ("link", "button", "tab", "menuitem"):
        # Text fields get room: a half-written message or prompt must be readable, not "Hi, I wante…".
        s += f' value="{_field_text(el.value) if el.role in _TEXT_ROLES else _clip(el.value, 60)}"'
    if el.options:
        s += " options=[" + ", ".join(_clip(o, 25) for o in el.options) + "]"
    if el.states:
        s += " (" + ", ".join(el.states) + ")"
    if el.context and context:
        s += f" (in: {el.context})"
    return s


def save_raw(raw: dict, path: str) -> None:
    import gzip
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "wt") as f:
        json.dump(raw, f)


def load_raw(path: str) -> dict:
    import gzip
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as f:
        return json.load(f)
