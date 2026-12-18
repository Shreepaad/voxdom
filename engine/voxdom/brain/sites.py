"""`search SITE "words"`: open a site's own search results directly, in one step.

Going through each site's search box took 3-8 steps in real use (and failed on
Spotify, LeetCode and Google Docs). The search URLs are built here, not by the model,
so it can't invent links.
"""
from __future__ import annotations

import re
from urllib.parse import quote, quote_plus

# site -> URL template ({q} = query, URL-encoded). Aliases map spoken names to a key.
SEARCH = {
    "google": "https://www.google.com/search?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "spotify": "https://open.spotify.com/search/{path}",
    "github": "https://github.com/search?q={q}&type=repositories",
    "arxiv": "https://arxiv.org/search/?query={q}&searchtype=all",
    "leetcode": "https://leetcode.com/problemset/?search={q}",
    "wikipedia": "https://en.wikipedia.org/wiki/Special:Search?search={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "x": "https://x.com/search?q={q}",
    "linkedin": "https://www.linkedin.com/search/results/all/?keywords={q}",
    "google maps": "https://www.google.com/maps/search/{path}",
    "maps": "https://www.google.com/maps/search/{path}",
    "google scholar": "https://scholar.google.com/scholar?q={q}",
    "scholar": "https://scholar.google.com/scholar?q={q}",
    "stack overflow": "https://stackoverflow.com/search?q={q}",
    "hacker news": "https://hn.algolia.com/?q={q}",
    "ebay": "https://www.ebay.com/sch/i.html?_nkw={q}",
    "netflix": "https://www.netflix.com/search?q={q}",
    "pypi": "https://pypi.org/search/?q={q}",
    "npm": "https://www.npmjs.com/search?q={q}",
    "images": "https://www.google.com/search?tbm=isch&q={q}",
    "news": "https://news.google.com/search?q={q}",
    "chess.com": "https://www.chess.com/search?query={q}",
}
ALIASES = {"twitter": "x", "yt": "youtube", "wiki": "wikipedia", "leet code": "leetcode", "lead code": "leetcode",
           "stackoverflow": "stack overflow", "hn": "hacker news", "google images": "images",
           "google news": "news", "web": "google", "chess": "chess.com", "gh": "github"}

# Pages that create something new, opened with `search docs "new"` etc. are not needed:
# these are plain URLs the model may navigate to.
NEW = {"google doc": "https://docs.new", "google docs": "https://docs.new", "doc": "https://docs.new",
       "google sheet": "https://sheets.new", "sheet": "https://sheets.new", "spreadsheet": "https://sheets.new",
       "google slides": "https://slides.new", "slides": "https://slides.new", "presentation": "https://slides.new",
       "google form": "https://forms.new", "calendar event": "https://cal.new", "meeting": "https://meet.new"}


def search_url(text: str) -> str | None:
    """`youtube "drake trophies"` / `"drake trophies"` -> URL. None if there is no query."""
    text = (text or "").strip()
    m = re.match(r'^(?:([A-Za-z][\w .-]*?)\s+)?"(.+)"\s*$', text, re.S) or re.match(r"^()(.+)$", text, re.S)
    if not m:
        return None
    site, q = (m.group(1) or "").strip().lower(), m.group(2).strip()
    if not q:
        return None
    site = ALIASES.get(site, site)
    if site in SEARCH:
        return SEARCH[site].format(q=quote_plus(q), path=quote(q))
    if site:  # an unknown site: search the web for it on that site
        domain = site if "." in site else None
        return SEARCH["google"].format(q=quote_plus(f"site:{domain} {q}" if domain else f"{site} {q}"))
    return SEARCH["google"].format(q=quote_plus(q))


def new_url(text: str) -> str | None:
    """`new "google doc"` -> https://docs.new."""
    t = (text or "").strip().strip('"').lower()
    t = re.sub(r"^(a |an |new |blank )+", "", t)
    return NEW.get(t) or NEW.get(t.rstrip("s"))
