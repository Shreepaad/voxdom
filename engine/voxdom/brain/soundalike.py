"""Names speech recognition got wrong, matched by sound.

"Priyanta", "Breanta" and "Pri Yanta" were all heard for Priyantha, whose name was in the sidebar: words that
aren't English are looked up on screen (sounds_like). "Go back to break" was the Brave browser: where a name belongs,
after "open" or "message", English words are looked up too, also among the apps and sites (misheard).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .fastpath import _NOT_AN_APP

WORDS = Path("/usr/share/dict/words")   # comes with macOS
# Soundex's groups of consonants that get mixed up; vowels, h, w and y don't count.
_CODE = {c: str(n) for n, group in enumerate(("bfpv", "cgjkqsxz", "dt", "l", "mn", "r"), 1) for c in group}


@lru_cache(maxsize=1)
def _english() -> frozenset[str]:
    try:
        return frozenset(WORDS.read_text().lower().split())
    except OSError:
        return frozenset()


def _known(word: str) -> bool:
    return any(w in _english() for w in (word, word.removesuffix("s"), word.removesuffix("es"), word.removesuffix("ed"),
                                         word.removesuffix("ing"), word.removesuffix("ing") + "e", word.removesuffix("d")))


@lru_cache(maxsize=4096)
def sound(word: str) -> str:
    out = ""
    for c in word.lower():
        code = _CODE.get(c, "")
        if code and not out.endswith(code):
            out += code
    return out


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", text.replace("'", ""))


def _spoken(text: str) -> list[tuple[str, ...]]:
    """Each word, and each pair of neighbours ("Pri Yanta" is one name)."""
    w = _tokens(text)
    return [(a,) for a in w] + list(zip(w, w[1:]))


def sounds_like(request: str, names: list[str]) -> list[tuple[str, str]]:
    """(what was heard, the name on screen that sounds the same) for words that aren't English."""
    if not _english():
        return []
    on_screen = {t.lower() for n in names for t in _tokens(n)}
    by_sound: dict[str, str] = {}
    for n in names:
        for words in _spoken(n):
            by_sound.setdefault(sound("".join(words)), n)
    out, used = [], set()
    for words in sorted(_spoken(request), key=len, reverse=True):   # pairs first
        low = [w.lower() for w in words]
        unknown = [w for w in low if not _known(w)]
        if not unknown or used & set(low) or any(w in on_screen for w in low):
            continue
        s = sound("".join(low))
        if len(s) >= 3 and s in by_sound:   # two sounds match far too much
            out.append((" ".join(words), by_sound[s]))
            used |= set(low)
    return out


# --- where a name is expected

# Spelling to rough sounds, one letter each: C as in chat, S as in ship, T as in thin, J as in jam, N as in sing.
_SPELLED = [(re.compile(a), b) for a, b in (
    (r"tch|ch", "C"), (r"[st]ion", "Sn"), (r"sh", "S"), (r"ph", "f"), (r"th", "T"), (r"dge?(?=e|$)", "J"), (r"ck|q", "k"),
    (r"\bkn", "n"), (r"\bwr", "r"), (r"wh", "w"), (r"gh(?=[aeiou])", "g"), (r"gh", ""), (r"ng\b", "N"), (r"\bx", "iks"), (r"x", "ks"),
    (r"c(?=[eiy])", "s"), (r"c", "k"), (r"j", "J"), (r"(?<=[^aeiouy\W])e\b", ""), (r"(?<=[aeiou])[wy](?![aeiou])", ""),
    (r"\by(?=[aeiou])", "Y"), (r"[aeiouy]*[iey][aeiouy]*", "i"), (r"[aou]*a[aou]*", "a"), (r"[ou]+", "o"), (r"(.)\1+", r"\1"))]
_VOWELS = "iao"
SURE, MAYBE, SAME = 0.82, 0.67, 0.88   # how close it has to sound
_SOUNDS = "bcdfghjklmnprstvwzSCTJNY" + _VOWELS
# What it costs to hear one sound for another (1 if they aren't near), or to miss one or add one.
_SWAP = {x + y: 0 if x == y else (0.25 if "a" in x + y else 0.4) if x in _VOWELS and y in _VOWELS else 1 for x in _SOUNDS for y in _SOUNDS}
for _cost, _pairs in ((0.25, "pb td kg fv sz SJ CJ CS Tt mn nN zJ Tf"),
                      (0.5, "bv pf mN sS sC sT zT sf wv wr lr kC gJ zS tC dJ dT")):
    for _p in _pairs.split():
        _SWAP[_p] = _SWAP[_p[::-1]] = _cost
_LOSE = {**dict.fromkeys(_SOUNDS, 0.8), **dict.fromkeys("hwYrtdszNg", 0.6), **dict.fromkeys(_VOWELS, 0.35)}


