"""Deterministic safety rules. The model never decides whether something is
safe; this code does, before every action."""
from __future__ import annotations

import re
from dataclasses import dataclass

RISKY_WORDS = [
    "send", "delete", "remove", "discard", "trash", "merge", "publish", "share", "purchase",
    "buy", "pay", "checkout", "place order", "submit order", "unsubscribe", "sign out", "log out",
    "erase", "empty", "deactivate", "close account", "transfer", "confirm payment",
    "force quit", "permanently", "revoke", "post", "tweet", "reply all", "forward", "accept",
    "decline", "cancel subscription", "uninstall", "reset", "format", "overwrite",
]
_RISKY = re.compile(r"\b(" + "|".join(re.escape(w) for w in RISKY_WORDS) + r")\b", re.I)
_COMPOSE = re.compile(r"\b(i?message|compose|reply|comment|body|chat|post|tweet|write|email)\b", re.I)
# In these apps and sites, Enter in a text field usually sends something to another person.
MESSAGING_APPS = {"Messages", "Slack", "WhatsApp", "Discord", "Telegram", "Signal", "Microsoft Teams", "Mail",
                  "Messenger", "Beeper", "Microsoft Outlook", "Spark", "Mimestream", "Zoom", "Skype", "Element"}
MESSAGING_HOSTS = ("mail.google.com", "web.whatsapp.com", "app.slack.com", "discord.com", "web.telegram.org",
                   "teams.microsoft.com", "messenger.com", "outlook.live.com", "outlook.office.com", "x.com",
                   "twitter.com", "linkedin.com/messaging")
_TEXT_ROLES = {"textbox", "textfield", "textarea", "combobox"}
TERMINALS = {"Terminal", "iTerm2", "iTerm", "Warp", "Ghostty", "Alacritty", "kitty", "WezTerm", "Hyper", "Tabby"}
# Commands that only read; anything else typed into a terminal needs a yes.
_SAFE_CMD = re.compile(
    r"^\s*(ls|ll|la|pwd|whoami|date|cal|uptime|echo|cat|head|tail|less|more|wc|du|df|which|type|file|stat|tree|"
    r"grep|rg|history|clear|cd|env|printenv|man|"
    r"git\s+(status|log|diff|show|branch|remote(\s+-v)?)|"
    r"(python3?|node|npm|uv|brew|swift|cargo)\s+(--version|-V|list|ls|outdated))\b[^;&|<>`$()]*$")
_SUBMIT_KEYS = {"enter", "return", "meta+enter", "cmd+enter", "ctrl+enter", "meta+return", "cmd+return"}


@dataclass
class Verdict:
    needs_confirmation: bool = False
    blocked: bool = False
    reason: str = ""


