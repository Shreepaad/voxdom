"""What the model is shown as the screen: the whole screen, or, when little changed, the
screen from an earlier step plus a short list of changes.

Why: the model keeps what it has read only for text identical from the start. A changed line
near the top of a big page (typing in the address bar, ticking a box, a menu opening) used to
make it re-read the whole page: 2-4 s on big Brave pages. Showing the earlier screen again
(already read) plus the changes costs only the changes.

When most of the screen changed (scrolling, a new page) a change list would be as long as the
screen and harder to follow, so the whole new screen is shown instead and becomes the new base.

Element numbers: snapshots number elements from the top, so one new element shifts every number
below it. While the base screen is reused, elements keep the number the model saw first
(matched by role and name), new elements get new numbers, and actions are translated back to
the real ids before they run.
"""
from __future__ import annotations

import difflib
import os
import re

# Below this size a screen is cheap to read whole (and simpler for the model).
MIN_CHARS = int(os.environ.get("VOXDOM_DIFF_MIN_CHARS", "2000"))
MAX_CHANGED_FRACTION = 0.2   # of the base screen's lines
MIN_CHANGED_LINES = 6        # small screens may always change this many lines
_ID = re.compile(r"\[(\d+)\]")


def _key(e) -> tuple:
    # Not the role: a search box often turns into a combobox when it opens, and it is still
    # the same field (matching is in order, so same-named elements elsewhere don't mix up).
    return (e.name, getattr(e, "context", None))


def _clip(s: str, n: int = 200) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def diff_lines(base: str, now: str) -> str | None:
    """The changes from `base` to `now` as a short list, "" if none, None if too many
    (or a different page / app / window)."""
    a, b = base.splitlines(), now.splitlines()
    if not a or not b or a[0] != b[0]:
        return None
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    out: list[str] = []
    changed = 0
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        changed += max(i2 - i1, j2 - j1)
        if changed > max(MIN_CHANGED_LINES, MAX_CHANGED_FRACTION * len(a)):
            return None
        if op == "replace" and i2 - i1 == j2 - j1:
            out += [f"- was: {_clip(x, 80)}\n  now: {_clip(y)}" for x, y in zip(a[i1:i2], b[j1:j2])]
            continue
        if op in ("delete", "replace"):
            out += [f"- gone: {_clip(x)}" for x in a[i1:i2]]
        if op in ("insert", "replace"):
            anchor = f'after "{_clip(a[i1 - 1], 60)}"' if i1 > 0 else "at the top"
            out += [f"- new {anchor}: {_clip(y)}" for y in b[j1:j2]]
    return "\n".join(out)


class ScreenView:
    def __init__(self):
        self.base_text: str | None = None
        self.tree = None                  # the tree the current numbering belongs to
        self.to_model: dict[int, int] = {}  # real element id -> number the model sees
        self.to_real: dict[int, int] = {}
        self.next_id = 1
        self.names: dict[int, str] = {}   # what each number stood for, also after it left the screen

    def _numbering(self, tree) -> tuple[dict[int, int], int]:
        """Numbers for `tree`'s elements: same as in the previous tree where the element is
        the same (role and name, in order), new numbers for new elements."""
        new = sorted(tree.elements.values(), key=lambda e: e.id)
        if self.tree is None:
            return {e.id: e.id for e in new}, max([e.id for e in new], default=0) + 1
        old = sorted(self.tree.elements.values(), key=lambda e: e.id)
        sm = difflib.SequenceMatcher(None, [_key(e) for e in old], [_key(e) for e in new], autojunk=False)
        m: dict[int, int] = {}
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                m[new[blk.b + k].id] = self.to_model[old[blk.a + k].id]
        nxt = self.next_id
        for e in new:
            if e.id not in m:
                m[e.id] = nxt
                nxt += 1
        return m, nxt

    def show(self, tree, commit: bool = True) -> tuple[str, str | None]:
        """(screen text, changes) for this step. `changes` is None when the whole screen is
        shown. With commit=False (reading ahead) nothing is remembered."""
        text = tree.text()
        if self.base_text is not None and self.tree is not None and len(self.base_text) >= MIN_CHARS:
            m, nxt = self._numbering(tree)
            now = _ID.sub(lambda g: f"[{m.get(int(g.group(1)), g.group(1))}]", text)
            changes = diff_lines(self.base_text, now)
            if changes is not None:
                if commit:
                    self.tree, self.to_model, self.next_id = tree, m, nxt
                    self.to_real = {v: k for k, v in m.items()}
                    self.names |= {n: tree.elements[i].name for i, n in m.items() if i in tree.elements}
                return self.base_text, changes
        if commit:  # the whole screen, with its own numbers: it becomes the new base
            self.base_text, self.tree = text, tree
            self.to_model = {e.id: e.id for e in tree.elements.values()}
            self.to_real = dict(self.to_model)
            self.next_id = max(self.to_model, default=0) + 1
            self.names |= {e.id: e.name for e in tree.elements.values()}
        return text, None

    def real_id(self, tree, model_id):
        """The element id in `tree` for a number the model used (unchanged if `tree` is not
        the one the numbering belongs to, e.g. a fresh snapshot inside a batch)."""
        if model_id is None or tree is not self.tree:
            return model_id
        try:
            return self.to_real.get(int(model_id), -1)
        except (TypeError, ValueError):
            return model_id
