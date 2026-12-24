"""Splits what the model says into phrases, so the first one is spoken while it still writes."""
from __future__ import annotations

import re

_BOUNDARY = re.compile(r"([.!?;:])(\s|$)|(,)\s")


class ClauseChunker:
    """Split streaming text into speakable pieces at sentence/clause ends."""

    def __init__(self, min_comma_len: int = 28):
        self.buf = ""
        self.min_comma_len = min_comma_len

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out = []
        while True:
            cut = -1
            for m in _BOUNDARY.finditer(self.buf):
                if m.group(1) or (m.group(3) and m.start() >= self.min_comma_len):
                    cut = m.end()
                    break
            if cut < 0:
                break
            piece, self.buf = self.buf[:cut].strip(), self.buf[cut:]
            if piece:
                out.append(piece)
        return out

    def flush(self) -> list[str]:
        piece, self.buf = self.buf.strip(), ""
        return [piece] if piece else []
