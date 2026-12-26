"""Conversation memory: the last few commands, so follow-ups ("send that to Omar",
"open the first one", answering a question it asked) know what came before."""
from __future__ import annotations

import time


class Memory:
    TURNS = 6
    SECONDS = 15 * 60

    def __init__(self):
        self.items: list[dict] = []

    def remember(self, request: str, status: str, did: str, said: str) -> None:
        self.items.append({"t": time.time(), "request": request, "status": status, "did": did, "said": said})
        self.items = self.items[-self.TURNS:]

    @property
    def last(self) -> dict | None:
        return self.items[-1] if self.items else None

    def text(self) -> str | None:
        """For the prompt. No timestamps, so the text stays identical between the screen
        pre-read (while you talk) and the real run, and the pre-read can be reused."""
        now = time.time()
        lines = []
        for m in self.items:
            if now - m["t"] > self.SECONDS:
                continue
            line = f'- "{m["request"][:200]}"'
            if m["did"]:   # (on one line: a second one would read as another command)
                line += f' -> did: {" ".join(m["did"].split())}'
            said = " ".join((m["said"] or "").split())
            if said:
                verb = {"ask_user": "asked", "answer": "answered"}.get(m["status"], "said")
                line += f'; {verb}: "{said[:600]}"'
            if m["status"] in ("error", "stuck", "max_steps", "cancelled"):
                line += f" ({'stopped by the user' if m['status'] == 'cancelled' else 'did not finish'})"
            lines.append(line)
        return "\n".join(lines) or None
