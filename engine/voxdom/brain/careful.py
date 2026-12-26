"""Not losing the user's things and not doing something twice: what a question on the screen says, and
whether what was asked for is so already."""
from __future__ import annotations

import re

from .recipient import sounds_alike

_ID = re.compile(r"\[\d+\]\s?")
_FOCUS = re.compile(r"\s?\(focused\)|\bfocused,?\s?")
_TIME = re.compile(r"\b\d{1,2}(?::\d\d)+\b")
_ASKING = re.compile(r"^(?:dialog|alertdialog|alert|sheet|popover|system dialog)\b.*:$")
_ELEMENT = re.compile(r"^\s*(?:\S.*: )?\[\d+\] ")
_FIELDS = {"textbox", "textarea", "textfield", "combobox", "searchbox", "searchfield", "spinbutton"}
_HEADER = ("Page:", "App:", "Tabs:", "Menus:", "Shortcuts:", "Media:", "Focused:", "Every element also")
AROUND = 8          # lines of a question that isn't in a dialog, on either side of the button
SMALL = 25          # a whole screen of at most so many lines may be nothing but a question
MAX_LOOK = 40       # of the new buttons on a screen, looked at for a question
ANSWERS = 4         # a question has at most so many buttons


def bare(line: str) -> str:
    return _FOCUS.sub("", _ID.sub("", line)).strip()


def still(text: str) -> str:
    """The screen without what changes on its own: which element has focus, and a clock."""
    return _TIME.sub("0:00", "\n".join(ln for ln in text.splitlines() if not ln.startswith("Focused:")
                                       ).replace(" (focused)", "").replace("focused, ", ""))


def question(tree, el, was: str) -> list[str]:
    """What came up on the screen since `was` and is answered with this button (None: with Enter), a dialog or lines
    in the page: its lines, buttons included. Empty: it was there already, or it only has something to fill in."""
    lines = tree.text().splitlines()
    before = {bare(ln) for ln in was.splitlines()}
    deep = lambda ln: len(ln) - len(ln.lstrip())
    if el is not None:
        at = next((i for i, ln in enumerate(lines) if f"[{el.id}] " in ln), None)
    else:   # Enter answers the dialog in front
        at = next((i + 1 for i in range(len(lines) - 2, -1, -1) if _ASKING.match(lines[i].strip())), None)
    if at is None:
        return []
    top, depth = at, deep(lines[at])
    while top > 0 and not (deep(lines[top]) < depth and _ASKING.match(lines[top].strip())):
        depth = min(depth, deep(lines[top]))
        top -= 1
    if top > 0:
        end = next((i for i in range(top + 1, len(lines)) if deep(lines[i]) <= deep(lines[top])), len(lines))
        block = lines[top:end]
    else:
        fresh = lambda i: 0 <= i < len(lines) and bare(lines[i]) not in before and not lines[i].startswith(_HEADER)
        same_page = lines[:1] == was.splitlines()[:1]
        if el is None or not fresh(at) or not same_page and len(lines) > SMALL:
            return []
        a = b = at
        while at - a < AROUND and fresh(a - 1):
            a -= 1
        while b - at < AROUND and fresh(b + 1):
            b += 1
        block = lines[a:b + 1]
        if len(re.findall(r"\[\d+\] ", "\n".join(block if same_page else lines))) > ANSWERS:
            return []
    says = words(block)
    if not says or all(bare(ln) in before for ln in block):
        return []
    fields = any(re.search(rf"\[\d+\] (?:{'|'.join(_FIELDS)})\b", ln) for ln in block)
    return [] if fields and not any(len(ln.split()) > 4 for ln in says) else [bare(ln) for ln in block]


def pending(tree, was: str) -> list[str]:
    """The question that came up since `was` and is still on the screen, with at least two answers to pick from."""
    before = {bare(ln) for ln in was.splitlines()}
    fresh = [int(i) for ln in tree.text().splitlines() if bare(ln) not in before for i in re.findall(r"\[(\d+)\] ", ln)]
    for e in filter(None, map(tree.find, reversed(fresh[-MAX_LOOK:]))):
        if e.role in _PRESSED and (block := question(tree, e, was)) and len(
                re.findall(r"\bbutton\b \"", "\n".join(block))) >= 2:
            return block
    return []


