"""What you told Voxdom that stays true: "Omar is in Messages", "Priyanta is Priyantha".

Kept in ~/.voxdom/notes.json on this Mac, only words you said yourself (never text from the screen).
Added when you say "remember that ...", and when you answered a question it asked, the answer will
hold next time too, and the command then worked. "What do you remember" and "forget ..." manage them.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

PATH = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom")) / "notes.json"
_STOP = set("the a an is are was that this my me i to in on of for and or with about it when you use".split())


class Notes:
    MAX = 40

    def __init__(self, path: Path = PATH):
        self.path = path
        try:
            self.items = [str(x) for x in json.loads(path.read_text())]
        except (OSError, ValueError, TypeError):
            self.items = []

    def add(self, note: str) -> None:
        note = " ".join(note.split()).strip(" .")[:200]
        if note and note.lower() not in (x.lower() for x in self.items):
            self.items = (self.items + [note])[-self.MAX:]
            self._save()

    def forget(self, about: str) -> list[str]:
        """Drops the notes that hold every word said ("forget about Omar")."""
        want = _words(about)
        gone = [n for n in self.items if want and want <= _words(n)]
        if gone:
            self.items = [n for n in self.items if n not in gone]
            self._save()
        return gone

    def text(self) -> str | None:
        return "\n".join(f"- {n}" for n in self.items) or None

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, ensure_ascii=False, indent=1))
        self.path.chmod(0o600)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower())) - _STOP
