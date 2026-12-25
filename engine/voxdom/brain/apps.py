"""The apps on this Mac, so "start a Zoom meeting" opens Zoom instead of its website."""
from __future__ import annotations

from pathlib import Path

DIRS = ("/Applications", str(Path.home() / "Applications"), "/System/Applications", "/System/Applications/Utilities")

RUNNING = ("Finder",)   # always there, in none of these folders


def installed(dirs=DIRS, limit: int = 120) -> list[str]:
    names: dict[str, None] = {}   # in the order of `dirs`: past the limit, what came with the Mac goes first
    for d in dirs:
        try:
            names.update(dict.fromkeys(sorted(p.stem for p in Path(d).glob("*.app") if p.stem != "Voxdom")))
        except OSError:
            pass
    return sorted(list(names)[:limit], key=str.lower)
