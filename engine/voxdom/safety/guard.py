"""Deterministic safety rules. The model never decides whether something is
safe; this code does, before every action."""
from __future__ import annotations

import logging
import re
import traceback
from dataclasses import dataclass

from ..brain.schema import parse_drag

log = logging.getLogger("voxdom.guard")

RISKY_WORDS = [
    "send", "delete", "remove", "discard", "trash", "merge", "publish", "share", "purchase",
    "buy", "pay", "checkout", "place order", "submit", "apply now", "unsubscribe", "sign out", "log out",
    "erase", "empty", "deactivate", "close account", "transfer", "confirm payment",
    "force quit", "permanently", "revoke", "post", "tweet", "reply all", "accept",
    "decline", "cancel subscription", "uninstall", "reset", "overwrite",
]
_RISKY = re.compile(r"\b(" + "|".join(re.escape(w) for w in RISKY_WORDS) + r")\b(?<!submit(?= search))", re.I)
# Things that are mostly someone's words (a search result, a mail, a chat), not a command.
_TITLE_ROLES = {"link", "row", "cell", "option", "treeitem", "listitem", "image", ""}
TITLE_WORDS = 5   # up to this many words it may still be a command ("Delete my account")
_COMPOSE = re.compile(r"\b(i?message|compose|reply|comment|body|chat|post|tweet|write|email)\b", re.I)
# In these apps and sites, Enter in a text field usually sends something to another person.
MESSAGING_APPS = {"Messages", "Slack", "WhatsApp", "Discord", "Telegram", "Signal", "Microsoft Teams", "Mail",
                  "Messenger", "Beeper", "Microsoft Outlook", "Spark", "Mimestream", "Zoom", "Skype", "Element"}
MESSAGING_HOSTS = ("mail.google.com", "web.whatsapp.com", "app.slack.com", "discord.com", "web.telegram.org",
                   "teams.microsoft.com", "messenger.com", "outlook.live.com", "outlook.office.com", "x.com",
                   "twitter.com", "linkedin.com/messaging")
_TEXT_ROLES = {"textbox", "textfield", "textarea", "combobox"}
TERMINALS = {"Terminal", "iTerm2", "iTerm", "Warp", "Ghostty", "Alacritty", "kitty", "WezTerm", "Hyper", "Tabby"}
# Commands that only read, with the arguments that keep them so; anything else typed into a terminal needs a yes.
_SAFE_CMD = re.compile(
    r"(?:(?:ls|ll|la|pwd|whoami|cal|uptime|echo|cat|head|tail|wc|du|df|which|type|stat|grep|rg|clear|cd|printenv)\b.*|"
    r"env|history(?:\s+\d+)?|"                                     # env can run a program, history -c clears it
    r"date\b(?!.*(?:\s-s|--set|(?<!-r)\s\d{4})).*|"                # nor set the clock
    r"file\b(?!.*\s(?:-\w*C|--comp)).*|tree\b(?!.*\s-[a-zA-Z]*[oR]).*|"   # nor write a file
    r"(?:less|more)\b(?!.*\s(?:-[a-zA-Z]*[oOk]|--(?:log|LOG|lesskey)|\+(?!(?:F|G|\d+G?)(?:\s|$)|/))).*|"
    r"man(?:\s+-k)?(?:\s+\w[\w.:+-]*)*|"                            # man -P runs a program
    r"git\s+(?:status|log|diff|show)\b.*|"
    r"git\s+branch(?:\s+(?:-a|-r|-v|-vv|-av|--all|--remotes|--verbose|--show-current|(?:--list|--merged|--no-merged|--contains)(?:\s+[^-\s]\S*)?))*|"
    r"git\s+remote(?:\s+(?:-v|--verbose))*(?:\s+(?:show|get-url)(?:\s+[\w./-]+)*)?|"
    r"(?:python3?|node|npm|brew|uv|swift|cargo)\s+(?:--version|-V)|"   # only on its own: "npm -V run x" runs a script
    r"(?:npm|brew)\s+(?:list|ls|outdated)\b.*|cargo\s+list\b.*)")        # "python3 list" runs a file called list
_SHELL = re.compile(r"[;&|<>`$()\r\n]")
_WRITES = re.compile(r"\s--?(pre|output|o)\b|\s--(ext|textc|outp|hostname-b)")   # ... unless told to run a program or write a file
# A browser's address bar, not a field for a street address.
ADDRESS_FIELD = re.compile(r"\b(?:url|smart search|address bar|enter (?:an )?address|address and search)\b", re.I)
MANY_LINKS = 8   # opening more than this many at once needs a yes
# Links that do something just by being opened: a whole part of the address says so ("/logout",
# "?action=delete"), not a word of a title in it ("/how-to-delete-a-page").
_ACTING_URL = re.compile(r"[/?&=](unsubscribe|opt[-_]?out|log[-_]?out|sign[-_]?out|delete|remove|deactivate|checkout|"
                         r"purchase|revoke)(?=$|[/?&=.#])", re.I)
