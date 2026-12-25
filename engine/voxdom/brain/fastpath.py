"""Instant commands: common requests that need no model call.

"scroll down", "go back", "undo", "open Safari", "go to youtube.com"... are
recognised with patterns and executed directly, in a few milliseconds.
Anything that doesn't match exactly goes to the agent as usual.
"""
from __future__ import annotations

import re
from typing import Callable, Union

_FILLER_START = re.compile(
    r"^(?:(?:hey|hi|ok|okay|um+|uh+|so|and|now|please|voxdom|just|can you|could you|would you|will you)\s+)+")
_FILLER_END = re.compile(r"(?:\s+(?:please|for me|thanks|thank you|now|again))+$")

# Phrases that sound like "open X" but name something on screen, not an app.
_NOT_AN_APP = re.compile(
    r"\b(tab|tabs|link|links|email|emails|mail from|message from|page|file|files|folder|document|doc|issue|issues|"
    r"pull requests?|prs?|video|videos|menu|window|chat|thread|post|repo|repository|first|second|third|last|"
    r"next|previous|new|one|all|every|everything|apps|app$|applications?|this|that|it|settings for|reply|comments?|profile|account|cart|item)\b")


def _app(tool: str, name: str) -> dict | None:
    """Not "open Music and play my mix": that is two parts, for the agent."""
    return None if _NOT_AN_APP.search(name) or re.search(r"\b(?:and|then)\b", name) else {"tool": tool, "text": name.title()}


# (pattern, action or callable(match) -> action). Keys use Meta for Cmd.
_Rule = Union[dict, Callable[[re.Match], Union[dict, None]]]
_RULES: list[tuple[re.Pattern, _Rule]] = [
    (re.compile(r"^(?:scroll|page)(?: (down|up))?(?: (?:a bit|a little|a little bit|some|more))?$"),
     lambda m: {"tool": "scroll", "text": m.group(1) or "down"}),
    (re.compile(r"^scroll (?:all the way )?(?:to the )?(top|bottom)(?: of the page)?$"),
     lambda m: {"tool": "scroll", "text": m.group(1)}),   # Home and End do nothing in a side panel or a text field
    (re.compile(r"^(?:go )?back$"), {"tool": "back"}),
    (re.compile(r"^(?:go )?forward$"), {"tool": "key", "text": "Meta+]"}),
    (re.compile(r"^(?:open )?(?:a )?new tab$"), {"tool": "new_tab"}),
    (re.compile(r"^close (?:this|the|that|current) tab$"), {"tool": "key", "text": "Meta+W"}),
    (re.compile(r"^(?:go to |switch to )?(?:the )?next tab$"), {"tool": "key", "text": "Ctrl+Tab"}),
    (re.compile(r"^(?:go to |switch to )?(?:the )?previous tab$|^(?:go )?back a tab$"), {"tool": "key", "text": "Ctrl+Shift+Tab"}),
    (re.compile(r"^(?:reopen|restore) (?:the )?(?:last |closed )+tab$"), {"tool": "key", "text": "Meta+Shift+T"}),
    (re.compile(r"^(?:reload|refresh)(?: (?:this|the) page| it)?$"), {"tool": "key", "text": "Meta+R"}),
    (re.compile(r"^minimi[sz]e(?: (?:this|the) window| it)?$"), {"tool": "key", "text": "Meta+M"}),
    # macOS keeps these in every app's Window menu (Move & Resize › Left, Fill, Center).
    (re.compile(r"^(?:put|move|snap|tile|place|send) (?:this|the|it)(?: window| app)? (?:to |on |onto |in )?(?:the )?"
                r"(left|right|top|bottom)(?: half| side)?(?: of (?:the |my )?screen)?$"),
     lambda m: {"tool": "menu_search", "text": f"Window Move & Resize {m.group(1).title()}"}),
    (re.compile(r"^(?:maximi[sz]e|cent(?:er|re))(?: (?:this|the) window| it)?$"),
     lambda m: {"tool": "menu_search", "text": "Window " + ("Fill" if m.group(0).startswith("max") else "Center")}),
    (re.compile(r"^(?:close|quit) (?:this|the) window$"), {"tool": "key", "text": "Meta+W"}),
    (re.compile(r"^undo(?: that| it)?$"), {"tool": "key", "text": "Meta+Z"}),
    (re.compile(r"^redo(?: that| it)?$"), {"tool": "key", "text": "Meta+Shift+Z"}),
    (re.compile(r"^copy(?: that| it| this)?$"), {"tool": "key", "text": "Meta+C"}),
    (re.compile(r"^paste(?: it| that)?$"), {"tool": "key", "text": "Meta+V"}),
    (re.compile(r"^cut(?: that| it| this)?$"), {"tool": "key", "text": "Meta+X"}),
    (re.compile(r"^select all$"), {"tool": "key", "text": "Meta+A"}),
    (re.compile(r"^save(?: (?:it|this|the file|the document))?$"), {"tool": "key", "text": "Meta+S"}),
    (re.compile(r"^zoom in$"), {"tool": "key", "text": "Meta+="}),
    (re.compile(r"^zoom out$"), {"tool": "key", "text": "Meta+-"}),
    (re.compile(r"^(?:press )?escape$|^close (?:this|that|the) (?:dialog|popup|pop-up|menu)$"),
     {"tool": "key", "text": "Escape"}),
    (re.compile(r"^press (tab|space|enter|return|delete|up|down|left|right)$"),
     lambda m: {"tool": "key", "text": {"space": "Space", "delete": "Backspace"}.get(m.group(1), m.group(1).capitalize())}),
    (re.compile(r"^(?:go to|open|navigate to|visit) ((?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|ai|edu|gov|co|app|me|tv|uk|us))$"),
     lambda m: {"tool": "navigate", "text": "https://" + m.group(1)}),
    # The app in front, not one called "App...".
    (re.compile(r"^(?:quit|close|exit) (?:out of )?(?:(?:this|that|the|current) )*app(?:lication)?$"), {"tool": "quit_app", "text": ""}),
    (re.compile(r"^(?:quit|close|exit) (?:out of )?(?:the )?([a-z0-9][a-z0-9 .+-]{1,30}?)(?: app| application)?$"),
     lambda m: _app("quit_app", m.group(1))),
    (re.compile(r"^(?:open|launch|start|switch to)(?: up)? (?:the )?([a-z0-9][a-z0-9 .+-]{1,30}?)(?: app)?$"),
     lambda m: _app("open_app", m.group(1))),
]


def normalize(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"[“”\"!?,;:]+", " ", t)
    t = re.sub(r"\.(?=\s|$)", " ", t)          # sentence dots, not the ones in "youtube.com"
    t = re.sub(r"\s+", " ", t).strip()
    t = _FILLER_START.sub("", t)
    t = _FILLER_END.sub("", t)
    return t.strip()


def match(text: str) -> dict | None:
    """An action for an instant command, or None to use the agent."""
    t = normalize(text)
    if not t or len(t) > 60:
        return None
    for pat, action in _RULES:
        m = pat.match(t)
        if m:
            a = action(m) if callable(action) else dict(action)  # type: ignore[arg-type]
            if a is None:
                return None
            return {"tool": a["tool"], "element_id": None, "text": a.get("text")}
    return None
