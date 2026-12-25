"""The model's output format: one plain line per action.

    why: <short reason>          optional; omitted when the step is obvious
    click 7                      the action; starts as soon as its line ends
    type 2 "Lovelace"            more action lines = more actions on the same screen
    say: Filling in the form.    spoken aloud (empty on middle steps)

Plain lines cost a few tokens where JSON cost ~20, and the model writes them reliably.
"""
from __future__ import annotations

import json
import re

TOOLS = [
    "click",          # click ID
    "double_click",   # double_click ID
    "type",           # type [ID] "text"     (no ID = the focused field)
    "type_submit",    # type_submit [ID] "text"   then Enter
    "select",         # select ID "option"
    "key",            # key Meta+B
    "scroll",         # scroll [ID] down|up|top|bottom
    "find",           # find "text"   jump to it, even off screen
    "navigate",       # navigate https://...
    "search",         # search youtube "drake trophies"   (site's own results page; no site = Google)
    "create",         # create "google doc"   (docs.new, sheets.new, slides.new...)
    "back",
    "new_tab",        # new_tab [url]
    "switch_tab",     # switch_tab 2
    "close_tabs",     # close_tabs 3 7 12
    "open_tabs",      # open_tabs 4 9 12   links, each in a new tab behind this one
    "read_tabs",      # read_tabs 2 5   the text of other tabs
    "each",           # each "is a newsletter" click "Archive" / each "..." open / each "..."
    "menu_search",    # menu_search "Export as PDF"
    "open_app",       # open_app "Notes"
    "quit_app",       # quit_app "OBS"   (no name = the app in front)
    "click_point",    # click_point 200,252   (from a look answer)
    "right_click",    # right_click ID   (context menu)
    "hover",          # hover ID   (menus and tooltips that open under the pointer)
    "copy",           # copy "text" puts text on the clipboard; copy alone copies the selection
    "drag",           # drag ID to ID / drag ID to X,Y / drag X,Y to X,Y
    "read",           # read / read "Abstract"   the full text of the page, PDF or document
    "replace_selection",  # replace_selection "new text"
    "look",           # look "question about the screen"
    "answer",         # the answer goes in say:
    "ask_user",       # the question goes in say:
    "done",           # the summary goes in say:
]
TERMINAL = {"answer", "ask_user", "done", "replace_selection"}
NEEDS_ELEMENT = {"click", "double_click", "select", "right_click", "hover"}
BY_TEXT = {"click", "double_click", "hover", "right_click"}   # these also accept a quoted text instead of an ID

# Tools allowed as extra actions on the same screen, executed in order.
BATCHABLE = {"type", "select", "click", "key", "scroll", "type_submit"}
MAX_THEN = 4

_LINE = re.compile(r'^(?P<tool>[a-z_]+)(?:\s+\[?(?P<id>-?\d+)\]?(?=\s|$))?(?:\s+(?P<rest>.+?))?\s*$', re.S)
_BARE = {"key", "scroll", "navigate", "new_tab", "switch_tab", "close_tabs", "open_tabs", "read_tabs", "click_point", "drag"}


# Placeholder words from the syntax description that the model sometimes copies:
# `navigate URL "https://..."`, `click ID 7`, `key COMBO Enter`.
_PLACEHOLDER = re.compile(r'^([a-z_]+)\s+(?:URL|ID|N|COMBO|TEXT|KEYS?|X,Y)(?=\s)\s*')


# Names the model reaches for that aren't tools: map them onto real ones.
_ALIASES = {"reload": ("key", "Meta+R"), "refresh": ("key", "Meta+R"), "quit": ("quit_app", None),
            "press": ("key", None), "goto": ("navigate", None), "open_url": ("navigate", None),
            "search_menu": ("menu_search", None), "launch": ("open_app", None),
            "close_tab": ("close_tabs", None)}