# Dragging onto or away with one of these loses something.
_DRAG_LOSES = re.compile(r"\b(delete|remove|discard|trash|bin|erase|uninstall|revoke)\b", re.I)
_MODIFIERS = {"cmd": "meta", "command": "meta", "control": "ctrl", "option": "alt", "opt": "alt"}


def _combo(keys: str) -> tuple[frozenset, str]:
    """"Command+Return" -> ({"meta"}, "enter"): one spelling for every way of writing it."""
    *mods, key = keys.lower().replace(" ", "").split("+")
    return frozenset(_MODIFIERS.get(m, m) for m in mods), {"return": "enter", "numpadenter": "enter"}.get(key, key)

def is_submit(keys: str) -> bool:
    """Any combination ending in Enter or Return, however it's written."""
    return _combo(keys)[1] == "enter"


@dataclass
class Verdict:
    needs_confirmation: bool = False
    blocked: bool = False
    reason: str = ""


class Guard:
    def check_each(self, do: str, button: str | None, items: list[str], urls: list[str] = ()) -> Verdict:
        """`each`: one action on several items of a list, asked about once. `items` are their texts."""
        n = len(items)
        what = "open" if do == "open" else f'click "{_plain(button or "", 80)}" for'
        asks = _acting_links(urls) or n > MANY_LINKS or \
            (do != "open" and (n > 1 or self.check({"tool": "click", "text": button or ""}).needs_confirmation))
        return Verdict(needs_confirmation=bool(asks), reason=f"{what} {n} item{'s' * (n != 1)}: {_named(items)}")

    def composes(self, el) -> bool:
        """A field for something that goes to another person."""
        return bool(_COMPOSE.search(f"{el.name} {el.context or ''}"))

    def covers(self, button: str, el) -> bool:
        """`each` found this control for the button you agreed to. False: it does something else that
        needs its own yes ("Archive and Delete" for "Archive", a button in a macOS prompt)."""
        if "system-dialog" in (el.states or []):
            return False
        same = " ".join(el.name.lower().split()) == " ".join(button.lower().split())
        return same or not _risky_label(el.name, el.role)

    def agreed(self, name: str, before: list[str]) -> bool:
        """The risky words of this button were all on one that the user said yes to."""
        words = lambda t: {m.lower() for m in _RISKY.findall(t)}
        return bool(words(name)) and any(words(name) <= words(b) for b in before)

    def check(self, action: dict, tree=None) -> Verdict:
        try:
            return self._check(action, tree)
        except Exception as e:  # noqa: BLE001 - what can't be judged isn't done
            log.error("safety check failed: %s\n%s", type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
            return Verdict(blocked=True, reason="couldn't check whether this is safe")

    def _check(self, action: dict, tree) -> Verdict:
        tool = action.get("tool")
        el = None
        if tree is not None and action.get("element_id") is not None:
            try:
                el = tree.find(int(action["element_id"]))
            except (TypeError, ValueError):
                el = None

        if tool in ("navigate", "new_tab"):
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

        focused = next((e for e in getattr(tree, "elements", {}).values() if "focused" in (e.states or [])), None)
        if tool in ("type", "type_submit") and getattr(el or focused, "sensitive", False):
            return Verdict(blocked=True, reason="typing into a password or payment field")
        if tool in ("type", "type_submit") and re.match(r"\s*(?:javascript|data):", action.get("text") or "", re.I) \
                and ADDRESS_FIELD.search(getattr(el or focused, "name", "")):   # the same as navigating there
            return Verdict(blocked=True, reason="non-web URL typed into the address bar")

        app = getattr(tree, "app", "") if tree is not None else ""
        if app in TERMINALS and (tool == "replace_selection"
                                 or tool == "menu_search" and re.search(r"\bpaste\b", action.get("text") or "", re.I)):
            return Verdict(needs_confirmation=True, reason=f"paste into {app}")
        if app in TERMINALS and tool in ("click", "double_click") and \
                re.match(r"\s*paste\b", el.name if el is not None else action.get("text") or "", re.I):
            return Verdict(needs_confirmation=True, reason=f"paste into {app}")   # the menu's own item
        if app in TERMINALS and tool in ("type_submit", "type", "key"):
            line = (action.get("text") or "").strip()
            mods, key = _combo(line) if tool == "key" else (frozenset(), "")
            pastes = key == "v" and ("meta" in mods or {"ctrl", "shift"} <= mods)
            enter = (tool == "type_submit" or action.get("submit")
                     or key == "enter" or "ctrl" in mods and key in ("m", "j", "o"))   # also run what's there
            if tool == "type" and re.search(r"[\r\n]", action.get("text") or ""):
                enter = True
            if pastes:
                return Verdict(needs_confirmation=True, reason=f"paste into {app}")
            if enter:
                cmd = line if tool != "key" else _current_line(el, tree)
                bare = re.sub(r"[\"'\\]", "", cmd or "").strip()   # the shell takes quotes off: "-D" is -D
                if not bare or _SHELL.search(bare) or not _SAFE_CMD.fullmatch(bare) or _WRITES.search(bare):
                    return Verdict(needs_confirmation=True, reason=f'run "{_both_ends(cmd or "the typed command")}" in {app}')
            return Verdict()

        if tool in ("click", "double_click", "select"):
            text = (action.get("text") or "").strip()
            by_text = el is None and tool != "select" and text   # click "Delete": found by its text
            if by_text:
                el = _showing(text, tree)
            name, role = (el.name, el.role) if el is not None else (text, "")
            if tool == "select" and _risky_label(text, ""):
                name = text   # the option, not the list it is in
            if _risky_label(name, role) or (by_text and _risky_label(text, "")) or (tool == "select" and name == text and text) \
                    or (role == "clickable" and tool != "select" and _RISKY.search(el.context or "")) \
                    or (el is not None and not el.name.strip() and tool != "select" and _risky_label(el.context or "", "")):
                return Verdict(needs_confirmation=True, reason=f'{tool.replace("_", " ")} "{_plain(name, 80)}"')

        if tool == "open_tabs":
            links = [e for i in action.get("ids") or [] if (e := tree.find(i) if tree is not None else None)]
            names, urls = [e.name for e in links], action.get("urls") or []
            n = max(len(names), len(urls))
            unread = None in urls   # a link whose address can't be read may do anything
            if unread or n > MANY_LINKS or any(_risky_label(e.name, "link") for e in links) or _acting_links(urls):
                what = ", whose addresses I can't all read" if unread else ""
                return Verdict(needs_confirmation=True, reason=f"open {n} link{'s' * (n != 1)}{what}: {_named(names or [u for u in urls if u])}")

        if tool == "close_tabs" and len(names := action.get("names") or []) > 1:
            return Verdict(needs_confirmation=True, reason=f"close {len(names)} tabs: {_named(names)}")

        does = action.get("does") or ""   # what the app's menus say these keys do
        if tool == "key" and _RISKY.search(does) and not does.lower().startswith(("undo", "redo")):
            return Verdict(needs_confirmation=True, reason=f'press {action.get("text")} ("{does}")')

        if tool == "vision_click":
            desc = action.get("text") or ""
            under = action.get("under") or ""   # what is really at that place
            if "under" in action and action["under"] is None:
                return Verdict(needs_confirmation=True, reason=f'click where I can\'t tell what is there: "{_plain(desc, 80)}"')
            if _risky_label(under, "button"):
                return Verdict(needs_confirmation=True, reason=f'click "{_plain(under, 80)}"')
            if _RISKY.search(desc):   # a harmless name at the place doesn't undo what it was taken for
                return Verdict(needs_confirmation=True, reason=f'click "{_plain(desc, 80)}"')

        if tool == "drag":
            if None in (action.get("under") or ()):
                return Verdict(needs_confirmation=True, reason="drag where I can't tell what is there")
            ends = parse_drag(action.get("element_id"), action.get("text")) or ()
            names = [e.name for k, *v in ends if k == "el" and tree is not None and (e := tree.find(v[0]))]
            # A long name is a title ("How to delete a page"), not a command.
            bad = next((n for n in (*names, *(action.get("under") or ())) if n and len(n.split()) <= TITLE_WORDS and _DRAG_LOSES.search(n)), "")
            if bad:
                return Verdict(needs_confirmation=True, reason=f'drag with "{_plain(bad, 80)}"')

        if tool == "menu_search":
            cmd = action.get("text") or ""
            if _RISKY.search(cmd):
                return Verdict(needs_confirmation=True, reason=f'run menu command "{cmd}"')

        mods, key = _combo(action.get("keys") or action.get("text") or "") if tool == "key" else (frozenset(), "")
        submits = key == "enter" or (tool == "type" and action.get("submit")) or tool == "type_submit" \
            or (tool == "type" and app and re.search(r"[\r\n]", action.get("text") or "") and _messaging_place(tree))   # a line break is Enter
        if (key == "enter" or key == "space" and not mods) and focused is not None and focused.role in ("button", "menuitem") \
                and _risky_label(focused.name, focused.role):
            return Verdict(needs_confirmation=True, reason=f'press "{_plain(focused.name, 80)}"')
        if submits:
            target = el
            if target is None and tree is not None:
                target = next((e for e in tree.elements.values() if "focused" in e.states), None)
            name = f"{target.name} {target.context or ''}" if target is not None else ""
            is_search = target is not None and (target.role in ("searchbox", "searchfield") or re.search(r"\bsearch\b", target.name, re.I))
            where = _messaging_place(tree)
            if where and not is_search:
                return Verdict(needs_confirmation=True, reason=_send_reason(where, tree, action, target))
            if target is not None and target.role in _TEXT_ROLES and not is_search and _COMPOSE.search(name):
                return Verdict(needs_confirmation=True, reason=f'press Enter in "{target.name}" (may send)')
        return Verdict()


def _plain(text: str, room: int = 40) -> str:
    """Page text inside a question: on one line and without quotes, so it can't pass for the question itself."""
    t = "".join(" " if c.isspace() else c for c in text if c.isspace() or (c.isprintable() and c not in '"“”'))
    t = " ".join(t.split())
    return t if len(t) <= room else t[:room - 1] + "…"


def _named(names: list[str]) -> str:
    return ", ".join(f'"{_plain(n)}"' for n in names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _acting_links(urls) -> bool:
    return any(u and _ACTING_URL.search(u.split("://", 1)[-1]) for u in urls)


def _risky_label(name: str, role: str) -> bool:
    """Is this a command with a risky word. A long link or list row is a title: "10 best laptops to buy"."""
    m = _RISKY.search(name)
    if m is None or role not in _TITLE_ROLES:
        return m is not None
    name = re.sub(r"[\s?!.…:]+$", "", name)
    return len(name.split()) <= TITLE_WORDS and (m.start() == 0 or m.end() == len(name))


def _showing(text: str, tree):
    """The element a click by text most likely lands on: the shortest name containing the text. When none is called
    just that, one that needs a yes goes first: "Del" could be "Delivery" or "Delete account"."""
    want = " ".join(text.lower().split())
    found = sorted((e for e in getattr(tree, "elements", {}).values() if want in e.name.lower()), key=lambda e: len(e.name))
    if found and " ".join(found[0].name.lower().split()) != want:
        starts = re.compile(r"(?<!\w)" + re.escape(want), re.I)
        return next((e for e in found if starts.search(e.name) and _risky_label(e.name, e.role)), found[0])
    return found[0] if found else None


def _both_ends(cmd: str, room: int = 120) -> str:
    """A command in a question: its end is shown too, that can be the part that matters."""
    cmd = _plain(re.sub(r"[\r\n]+", " ⏎ ", cmd.strip()), 10_000)
    return cmd if len(cmd) <= room else f"{cmd[:room // 2]} … {cmd[-room // 2:]}"


def shortcut_command(combo: str, shortcuts: list[str]) -> str:
    """What a key combination does, from the app's own menus: "Meta+Shift+D" -> "Send"."""
    def norm(c: str) -> frozenset:
        same = {"cmd": "meta", "command": "meta", "option": "alt", "opt": "alt", "control": "ctrl", "delete": "backspace"}
        return frozenset(same.get(p, p) for p in c.lower().replace(" ", "").split("+"))
    split = [s.rsplit(" ", 1) for s in shortcuts if " " in s]
    return " / ".join(name for name, keys in split if norm(keys) == norm(combo))


_DECLINE = re.compile(r"^\s*(cancel|don.?t allow|deny|not now|later|no|close|dismiss|ask later|remind me later)\s*$", re.I)


def _send_reason(where: str, tree, action: dict, target) -> str:
    """'send "hello" to Omar Reyes in Messages': who and what, so a wrong chat is caught."""
    text = action.get("text") if action.get("tool") in ("type", "type_submit") else (target.value if target else None)
    window = getattr(tree, "window", "")   # a page read together with its browser window has a tree here
    title = ((window if isinstance(window, str) else "") or getattr(tree, "title", "") or "").strip()
    who = "" if not title or title.lower() in (where.lower(), "messages", "inbox") else _plain(title.split(" - ")[0])
    what = f' "{text[:60]}{"…" if len(text) > 60 else ""}"' if text else " this"
    return f"send{what}" + (f" to {who}" if who else "") + f" in {where}"


def _messaging_place(tree) -> str:
    """The messaging app or site on screen, if any."""
    app = getattr(tree, "app", "") or ""
    if app in MESSAGING_APPS:
        return app
    url = (getattr(tree, "url", "") or "").split("://", 1)[-1].lower()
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
