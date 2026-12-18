"""Fetch a page's accessibility tree over CDP, prune it, and serialize it
into the compact text the LLM sees.

Pipeline: Accessibility.getFullAXTree (per frame) + DOMSnapshot (bounds,
attributes, clickability) -> walk with visibility culling, container
flattening, role whitelisting -> numbered elements + text lines.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .cdp import Page

INTERACTIVE = {
    "button", "link", "textbox", "searchbox", "combobox", "checkbox", "radio", "switch",
    "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "slider", "spinbutton",
    "treeitem", "ListBoxOption", "MenuItem", "PopUpButton", "ToggleButton", "textField",
    "DisclosureTriangle", "colorwell", "Date", "DateTime", "InputTime",
}
# Roles whose descendants are never shown separately (their name already says it).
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
SKIP = {"InlineTextBox", "ListMarker", "LineBreak"}
STATE_PROPS = ("focused", "checked", "pressed", "expanded", "selected", "disabled", "required",
               "invalid", "readonly", "haspopup", "multiselectable")

MAX_ELEMENTS = 150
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
    above: int = 0
    below: int = 0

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

async def fetch_raw(page: Page) -> dict:
    """Everything needed for pruning, in one dict (also what fixtures store)."""
    t0 = time.perf_counter()
    await page.send("Accessibility.enable")
    frame_tree, metrics = await asyncio.gather(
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
        except Exception:  # noqa: BLE001  (cross-process frames are not reachable here)
            return fid, []

    ax_task = asyncio.gather(*(ax_for(f) for f in frame_ids))
    snap_task = page.send("DOMSnapshot.captureSnapshot", {
        "computedStyles": ["visibility", "opacity"], "includeDOMRects": True})
    ax_frames, snap = await asyncio.gather(ax_task, snap_task)
    t1 = time.perf_counter()
    info = await page.evaluate("[location.href, document.title]")
    return {
        "url": info[0] if info else page.url, "title": info[1] if info else page.title,
        "main_frame": frame_ids[0], "frames": {fid: nodes for fid, nodes in ax_frames},
        "snapshot": snap, "metrics": metrics, "fetch_ms": (t1 - t0) * 1000,
    }


async def snapshot(page: Page) -> TreeSnapshot:
    raw = await fetch_raw(page)
    t0 = time.perf_counter()
    snap = build(raw, target_id=page.target_id)
    snap.timings = {"fetch_ms": round(raw["fetch_ms"], 1),
                    "prune_ms": round((time.perf_counter() - t0) * 1000, 1)}
    return snap


# ---------------------------------------------------------------- snapshot index

class DomIndex:
    """backendNodeId -> bounds / attributes / clickability, across documents."""

    def __init__(self, snap: dict, scroll_x: float, scroll_y: float, dpr: float = 1.0):
        self.strings = snap["strings"]
        self.info: dict[int, dict] = {}
        self.frame_offsets: dict[str, tuple[float, float]] = {}
        docs = snap["documents"]
        s = self.strings
        # Document offsets: a child document is placed at its <iframe>'s box.
        doc_offset = {0: (0.0, 0.0)}
        for di, d in enumerate(docs):
            nodes, layout = d["nodes"], d["layout"]
            bounds_by_node = {ni: layout["bounds"][li] for li, ni in enumerate(layout["nodeIndex"])}
            styles_by_node = {ni: layout["styles"][li] for li, ni in enumerate(layout["nodeIndex"])}
            clickable = set(nodes.get("isClickable", {}).get("index", []))
            content_doc = dict(zip(nodes.get("contentDocumentIndex", {}).get("index", []),
                                   nodes.get("contentDocumentIndex", {}).get("value", [])))
            ox, oy = doc_offset.get(di, (0.0, 0.0))
            for ni, bid in enumerate(nodes["backendNodeId"]):
                attrs_raw = nodes["attributes"][ni] if ni < len(nodes["attributes"]) else []
                attrs = {s[attrs_raw[i]]: s[attrs_raw[i + 1]] for i in range(0, len(attrs_raw) - 1, 2)}
                b = bounds_by_node.get(ni)
                if b and dpr != 1.0:
                    b = [v / dpr for v in b]
                st = styles_by_node.get(ni)
                hidden = False
                if st:
                    vals = [s[x] if x >= 0 else "" for x in st]
                    hidden = (len(vals) > 0 and vals[0] == "hidden") or (len(vals) > 1 and vals[1] == "0")
                self.info[bid] = {
                    "bounds": [b[0] + ox - scroll_x, b[1] + oy - scroll_y, b[2], b[3]] if b else None,
                    "attrs": attrs, "clickable": ni in clickable, "hidden": hidden,
                    "tag": s[nodes["nodeName"][ni]],
                }
                if ni in content_doc and b:
                    doc_offset[content_doc[ni]] = (b[0] + ox, b[1] + oy)
            fid = s[d["frameId"]] if d.get("frameId", -1) >= 0 else None
            if fid:
                self.frame_offsets[fid] = doc_offset.get(di, (0.0, 0.0))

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
    return w > 0 and h > 0 and x < vp[2] and y < vp[3] and x + w > 0 and y + h > 0


def build(raw: dict, target_id: str = "") -> TreeSnapshot:
    m = raw["metrics"]["cssVisualViewport"]
    vp = (0.0, 0.0, float(m["clientWidth"]), float(m["clientHeight"]))
    lv, clv = raw["metrics"].get("layoutViewport", {}), raw["metrics"].get("cssLayoutViewport", {})
    dpr = (lv.get("clientWidth", 1) / clv.get("clientWidth", 1)) if clv.get("clientWidth") else 1.0
    dom = DomIndex(raw["snapshot"], m["pageX"], m["pageY"], dpr)

    nodes: dict[str, dict] = {}
    frame_roots: dict[str, str] = {}
    for fid, fnodes in raw["frames"].items():
        for n in fnodes:
            key = f"{fid}:{n['nodeId']}"
            n["_key"] = key
            n["_frame"] = fid
            nodes[key] = n
        if fnodes:
            frame_roots[fid] = f"{fid}:{fnodes[0]['nodeId']}"
    # iframe element backend id -> child frame root
    iframe_to_frame: dict[int, str] = {}
    for d in raw["snapshot"]["documents"]:
        cdi = d["nodes"].get("contentDocumentIndex", {})
        for ni, child_doc in zip(cdi.get("index", []), cdi.get("value", [])):
            cd = raw["snapshot"]["documents"][child_doc]
            fid = raw["snapshot"]["strings"][cd["frameId"]] if cd.get("frameId", -1) >= 0 else None
            if fid and fid in frame_roots:
                iframe_to_frame[d["nodes"]["backendNodeId"][ni]] = frame_roots[fid]

    lines: list[str] = []
    elements: dict[int, Element] = {}
    pending_ctx: list[tuple[Element, dict | None]] = []
    text_buf: list[str | Element] = []   # plain text segments and inline links
    counts = {"text": 0, "above": 0, "below": 0, "dropped": 0}
    focused_id: list[int] = []

    def flush(indent: int):
        if not text_buf:
            return
        segs = list(text_buf)
        text_buf.clear()
        has_links = any(isinstance(x, Element) for x in segs)
        if counts["text"] >= MAX_TEXT_LINES:
            for x in segs:
                if isinstance(x, Element):
                    lines.append("  " * indent + _fmt(x))
            return
        if not has_links:
            t = _clip(" ".join(segs), MAX_TEXT)  # type: ignore[arg-type]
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
        lines.append("  " * indent + " ".join(o for o in out if o))
        counts["text"] += 1

    def first_text(node: dict, budget: int = 60) -> str:
        out: list[str] = []
        stack = [node]
        seen = 0
        while stack and seen < 80 and sum(len(x) for x in out) < budget:
            n = stack.pop()
            seen += 1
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
        for k in _descendants(node, nodes, limit=300):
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
        info = dom.get(node.get("backendDOMNodeId"))
        if not info or not info["bounds"]:
            return None, info
        b = info["bounds"]
        if role in ("checkbox", "radio", "switch"):
            # Custom-styled inputs are often visually hidden behind their label;
            # treat them as visible when they sit inside the viewport.
            x, y = b[0], b[1]
            return (clip[0] - 2 <= x <= clip[2] and clip[1] - 2 <= y <= clip[3]), info
        if info["hidden"]:
            return False, info
        return _intersects(b, clip), info

    def count_offscreen(info: dict | None, clip, n: int = 1):
        if info and info["bounds"] and info["bounds"][3] > 0:
            if info["bounds"][1] >= clip[3]:
                counts["below"] += n
            elif info["bounds"][1] + info["bounds"][3] <= clip[1]:
                counts["above"] += n

    def make_element(node: dict, role: str, label: str, info: dict | None) -> Element | None:
        if len(elements) >= MAX_ELEMENTS:
            counts["dropped"] += 1
            return None
        eid = len(elements) + 1
        while eid in elements:
            eid += 1
        attrs = (info or {}).get("attrs", {})
        sensitive = attrs.get("type") == "password" or attrs.get("autocomplete", "").startswith("cc-")
        value = (node.get("value") or {}).get("value")
        value = None if value is None else str(value)
        if sensitive:
            value = "••••" if value else ""
        states = []
        for p in STATE_PROPS:
            v = _prop(node, p)
            if v in (None, False, "false", ""):
                continue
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
        node = nodes.get(key)
        if node is None:
            return
        role = (node.get("role") or {}).get("value", "")
        if role in SKIP:
            return
        bid = node.get("backendDOMNodeId")
        if bid is not None and bid in iframe_to_frame:
            child_root = iframe_to_frame.pop(bid)
            flush(indent)
            walk(child_root, indent, clip, in_widget, ctx)
            return
        ignored = node.get("ignored", False)
        name = ((node.get("name") or {}).get("value") or "").strip()
        vis, info = visibility(node, role, clip)
        children = [f"{node['_frame']}:{c}" for c in node.get("childIds", [])]

        if ignored:
            for c in children:
                walk(c, indent, clip, in_widget, ctx)
            return

        # Scroll containers clip their descendants.
        child_clip = clip
        if info and info["bounds"] and info["tag"] not in ("HTML", "BODY") and role in CLIPPERS:
            b = info["bounds"]
            cc = (max(clip[0], b[0]), max(clip[1], b[1]),
                  min(clip[2], b[0] + b[2]), min(clip[3], b[1] + b[3]))
            if cc[2] > cc[0] and cc[3] > cc[1]:
                child_clip = cc

        if role == "StaticText":
            if not in_widget and vis is not False and name:
                text_buf.append(name)
            return

        clickable_generic = (
            role in ("generic", "image", "img", "listitem", "row", "cell", "gridcell")
            and not in_widget and info is not None and info["clickable"] and info["bounds"] is not None
            and info["bounds"][2] * info["bounds"][3] < 0.25 * vp[2] * vp[3]
            and not has_interactive_desc(node)
        )

        if role in INTERACTIVE or clickable_generic:
            if role == "MenuListOption" or (role == "option" and in_widget):
                return
            if vis is False:
                count_offscreen(info, clip)
                return
            label = name if not clickable_generic else (name or first_text(node))
            if clickable_generic and not label:
                return
            if role == "link" and CITATION.match(label):
                return
            if role == "link" and FRAGMENT.match(label):
                return  # ")" or "(" left over from a link split around other links
            el = make_element(node, "clickable" if clickable_generic else role, label, info)
            if el is None:
                return
            pending_ctx.append((el, ctx[-1] if ctx else None))
            if role == "link" and not in_widget and is_inline(node) and not has_interactive_desc(node):
                text_buf.append(el)
                return
            flush(indent)
            lines.append("  " * indent + _fmt(el))
            for c in children:  # only nested widgets get emitted below a widget
                walk(c, indent + 1, child_clip, True, ctx)
            flush(indent + 1)
            return

        # <html>/<body> boxes are often only one window tall (height: 100%) while the page
        # overflows them: culling by their box blanked the screen once scrolled past it.
        if vis is False and role not in ("RootWebArea", "WebArea") and (info or {}).get("tag") not in ("HTML", "BODY"):
            if info and info["bounds"] and info["bounds"][2] > 0 and info["bounds"][3] > 0:
                n_int = sum(1 for k in _descendants(node, nodes)
                            if (nodes.get(k) or {}).get("role", {}).get("value") in INTERACTIVE
                            and not (nodes.get(k) or {}).get("ignored"))
                count_offscreen(info, clip, n_int)
                return

        if role == "heading":
            flush(indent)
            level = _prop(node, "level")
            text = _clip(name or first_text(node), MAX_TEXT)
            if text and vis is not False and not in_widget:
                lines.append("  " * indent + ("#" * int(level or 2)) + " " + text)
            for c in children:
                walk(c, indent, child_clip, True, ctx)  # nested links still emitted; text suppressed
            return

        if role in ("image", "img"):
            if name and vis and not in_widget:
                flush(indent)
                lines.append("  " * indent + f'image "{_clip(name, MAX_NAME)}"')
            return

        new_ctx = ctx + [node] if role in CONTEXT_ROLES else ctx
        sub_indent = indent
        is_section = role in SECTIONS and vis is not False and not in_widget
        if is_section:
            flush(indent)
            lines.append("  " * indent + (f'{role} "{_clip(name, MAX_NAME)}":' if name else f"{role}:"))
            sub_indent = indent + 1
        block = role in BLOCKS
        if block:
            flush(indent)
        for c in children:
            walk(c, sub_indent, child_clip, in_widget, new_ctx)
        if block or is_section:
            flush(sub_indent)
        if is_section and lines and lines[-1].endswith(":"):
            lines.pop()  # empty section

    main_root = frame_roots.get(raw["main_frame"])
    if main_root:
        walk(main_root, 0, vp, False, [])
    flush(0)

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

    lines = _tidy(lines, elements)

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
    if counts["dropped"]:
        footer.append(f"--- {counts['dropped']} more elements omitted (too many) ---")
    snap = TreeSnapshot(raw["url"], raw["title"], target_id, header + lines + footer, elements)
    snap.above, snap.below = counts["above"], counts["below"]
    return snap


def _descendants(node: dict, nodes: dict[str, dict], limit: int = 2000):
    stack = [f"{node['_frame']}:{c}" for c in reversed(node.get("childIds", []))]
    seen = 0
    while stack and seen < limit:
        k = stack.pop()
        seen += 1
        yield k
        n = nodes.get(k)
        if n:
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
                label = first_text(ctx)
            if label and not _same_text(label, el.name):
                el.context = _clip(label, 30)


def _same_text(a: str, b: str) -> bool:
    """True when one is the other, or a clipped start of it (no information added)."""
    a, b = a.strip().rstrip("…").strip(), b.strip().rstrip("…").strip()
    return a == b or (len(a) >= 8 and b.startswith(a)) or (len(b) >= 8 and a.startswith(b))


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
            if el and ln.strip() and ln.strip().rstrip(":*").strip() == el.name:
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
