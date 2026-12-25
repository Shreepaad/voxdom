"""Who a message is for, from the request, and whose conversation is open, from the screen."""
from __future__ import annotations

import re

from .soundalike import sound

_NAME = r"[A-Z][\w-]*(?:['’](?!s\b)\w+)?(?: [A-Z][\w-]*)*(?!['’]s\b)(?![\w-])"   # not "Omar's brother"
_NAMES = rf"{_NAME}(?:(?:,? and|,)(?: also)?(?: to)? {_NAME})*"
_TO = re.compile(rf"\b(?i:text|message|msg|dm|e-?mail|ping|tell|ask|send|write)\s+(?:to\s+)?({_NAMES})(?!\s+to\s+[A-Z])|"
                 # "say hello to Priya", not "say I'm going to Paris"
                 rf"\b(?i:say|send|write|text|reply|respond|answer|forward)\b(?:(?!\bto\b|\bthat\b|\bI\b|[.;:?!\"“]).){{0,60}}(?<!going )\bto\s+({_NAMES})|"
                 rf"\band\s+(?i:also\s+|then\s+)*to\s+({_NAMES})")
_NOT_NAMES = {"i", "hi", "hello", "hey", "ok", "okay", "yes", "no", "the", "that", "this", "it", "me", "them", "him", "her", "and"}
ITEMS = {"button", "link", "row", "cell", "option", "listitem", "treeitem", "tab", "radio", "clickable"}
_FIELDS = {"textbox", "textarea", "textfield", "combobox"}
_SEND = re.compile(r"\b(send|post|submit)\b", re.I)


def asked(request: str) -> list[str]:
    """The people a message is for: "text Priya hello and then text Omar" -> Priya, Omar. Names have a capital
    (speech recognition writes them so)."""
    out: list[str] = []
    # What someone is asked to do is theirs: "ask Claude to write an email to Omar" is for Claude.
    request = re.sub(rf"(\b(?i:ask|tell)\s+{_NAME})\s+to\s.*", r"\1", request, flags=re.S)
    for m in _TO.finditer(request):
        for n in re.findall(_NAME, next(g for g in m.groups() if g)):
            words = [w for w in n.split() if w.lower() not in _NOT_NAMES]
            if words and " ".join(words) not in out:
                out.append(" ".join(words))
    return out


# "Send this and then ask Grace": what is written already goes to whoever is open. Not "send this to Grace".
SEND_THIS = re.compile(r"\bsend (?:this|it|that|(?:the|this|my) (?:message|draft|text|reply|e-?mail))\b(?!\s+(?:over\s+)?to\b)", re.I)


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", text.lower()) if len(w) > 1]


def fits(name: str, label: str) -> bool:
    """One of its words is a word of the label, or the short form of one ("Dan" for "Daniel")."""
    return any(a == b or min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a))
               for a in _words(name) for b in _words(label))


def sounds_alike(name: str, label: str) -> bool:
    return any(a[0] == b[0] and len(sound(a)) >= 2 and sound(a) == sound(b) for a in _words(name) for b in _words(label))


def labels(tree) -> list[str]:
    """What says where a message goes: the window's title, headings, "To" and the message field's name."""
    out = []
    for ln in tree.text().splitlines():
        t = ln.strip()
        if m := re.match(r'(?:Page: |App: .*\| Window: )"(.*?)"', t):
            out += re.split(r" [-–—|·] ", m.group(1))
        elif m := re.match(r'#+ (.+)|(?:dialog|group) "(.+?)":?$', t):
            out.append(m.group(1) or m.group(2))
    for e in getattr(tree, "elements", {}).values():
        if e.role in _FIELDS:
            if re.match(r"(to|recipients?)\b", e.name or "", re.I):
                out.append(str(e.value or ""))
            elif re.match(r"(message|reply|write|chat)\b", e.name or "", re.I):
                out.append(e.name)
    return [x for x in out if x.strip()]


def open_with(tree, items: set[str]) -> str:
    """Whose conversation is open: the last label that is also the name of an item in a list. "" if none is."""
    names = [n.lower() for n in items]
    return next((x for x in reversed(labels(tree)) if len(x) > 2 and any(
        re.match(rf"{re.escape(x.lower())}(?!\w)", n) for n in names)), "")


def beside(e, tree) -> set[str]:
    """The items in one row or column with this one."""
    near = lambda a, b: a.bounds and b.bounds and (abs(a.bounds[0] - b.bounds[0]) <= 24 or abs(a.bounds[1] - b.bounds[1]) <= 4)
    return {x.name for x in tree.elements.values() if x.role == e.role and x.name and near(x, e)}


def sends(action: dict, el) -> bool:
    tool, text = action["tool"], (action.get("text") or "")
    if tool in ("click", "double_click"):
        return bool(_SEND.search(el.name or "") and el.role == "button" if el is not None else _SEND.match(text.strip()))
    return tool == "type_submit" or tool == "key" and text.lower().replace(" ", "") in {
        "enter", "return", "meta+enter", "cmd+enter", "ctrl+enter"}


def is_message_field(el) -> bool:
    return el is None or el.role in _FIELDS and not re.search(r"\bsearch\b|^(to|recipients?|cc|bcc|subject)\b", el.name or "", re.I)
