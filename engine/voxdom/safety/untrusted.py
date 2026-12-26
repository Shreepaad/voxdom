"""Text from a page, a mail or a chat is only ever text: it can't pass for the lines and marks that Voxdom's own
prompt is made of, and it doesn't leave in a web address without a yes."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

from ..brain import sites
from ..brain.schema import TOOLS
from .guard import ADDRESS_FIELD, RISKY_WORDS, Verdict, _plain

# How the lines begin that we write ourselves: the screen's top lines, numbered elements, headings, sections, notes on
# what is off screen, the parts of the prompt, the steps, and what the model answers with.
_TOOL = "|".join(TOOLS)
_OURS = re.compile(
    r"\s*(?:#+\s|\[-?\d+\]|---|<<<|>>>|"
    r"(?:page|app|tabs|media|focused|menus|shortcuts|screen|screen now|browser window|request|today|selected text|why|say|"
    r"every element also has actions|what the user told you before)\s*:|(?:steps so far|earlier in this conversation)\b|"
    r"(?-i:[a-z]+(?: \"[^\"]*\")?:\s*$)|"                      # dialog "Reply":
    rf"(?-i:\d+\. (?:{_TOOL})\b.*->)|(?-i:(?:{_TOOL}) (?:\d|\"))|- \".*(?:-> did|; (?:asked|answered|said)):)", re.I)
_CONTROL = re.compile("[\x00-\x08\x0e-\x1b\x7f\U000e0000-\U000e007f]")   # also letters that nobody can see


def as_text(line: str) -> str:
    """One line of text from the screen. Where it begins like one of our own it's put in quotes, as text."""
    line = _CONTROL.sub("", line)
    bare = "".join(c for c in unicodedata.normalize("NFKC", line) if unicodedata.category(c) != "Cf")
    return f'text "{line.strip()}"' if _OURS.match(bare) else line


def as_lines(text: str) -> str:
    """The same for text that keeps its lines (a page read whole)."""
    return "\n".join(as_text(ln) for ln in text.splitlines())


# Words that ask for more than an answer: "what about sending him the code", "summarize this in a reply".
_DOES = re.compile(r"\b(?:writ|typ(?:e|ing)|repl(?:y|ies)|respond|draft|not(?:e|ing)\b|put|add|sav(?:e|ing)|creat|mak(?:e|ing)|fill|forward|copy|paste|clipboard|grab|"
                   r"sen[dt]|turn|switch|set\b|clos(?:e|ing)|archiv|mov(?:e|ing)|mark|" + "|".join(re.escape(w) for w in RISKY_WORDS) + ")", re.I)


def only_tell(request: str) -> bool:
    """Nothing in the request asks for something to be done. (That it asks a question is known already.)"""
    return not _DOES.search(request)


# Parts of an address, and words people use for any page, that say nothing.
_COMMON = set("www com org net html htm php index http https the and for with from page pages site website web app link open mail email "
              "message chat code text news shop search home login account user users item items wiki article articles view".split())
_TWO_PART = {"co", "com", "org", "net", "ac", "gov", "edu"}
_BUILT_IN = {urlsplit(u).hostname for u in sites.SEARCH.values()}


def _bare(url: str) -> str:
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", url.strip().lower()).rstrip("/")


def shows(text: str, url: str) -> bool:
    """The text has this very address, not only its beginning."""
    return re.search(r"(?<![\w.-])(?:www\.)?" + re.escape(_bare(url)) + r"/?(?![\w/?=&%#-]|\.\w)", text.lower()) is not None


# A name with a dot, a number address, or anything with / ? or : in it: the browser may well go there.
_WEB_ADDRESS = re.compile(r"(?:[\w-]+\.)+[a-z]{2,}|(?:\d{1,3}\.){3}\d{1,3}|.*[/?:].*", re.I | re.S)


def typed_address(text: str, field: str) -> str:
    """The web address that typing `text` into the field called `field` goes to, "" if it isn't one."""
    text = text.strip()
    return text if ADDRESS_FIELD.search(field) and _WEB_ADDRESS.fullmatch(text) else ""


def _named(said: str, name: str) -> bool:
    """The user said this site's name: whole words, also when heard as two ("code forces")."""
    words = re.findall(r"\w+", said.lower())
    return any("".join(words[i:j]) == name for i in range(len(words)) for j in range(i + 1, i + 4))


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", re.sub(r"\[\d+\]", "", text.lower())) if (len(w) > 2 or w.isdigit() and len(w) > 1) and w not in _COMMON}


def check_address(url: str, said: str, seen: list[str], here: str = "") -> Verdict:
    """An address the model wrote itself. It needs a yes when it takes along what was read from the screen to a site
    that the user didn't name. `said`: the user's words. `seen`: what was on screen or read, and earlier answers.
    `here`: the page in front; its own site learns nothing new."""
    bare = _bare(re.sub(r"(?i)^\s*(?:view-source:)+", "", url))
    m = re.match(r"([^/?#]*)(.*)", bare, re.S)
    user, _, at = m[1].rpartition("@")
    host, _, port = at.partition(":")
    if not host or any(shows(t, url) for t in (said, *seen)):
        return Verdict()
    rest, parts = unquote(m[2] if port.isdigit() or not port else f":{port}{m[2]}"), host.split(".")
    top = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in _TWO_PART else 2
    name = re.sub(r"\W", "", parts[-top] if len(parts) >= top else host)
    if _bare(here).split("/")[0].split(":")[0] == host or "www." + host in _BUILT_IN or host in _BUILT_IN \
            or name not in _COMMON and len(name) > 2 and _named(said, name):
        return Verdict()
    read = set().union(*map(_words, seen)) - _words(said)
    in_query, in_path = _words(rest.partition("?")[2]) & read, _words(" ".join(parts[:-top]) + " " + rest.partition("?")[0]) & read
    told = any(".".join(parts[-top:]) in t.lower() for t in seen)   # the screen named the site
    # Where only the screen named the site, anything more than its name can carry something: a subdomain, a port, a user.
    # (mail.google.com and the like are the built-in sites' own.)
    main = ".".join(parts[-top:])
    own = any(h == main or h and h.endswith("." + main) for h in _BUILT_IN)
    more = told and bool(in_path or rest.strip("/") or user or port or parts[:-top] and not own)
    if in_query or len(in_path) > 1 or any(w.isdigit() for w in in_path) or more:
        shown = rest if rest.strip("/") else bare
        return Verdict(needs_confirmation=True, reason=f'open {_plain(host, 60)} with something from the screen in the address: "{_plain(shown, 80)}"')
    return Verdict()
