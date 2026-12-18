"""Incremental parser over the model's line-based output (see schema.py).

Events: ("action", dict) when the first action line ends, so it can run while the
model keeps writing; then ("speech", delta) pieces of the `say:` line.
`speech_started` means every action line is written, so a step that won't be
spoken can stop generating right there.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .schema import open_quote, parse_action


@dataclass
class StreamParser:
    buf: str = ""
    action: dict | None = None
    thought: str = ""
    then: list = field(default_factory=list)
    _done_upto: int = 0       # buf[:_done_upto] is complete lines already handled
    _speech_start: int = -1
    _speech_emitted: int = 0
    complete: bool = False

    @property
    def n_actions(self) -> int:
        return (self.action is not None) + len(self.then)

    @property
    def speech_started(self) -> bool:
        return self._speech_start >= 0

    def feed(self, piece: str) -> list[tuple[str, object]]:
        self.buf += piece
        out: list[tuple[str, object]] = []
        while self._speech_start < 0:
            nl = self.buf.find("\n", self._done_upto)
            line_end = nl if nl >= 0 else len(self.buf)
            line = self.buf[self._done_upto:line_end].strip()
            if line.lower().startswith("say:"):
                start = self._done_upto + self.buf[self._done_upto:].lower().index("say:") + 4
                if start < len(self.buf) and self.buf[start] == " ":
                    start += 1
                self._speech_start = start
                break
            if nl < 0:
                break  # wait for the rest of this line
            # Quoted text can span several lines (an essay, a multi-paragraph message).
            while open_quote(self.buf[self._done_upto:nl]):
                nl = self.buf.find("\n", nl + 1)
                if nl < 0:
                    break
            if nl < 0:
                break  # the quote isn't closed yet: wait
            line = self.buf[self._done_upto:nl].strip()
            self._done_upto = nl + 1
            if not line:
                continue
            if line.lower().startswith("why:"):
                self.thought = line[4:].strip()
                continue
            a = parse_action(line)
            if a is None:
                continue
            if self.action is None:
                self.action = a
                out.append(("action", dict(a)))
            else:
                self.then.append(a)
        if self._speech_start >= 0:
            raw = self.buf[self._speech_start:]
            nl = raw.find("\n")
            upto = nl if nl >= 0 else len(raw)
            if upto > self._speech_emitted:
                out.append(("speech", raw[self._speech_emitted:upto]))
                self._speech_emitted = upto
            if nl >= 0:
                self.complete = True
        return out

    def final(self) -> dict | None:
        """The whole step. Also works when output stopped early or never ended its last line."""
        if self.action is None:
            # A last action line without a trailing newline.
            tail = self.buf[self._done_upto:].strip()
            if self._speech_start < 0 and tail:
                a = parse_action(tail)
                if a:
                    self.action = a
        speech = self.buf[self._speech_start:].split("\n", 1)[0].strip() if self._speech_start >= 0 else ""
        if self.action is None:
            if not speech:
                return None
            # Only a say: line (a reply to a question): treat it as the answer.
            self.action = {"tool": "answer", "element_id": None, "text": None}
        return {"thought": self.thought, **self.action, "then": list(self.then), "speech": speech}