class Guard:
    def __init__(self, extra_words: list[str] | None = None, disabled_words: list[str] | None = None):
        words = [w for w in RISKY_WORDS + (extra_words or []) if w not in set(disabled_words or [])]
        self.risky = re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b", re.I) if words else _RISKY

    def check(self, action: dict, tree=None) -> Verdict:
        tool = action.get("tool")
        el = None
        if tree is not None and action.get("element_id") is not None:
            try:
                el = tree.find(int(action["element_id"]))
            except (TypeError, ValueError):
                el = None

        if tool == "navigate":
            url = (action.get("text") or "").strip()
            if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I) and not url.lower().startswith(("http:", "https:")):
                return Verdict(blocked=True, reason=f"non-web URL {url!r}")
            return Verdict()

        if el is not None and "system-dialog" in (el.states or []) and \
                tool in ("click", "double_click", "type", "type_submit", "select", "drag"):
            # Permission / location / password prompts from macOS: granting is your call.
            # Declining or dismissing is always fine.
            if not (tool == "click" and _DECLINE.match(el.name or "")):
                return Verdict(needs_confirmation=True, reason=f'{tool.replace("_", " ")} "{el.name}" in a macOS system prompt')

        app = getattr(tree, "app", "") if tree is not None else ""
        if app in TERMINALS and tool in ("type_submit", "type", "key"):
            line = (action.get("text") or "").strip()
            enter = (tool == "type_submit" or action.get("submit")
                     or (tool == "key" and line.lower().replace(" ", "") in _SUBMIT_KEYS))
            if tool == "type" and "\n" in line:
                enter = True
            if enter:
                cmd = line if tool != "key" else _current_line(el, tree)
                if not cmd or not _SAFE_CMD.match(cmd):
                    return Verdict(needs_confirmation=True, reason=f'run "{(cmd or "the typed command")[:60]}" in {app}')
            return Verdict()

        if tool in ("type", "type_submit") and el is not None and el.sensitive:
            return Verdict(blocked=True, reason="typing into a password or payment field")

        if tool in ("click", "double_click", "select") and el is not None:
            label = f"{el.name} {el.context or ''}" if tool != "select" else el.name
            m = self.risky.search(el.name) or (self.risky.search(label) if el.role == "clickable" else None)
            if m:
                return Verdict(needs_confirmation=True, reason=f'{tool.replace("_", " ")} "{el.name}"')

        if tool == "vision_click":
            desc = action.get("text") or ""
            if self.risky.search(desc):
                return Verdict(needs_confirmation=True, reason=f'click "{desc}"')

        if tool == "menu_search":
            cmd = action.get("text") or ""
            if self.risky.search(cmd):
                return Verdict(needs_confirmation=True, reason=f'run menu command "{cmd}"')

        submits = (tool == "key" and (action.get("keys") or action.get("text") or "").lower().replace(" ", "")
                   in _SUBMIT_KEYS) or (tool == "type" and action.get("submit")) or tool == "type_submit"
        if submits:
            target = el
            if target is None and tree is not None:
                target = next((e for e in tree.elements.values() if "focused" in e.states), None)
            name = f"{target.name} {target.context or ''}" if target is not None else ""
            is_search = target is not None and (target.role in ("searchbox", "searchfield") or "search" in name.lower())
            where = _messaging_place(tree)
            if where and not is_search:
                return Verdict(needs_confirmation=True, reason=_send_reason(where, tree, action, target))
            if target is not None and target.role in _TEXT_ROLES and not is_search and _COMPOSE.search(name):
                return Verdict(needs_confirmation=True, reason=f'press Enter in "{target.name}" (may send)')
        return Verdict()


_DECLINE = re.compile(r"^\s*(cancel|don.?t allow|deny|not now|later|no|close|dismiss|ask later|remind me later)\s*$", re.I)


def _send_reason(where: str, tree, action: dict, target) -> str:
    """'send "hello" to Omar Reyes in Messages': who and what, so a wrong chat is caught."""
    text = action.get("text") if action.get("tool") in ("type", "type_submit") else (target.value if target else None)
    title = (getattr(tree, "window", "") or getattr(tree, "title", "") or "").strip()
    who = "" if not title or title.lower() in (where.lower(), "messages", "inbox") else title.split(" - ")[0][:40]
    what = f' "{text[:60]}{"…" if len(text) > 60 else ""}"' if text else " this"
    return f"send{what}" + (f" to {who}" if who else "") + f" in {where}"


def _messaging_place(tree) -> str:
    """The messaging app or site on screen, if any."""
    app = getattr(tree, "app", "") or ""
    if app in MESSAGING_APPS:
        return app
    url = (getattr(tree, "url", "") or "").split("://", 1)[-1]
    return next((h.split("/")[0] for h in MESSAGING_HOSTS if url.startswith(h) or url.startswith("www." + h)), "")


def _current_line(el, tree) -> str:
    """Best guess at the command on the terminal's prompt line (the end of the text area's value)."""
    target = el
    if target is None and tree is not None:
        target = next((e for e in tree.elements.values() if "focused" in e.states), None)
    val = (getattr(target, "value", None) or "").rstrip()
    last = val.split("\n")[-1] if val else ""
    m = re.search(r"[$%#>❯]\s+(.*)$", last)
    return (m.group(1) if m else last).strip()