@lru_cache(maxsize=8192)
def phones(text: str) -> str:
    out = re.sub(r"[^a-z]", "", text.lower())
    for spelled, said in _SPELLED:
        out = spelled.sub(said, out)
    return out


_BIT = {c: 1 << i for i, c in enumerate("bcdfghjklmnprstvwzSCTJNY")}
_NEAR_BITS = {c: sum(bit for x, bit in _BIT.items() if _SWAP[c + x] < 1) for c in _BIT}


@lru_cache(maxsize=8192)
def _bits(p: str) -> tuple[int, int]:
    """The consonants in it, and those with the ones near them."""
    own = near = 0
    for c in p:
        own, near = own | _BIT.get(c, 0), near | _NEAR_BITS.get(c, 0)
    return own, near


@lru_cache(maxsize=8192)
def alike(a: str, b: str, least: float = MAYBE) -> float:
    """How close two words sound (phones), 1 for the same: an edit distance where near sounds cost less. 0 if under `least`."""
    size = (len(a) + len(b)) / 2
    most = size * (1 - least)
    if not a or not b or abs(len(a) - len(b)) > size / 2:
        return 0.0
    # Consonants with nothing near them in the other word: that rules out many names quickly.
    (own_a, near_a), (own_b, near_b) = _bits(a), _bits(b)
    if 0.6 * max((own_a & ~near_b).bit_count(), (own_b & ~near_a).bit_count()) > most:
        return 0.0
    lost = [_LOSE[y] for y in b]
    row = [0.0 if a[0] in _VOWELS or b[0] in _VOWELS or a[0] == b[0] else 0.2]   # how it starts is heard best
    for cost in lost:
        row.append(row[-1] + cost)
    for x in a:
        gone = _LOSE[x]
        left = low = row[0] + gone
        new = [left]
        for j, y in enumerate(b):
            left = min(row[j] + _SWAP[x + y], row[j + 1] + gone, left + lost[j])
            new.append(left)
            if left < low:
                low = left
        if low > most:
            return 0.0
        row = new
    score = 1 - row[-1] / size
    return score if score >= least else 0.0


_START = r"^\W*(?:(?:hey|hi|ok|okay|um+|uh+|so|and|now|no|yes|yeah|please|voxdom|just|then|(?:can|could|would|will) you|go ahead and|" \
         r"i want to|i want you to|let's)\b\W*)*"
_END = r"(?=\W*(?:$|[,.;?!]|(?:and|then|for me|please|now|again)\b))"
_KIND = r"(?P<kind> (?:app|application|browser|website|site)| dot com)?"
_OPEN_IT = re.compile(_START + r"(?:open|launch|start|bring up|pull up|(?:go|switch|take me)(?: back| over)? (?:in)?to|"
                      r"(?P<ends>quit|close|exit))(?: up)?(?P<the> the| my)? (?P<name>[\w'’]+(?: [\w'’]+){0,3}?)" + _KIND + _END, re.I)
_SEARCH_IT = re.compile(_START + r"search (?P<name>[\w'’]+(?: [\w'’]+){0,2}?) for\b", re.I)
WRITE_TO = re.compile(_START + r"(?:(?:message|text|call|e-?mail|dm|ping|tell|ask|reply to|write to|facetime|"
                       r"(?:send|write) an? (?:message|text|e-?mail|dm) to)) (?P<name>[\w'’]+(?: [\w'’]+)?)", re.I)
# Words that point at something instead of naming it.
_POINTS = re.compile(r"\b(an?|the|it|my|your|his|her|him|their|them|our|us|me|you|to|of|in|on|at|from|with|about|for|this|these|"
                     r"those|if|saying|back|up|down|out|over|everyone|everybody|someone)\b", re.I)
AHEAD = 0.07       # the best has to be this much better than the next
ON_SCREEN = 0.05   # a name on screen is this much more likely


@dataclass
class Misheard:
    heard: str
    name: str
    sure: bool
    app: bool        # or a site; if not, a person
    harmless: bool   # opening or switching to it
    at: int          # where it is in the request
    score: float

    def corrected(self, request: str) -> str:
        return request[:self.at] + self.name + request[self.at + len(self.heard):]


@lru_cache(maxsize=1)
def _first_names() -> frozenset[str]:
    try:
        return frozenset(Path("/usr/share/dict/propernames").read_text().lower().split())
    except OSError:
        return frozenset()


def _letters(text: str) -> str:
    return re.sub(r"[\W_]", "", text.lower())


def _join(text: str) -> str:
    return "".join(_tokens(text)).lower()


_NAME = re.compile(r"[A-Z][\w'’]+(?: [A-Z][\w'’]+){0,2}")   # also inside longer texts ("Priya Shah, see you at 5, 3:41 PM")
_SITE = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b")