def parse_action(line: str) -> dict | None:
    """`click 7` / `type 2 "Ada"` / `key Meta+B` / `done` -> action dict, or None if not an action."""
    line = _PLACEHOLDER.sub(r"\1 ", line.strip().strip("`"))
    # `answer: the answer` / `ask_user: the question` / `done: what I did` (colon form)
    m = re.match(r"^(answer|ask_user|done):\s*(.+)$", line, re.S)
    if m:
        return {"tool": m.group(1), "element_id": None, "text": m.group(2).strip().strip('"') or None}
    head = line.split(" ", 1)[0]
    if head in _ALIASES:
        tool, fixed = _ALIASES[head]
        line = tool + (" " + fixed if fixed else line[len(head):])
    m = _LINE.match(line)
    if not m or m.group("tool") not in TOOLS:
        return None
    rest, text = m.group("rest"), None
    if m.group("tool") == "each":
        return _parse_each(rest or "")
    if rest is not None:
        rest = rest.strip()
        if rest.startswith('"'):
            try:
                text = str(json.JSONDecoder().raw_decode(rest)[0])
            except json.JSONDecodeError:
                # e.g. real line breaks inside the quotes (not valid JSON, but clear enough)
                text = rest[1:-1] if rest.endswith('"') and len(rest) > 1 else rest[1:]
                text = text.replace('\\"', '"').replace("\\n", "\n")
        else:
            text = rest
    return {"tool": m.group("tool"), "element_id": int(m.group("id")) if m.group("id") else None, "text": text}


def _parse_each(rest: str) -> dict | None:
    """`"is a newsletter" click "Archive"` -> what fits, and what to do with each (`do`: "click" + `button`,
    "open", or None: only say which fit)."""
    m = re.match(r'^"((?:[^"\\]|\\.)+)"\s*(?:(click|open)\b\s*(?:"([^"]+)")?)?', rest)
    if not m or (m.group(2) == "click" and not m.group(3)):
        return None
    return {"tool": "each", "element_id": None, "text": m.group(1).replace('\\"', '"'), "do": m.group(2), "button": m.group(3)}


def tab_numbers(a: dict) -> list[int]:
    """`close_tabs 3 7 12`, `3, 7, 12` or `3-5` -> the numbers, each once."""
    out: list[int] = []
    for lo, hi in re.findall(r"(\d+)(?:\s*-\s*(\d+))?", f'{a.get("element_id") or ""} {a.get("text") or ""}'):
        out += range(int(lo), min(int(hi or lo), int(lo) + 200) + 1)
    return list(dict.fromkeys(out))


def format_action(a: dict) -> str:
    """Inverse of parse_action (for the prompt's examples and the step history)."""
    parts = [a["tool"]]
    if a.get("element_id") is not None:
        parts.append(str(a["element_id"]))
    t = a.get("text")
    if t is not None:
        parts.append(t if a["tool"] in _BARE and " " not in t else json.dumps(t, ensure_ascii=False))
    if a.get("do"):
        parts += [a["do"]] + ([json.dumps(a["button"], ensure_ascii=False)] if a.get("button") else [])
    return " ".join(parts)


def format_output(step: dict) -> str:
    """A whole model output, for the prompt's examples."""
    lines = [f"why: {step['thought']}"] if step.get("thought") else []
    lines.append(format_action(step))
    lines += [format_action(t) for t in step.get("then", [])]
    lines.append(f"say: {step.get('speech', '')}".rstrip())
    return "\n".join(lines)


def open_quote(line: str) -> bool:
    """True if an action line has opened a quoted text it hasn't closed yet (text spanning lines)."""
    head = line.lstrip().split(" ", 1)[0].strip("`")
    if head not in TOOLS or '"' not in line:
        return False
    n, esc = 0, False
    for ch in line:
        if esc:
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == '"':
            n += 1
    return n % 2 == 1


_POINT = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_drag(element_id: int | None, text: str | None) -> tuple[tuple, tuple] | None:
    """`drag 5 to 9` / `drag 5 to 300,400` / `drag 10,20 to 30,40` -> (source, target),
    each ("el", id) or ("pt", x, y). None if malformed."""
    t = (text or "").strip().strip('"')
    parts = re.split(r"\s+to\s+|\s*->\s*", t, maxsplit=1)

    def end(s: str):
        s = s.strip().strip("[]")
        if s.isdigit():
            return ("el", int(s))
        m = _POINT.match(s)
        return ("pt", float(m.group(1)), float(m.group(2))) if m else None

    if element_id is not None:
        src, dst = ("el", element_id), end(re.sub(r"^(?:to|->)\s*", "", parts[-1]))
    elif len(parts) == 2:
        src, dst = end(parts[0]), end(parts[1])
    else:
        return None
    return (src, dst) if src and dst else None
