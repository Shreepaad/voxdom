"""Names speech recognition couldn't spell, matched by sound to what's on screen.

"Priyanta", "Breanta" and "Pri Yanta" were all heard for Priyantha, whose name was in the sidebar.
Only words that aren't English are looked up, so ordinary words never get a suggestion.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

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