def expected(labels: list[str], apps: list[str] = (), sites: list[str] = (), most: int = 500) -> list[str]:
    """Names that may be said now, for the speech recognizer (Favoured in the app): apps, sites, and those on screen."""
    on_screen = (n for x in labels for n in (*_NAME.findall(x[:200]), *_SITE.findall(x[:200])))
    return list(dict.fromkeys((*apps, *sites, *on_screen)))[:most]


def _people(labels: list[str]) -> dict[str, list[str]]:
    """Names on screen: whole, first and last."""
    names = [n for x in labels for n in _NAME.findall(x)]
    return {n: [_join(n), *map(str.lower, _tokens(n))] for n in names}


def _things(names: list[str]) -> dict[str, list[str]]:
    """Apps and sites, whole and for short: "Brave Browser" is Brave, but "Google Chrome" Chrome, as other names start
    with Google too."""
    firsts = [t[0].lower() for n in names if (t := _tokens(n))]
    return {n: [_join(n)] + ([_join(" ".join(t[1:] if firsts.count(t[0].lower()) > 1 else t[:1]))] if len(t) > 1 else [])
            for n in names if (t := _tokens(n))}


def is_site(name: str) -> bool:
    return bool(_SITE.fullmatch(name.lower()))


def put_right(heard: str, changes: list[tuple[str, str]]) -> str:
    """What was heard, with names in it replaced: (as heard, the name), in the order they were said."""
    out, rest = "", heard
    for was, name in changes:
        before, found, after = rest.partition(was)
        if found:
            out, rest = out + before + name, after
    return out + rest


def surely_right(heard: str, changes: list[tuple[str, str]], apps: list[str], sites: list[str]) -> tuple[str, list]:
    """The request with the recognizer's changes that need no second look: the same letters ("Code Forces"), an app or a site.
    And the others: it may have been someone else's name, or a site that only the screen named."""
    known = {x for shorts in _things([*apps, *sites]).values() for x in shorts}
    fine = lambda was, name: _letters(was) == _letters(name) or _join(name) in known
    # A doubtful one stays as it was heard, and keeps its place.
    return put_right(heard, [(w, n if fine(w, n) else w) for w, n in changes]), [(w, n) for w, n in changes if not fine(w, n)]


def misheard(request: str, screen: list[str], apps: list[str] = (), sites: list[str] = ()) -> Misheard | None:
    """The app, site or person that was meant where the request names one that isn't there."""
    person = WRITE_TO.match(request)
    m = person or _SEARCH_IT.match(request) or _OPEN_IT.match(request)
    if not m:
        return None
    parts, said = m.groupdict(), m["name"]
    names = _people(screen) if person else _things([*apps, *sites])
    known = {t.lower() for n in [*screen, *names] for t in _tokens(n)}
    # "Pri Yanta hello": the name is both words, or only the first.
    said = [w for w in dict.fromkeys((said, said.split()[0]) if person else (said,)) if _tokens(w)]
    if any(_tokens(w)[0].lower() in known for w in said) or person and _POINTS.match(m["name"]):
        return None
    if person and said:
        first, *more = [w.lower() for w in _tokens(m["name"])]
        if not more or _known(more[0]):
            if len(first) >= 3 and any(t.startswith(first) for t in known):
                return None        # "Dan" is short for Daniel, not misheard
            said = said[-1:]       # "Dan yell": an ordinary word is already the message
    best: dict[str, tuple[float, str]] = {}
    for heard in said:
        low = heard.lower()
        needs = 0.75 if person else MAYBE
        if _POINTS.search(low) or not person and _NOT_AN_APP.search(low):
            needs = SAME        # "tell a gram", "read it"
        elif person and low in _first_names():
            needs = SAME        # a name spelled right is mostly someone who isn't on screen
        elif parts.get("the") and not parts.get("kind"):
            needs = SAME        # "the desktop", "my inbox": apps aren't called that
        elif not person and heard[:1].isupper():
            needs = SURE        # it was recognized as a name, maybe of an app that isn't here
        for name, shorts in names.items():
            for short in shorts:
                p = phones(short)
                score = alike(phones(heard), p, needs) if len(p) > 2 else 0.0
                if score > best.get(name, (0.0, ""))[0]:
                    best[name] = score, heard
    if not best:
        return None
    here = {_join(n) for n in screen}
    rank = lambda n: best[n][0] + ON_SCREEN * any(x in here for x in names[n])
    name = max(best, key=rank)
    score, heard = best[name]
    words = lambda n: {_join(n), *_tokens(n.lower())}
    if any(rank(name) - rank(n) < AHEAD for n in best if not words(name) & words(n)):
        return None
    # "Light mode" isn't LeetCode: several words that sound like one name are only surely that if they're really close.
    sure = score >= (SAME if " " in heard and not person else SURE)
    return Misheard(heard, name, sure, not person, not person and not parts.get("ends"), m.start("name"), round(score, 2))