def words(block: list[str]) -> list[str]:
    """The text of a question without its buttons; its title if there is nothing else."""
    text = [bare(ln).lstrip("# ") for ln in block if not _ELEMENT.match(ln) and not ln.rstrip().endswith(":")
            and not re.match(r"^(?:button|link|image|textbox|checkbox|menuitem)\b", bare(ln))]
    title = re.search(r'"(.+)"', block[0]) if block and block[0].rstrip().endswith(":") else None
    return text or ([title[1]] if title else [])


# ------------------------------------------------------------------ is it so already

_ON = {"pressed", "checked", "on"}
_PRESSED = {"button", "clickable", "switch", "checkbox", "ToggleButton"}
_ONCE_MORE = re.compile(r"\b(again|twice|times|another|more|one more)\b", re.I)


def _verbs(label: str) -> set[str]:
    """The word this label is a form of: "Following" -> follow, "Saved" -> save, "Added to cart" -> add."""
    m = re.match(r"^\W*([a-z]{2,}?)(?:ing|ed)(?:\W*$| (?:to|in|on)\b)", label.strip().lower())
    if not m:
        return set()
    s = m[1]
    return {s, s + "e"} | ({s[:-1]} if s[-1] == s[-2] else set()) | ({s[:-1] + "y"} if s[-1] == "i" else set())


def says_so(el, request: str, tree) -> str:
    """"Follow Omar", and his button reads Following: "so", he is followed already and pressing it would undo that.
    "other": it's so for someone else, whom nobody asked about. A form in -ing or -ed may also be the name of a
    place ("Saved", "Messaging"), so something has to show that it's a state: it's drawn pressed, it stands with
    the named item, or another item's button has the plain word."""
    if el.role not in _PRESSED or _ONCE_MORE.search(request):
        return ""
    req, label = request.lower(), el.name.lower()
    said = set(re.findall(r"[a-z]+", req))
    verbs = {v for v in _verbs(label) if v in said}
    if not verbs or re.search(r"[a-z]+", label)[0] in said:
        return ""
    if any(re.search(rf"\b(?:don't|dont|do not|not|never|stop|off|disable|toggle|remove|undo|cancel)\s+(?:(?:the|my|this|that|of)\s+)?{v}\b"
                     rf"|\b{v}\s+off\b", req) for v in verbs):
        return ""
    plain = any(e.role in _PRESSED and e.name.strip().lower() in verbs for e in tree.elements.values())
    named = _named(el.context, request)
    if not (named or plain or _ON & set(el.states or [])):
        return ""
    others = any(e is not el and e.name == el.name and e.context != el.context for e in tree.elements.values())
    return "other" if el.context and not named and (plain or others) else "so"


def _named(context: str | None, request: str) -> bool:
    """The request names what this button belongs to, also when the name was misheard."""
    return any(len(c) > 2 and (c.lower() == r.lower() or r[:1].isupper() and sounds_alike(r, c))
               for c in re.findall(r"\w+", context or "") for r in re.findall(r"\w+", request))


def so_beside(el, request: str, tree, so):
    """The button in the same row that says it's so already, when this one is something nobody asked for: "Follow
    Omar" pressed the Message button next to Following. `so`: whether a button says that."""
    row = next((ln for ln in tree.text().splitlines() if f"[{el.id}] " in ln), "")
    ids = {int(i) for i in re.findall(r"\[(\d+)\] ", row)}
    said = set(re.findall(r"[a-z]+", request.lower()))
    if el.role not in _PRESSED or set(re.findall(r"[a-z]+", el.name.lower())) & said or not el.context and len(ids) < 2:
        return None
    return next((e for e in tree.elements.values() if e is not el and (e.id in ids or el.context and e.context == el.context)
                 and so(e)), None)
