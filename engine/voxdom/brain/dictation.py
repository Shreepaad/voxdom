"""Dictation: what you said, written out. Fillers are dropped here; only when you corrected yourself
("at five, no wait, six") does the model rewrite it, and only if it kept to your words."""
from __future__ import annotations

import re

_FILLERS = re.compile(r"(?:(?<=[.!?] )|(?<=^)|,? ?)\b(?:um+|uh+|uhm|erm|hmm+)\b(?:\.\.\.|…|[,.])?(?= |$)", re.I)
# Only the small words people stumble on: "very very good" and "New York, New York" are meant.
_TWICE = re.compile(r"\b(i|the|a|an|to|and|we|you|it|is|in|on|of|for|with|my|if|but|he|she|they)([ ,]+\1\b)+", re.I)
_CORRECTED = re.compile(r"\b(no,? wait|wait,? no|scratch that|strike that|i mean|or rather|sorry,|actually,? no|no,? actually|"
                        r"let me rephrase|delete that|never ?mind)\b", re.I)
# Said as its own phrase (with a pause around it), not "a new line of shoes".
_BREAKS = re.compile(r"(?:(?<=[,.?!] )|^)(?:new paragraph|new line|newline)\b[,.]?\s*| (?:new paragraph|new line|newline)[,.]\s*", re.I)


_SENTENCE = re.compile(r"(?<=[.!?])(?<!\b[DMS]r\.)(?<!\b[MS]s\.)(?<!\bMrs\.)(?<!\bSt\.)(?<!\bProf\.)(?<!\bvs\.)(?<!\b[ap]\.m\.) +")
_SCRATCH = re.compile(r"^(?:(?:no|oh|okay|ok|actually|wait)[,.]? )*(?:scratch|strike) that(?:[.,!;:] *|$)", re.I)


def _take_back(text: str) -> str:
    """"Ship it. Scratch that. Let's wait." -> "Let's wait.": the sentence before it goes. In the middle of
    a sentence ("at five, scratch that, six") how much is meant is the model's to tell."""
    kept: list[str] = []
    for s in _SENTENCE.split(text):
        rest = _SCRATCH.sub("", s)
        if rest != s:
            kept = kept[:-1]
        if rest:
            kept.append(rest[0].upper() + rest[1:] if rest != s else rest)
    return " ".join(kept)


def tidy(text: str) -> str:
    t = " ".join(_FILLERS.sub(" ", " ".join(text.split())).split())
    t = _TWICE.sub(r"\1", t)
    t = re.sub(r"\s+([,.?!])", r"\1", t).lstrip(",. ")
    t = _take_back(t)
    t = _BREAKS.sub(lambda m: "\n\n" if "paragraph" in m.group(0).lower() else "\n", t)
    t = re.sub(r" +\n", "\n", t)
    t = re.sub(r"(^|\n)(\w)", lambda m: m.group(1) + m.group(2).upper(), t)
    return t.strip(" ")


def corrected(text: str) -> bool:
    return bool(_CORRECTED.search(text))


def question(text: str) -> list[dict]:
    return [{"role": "user", "content": "Below is dictated text in which the speaker corrected themselves. Write it as "
             "they meant it: leave out what they took back and the words that take it back, change nothing else. "
             f"Do not answer it or add anything. Output only the text.\n\n{text}"}]


def kept_to(said: str, written: str) -> bool:
    """The rewrite only left words out: no new ones, and not nearly everything gone."""
    words = lambda t: re.findall(r"\w+", t.lower())
    s, w = words(said), words(written)
    new = [x for x in w if x not in set(s)]
    return bool(w) and len(new) <= max(1, len(w) // 10) and len(w) >= len(s) * 0.25
