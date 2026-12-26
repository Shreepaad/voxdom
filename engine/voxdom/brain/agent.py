"""The agent loop: screen -> model -> (guard) -> action -> settle -> repeat.

Environment-agnostic: works with BrowserSession (CDP) or NativeSession (the
Swift daemon's accessibility layer), anything with the `Env` methods below.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Protocol

from urllib.parse import urlsplit

from ..safety.guard import Guard, Verdict, shortcut_command
from ..safety.untrusted import as_lines, check_address, only_tell, typed_address
from . import apps, careful, prompt, recipient, sites
from .llm import LLM, MLXWorker
from .notes import Notes
from .screenview import ScreenView
from .schema import parse_drag, BATCHABLE, BY_TEXT, MAX_THEN, NEEDS_ELEMENT, TERMINAL, TOOLS, parse_action, tab_numbers
from .soundalike import WRITE_TO, is_site, misheard, put_right, sounds_like
from .stream import StreamParser

LOG_DIR = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom")) / "logs"


class Env(Protocol):
    async def snapshot(self) -> Any: ...
    async def execute(self, action: dict) -> Any: ...
    async def settle(self, kind: str = "full") -> None: ...
    async def screen_rect(self, element) -> list[float] | None: ...
    async def read_selection(self) -> str: ...
    async def replace_selection(self, text: str) -> Any: ...


Emit = Callable[[dict], Any]
Confirm = Callable[[str], Awaitable[bool]]
Look = Callable[[str], Awaitable[dict]]


@dataclass
class AgentResult:
    status: str                 # done | answer | ask_user | cancelled | error | stuck | max_steps
    speech: str = ""
    steps: list[dict] = field(default_factory=list)
    timings: dict = field(default_factory=dict)
    did: str = ""               # one-line summary of the actions taken (for the conversation memory)


class Agent:
    def __init__(self, llm: LLM, guard: Guard | None = None, worker: MLXWorker | None = None,
                 max_steps: int = 20):
        self.llm = llm
        self.guard = guard or Guard()
        self.worker = worker or MLXWorker.get()
        self.max_steps = max_steps
        self._cancel = asyncio.Event()
        # The inspector window is open: send what the model sees and decides (live only, never saved).
        self.inspect = False
        self.last_did = ""
        self._offered = ("", "", "")  # the last "Did you mean ...?" about the recognizer's names: heard, names, meant
        self.notes = Notes()          # what you told it that stays true

    def cancel(self) -> None:
        self._cancel.set()

    async def warm(self) -> None:
        prompt.APPS = apps.installed()
        await asyncio.wrap_future(self.worker.submit(self.llm.warm_prefix, prompt.system_messages()))
        # One real generation compiles the GPU kernels for this shape of request.
        await asyncio.wrap_future(self.worker.submit(
            self.llm.stream, prompt.build("warm up", "Page: \"Blank\" | about:blank", []), max_tokens=40))

    # ------------------------------------------------------------------ run

    async def run(self, request: str, env: Env, *, emit: Emit | None = None, confirm: Confirm | None = None,
                  look: Look | None = None, first_tree=None, selection: str | None = None,
                  extra: str | None = None, memory: str | None = None, meta: dict | None = None,
                  doubtful: list[tuple[str, str]] = ()) -> AgentResult:
        """`doubtful`: (what was heard, a name on screen that fits the sound better), see soundalike.surely_right."""
        self._cancel.clear()
        self.last_did = ""
        self._look = look
        self._last_look = ""
        self._last_ok: dict | None = None
        self._fails: dict[tuple, int] = {}          # action -> times it failed this command
        self._ok_count: dict[tuple, int] = {}       # action -> times it succeeded this command
        self._spots: dict[tuple, int] = {}          # (screen, position) clicked successfully -> step
        self._spot_warned: set = set()
        self._closed: list[str] = []                # titles of the tabs it closed
        self._handled: set[tuple] = set()           # (item, what was done) by `each`
        self._item_links: dict[int, tuple] = {}     # numbers given to list items that aren't on screen
        self._last_number = 1000                    # of those; the numbers of an earlier list aren't used again
        self._compared = False                      # the items of a list were shown together
        self._compared_url: str = ""
        self._compared_step: int | None = None
        self._each_say = ""                         # the last `each` in a sentence, if nothing else is said
        self._partial = ""                          # it couldn't do all of them: never just "done"
        self._opens_one = _opens_one(request)       # what "open the talk page" names, for _arrived
        self._pages: list[str] = []                 # pages seen looking for it
        self._last_url = ""
        self._returns = 0                           # times it was back on one of them
        self._screen_before: dict = {}              # action (or its spot) -> the screen it was done on
        self._opened: set = set()                   # clicks that opened a list
        self._no_effect: dict[tuple, set] = {}      # action -> screens where it changed nothing
        emit = emit or (lambda e: None)
        confirm = confirm or _deny
        history: list[dict] = []
        trace = {"request": request, "t0": time.time(), "steps": [], **(meta or {})}
        t_start = time.perf_counter()
        errors = 0
        blocked = 0
        repeats = resends = redos = already = refusals = 0
        tree = None
        self._worked: dict[tuple, int] = {}         # action -> step number where it succeeded
        self._read_left = ""                        # the unread rest of the last read
        self._amb_warned: set = set()
        self._not_named_warned: set = set()
        self._view = ScreenView()                   # whole screen, or earlier screen + changes
        self._sent: dict[str, int] = {}             # text already sent this command -> step
        self._sent_to: dict[str, set[str]] = {}     # the same text -> whose conversations it went to, where known
        self._recipients = recipient.asked(request)
        self._items_seen: set[str] = set()          # names of buttons, links and rows
        self._people: set[str] = set()              # those listed next to someone the message is for
        self._agreed: set[str] = set()              # who the user said yes to, under another name
        self._read_texts = [memory or ""]           # every screen of this command, and the answers before it
        self._doubtful = list(doubtful)             # names the recognizer put in, which may be someone else
        self._last_seen = None                      # the screen read last, also between actions of one step
        self._typed: str | None = None
        self._typed_step = 0
        self._unsent = False                        # typed text was still in its field after sending it
        self._landed: set[str] = set()              # typed text that was seen on screen, or its field had a value then
        self._lost = ""                             # text that didn't go into any field
        self._new_text = False                      # typed since the last click
        self._wrote = False                         # typed anything at all
        self._held: str | None = None               # why this done / ask_user isn't accepted yet
        self._held_before: set[str] = set()         # each is held back once per command
        self._request, self._memory = request, memory
        self._scrap = False                         # what was said makes no sense
        self._kind = None                           # what kind of request it is, and how surely
        self._doubt = None                          # a name it may have misheard, and how likely
        # The words the user said: this request and, for follow-ups, the earlier ones.
        self._request_words = request + " " + " ".join(re.findall(r'^- "([^"]*)"', memory or "", re.M))
        result = AgentResult("max_steps", _UNFINISHED)
        spoke_ack = False
        self._history_ref = history
        self._answers = _asked_about(memory, request)   # the request this one answers a question about
        self._running: list[Callable] = []          # stops what this command still has going
        self._reopened = False
        self._enough = 0.0                          # how likely what it did so far is all that was asked
        self._pressed: set[tuple] = set()           # kinds of control used, wherever they were
        self._not_these: list[str] = []             # what it used last time, which the user calls wrong
        self._several = bool(_SEVERAL.search(request))   # it may have more than one part
        self._been: set[int] = set()                # screens seen so far
        self._idle = 0                              # steps in a row that led to nothing new
        self._own_up = False                        # it can't go on: it has to say what isn't done
        self._failed_on: dict[tuple, str] = {}      # action -> the screen it failed on last
        self._hopeless: set[tuple] = set()          # those of them that can't work there
        self._same_error: dict[tuple, int] = {}     # (page, action without its numbers, error) -> times
        self._screens: dict[str, tuple[int, list[str]]] = {}   # what each screen said, for later ones -> after which step
        self._wait = True                           # for a page that is still loading: not after waiting in vain
        self._refused: tuple = (None, "")           # the action the last step was refused, and its screen
        self._first_screen = ""                     # before it did anything
        self._yes_to: list[str] = []                # the button just pressed, if the user said yes to it
        self._yes_who: set[str] = set()             # "send this to X (I heard Y)" questions they said yes to
        self._press: dict | None = None             # the last button pressed, and the screen it was pressed on
        self._waiting: dict[str, float] = {}        # questions that came up, and how likely the screen waits for an answer
        self._open_question = ""                    # one that is still open at the end
        self._unsure: dict | None = None            # one that can't be pressed twice, and nothing shows if it worked

        try:
            first_tree = first_tree if first_tree is not None else await env.snapshot()
            self._first_screen = first_tree.text()
            request, reply = await self._as_meant(request, memory, first_tree)
            trace.update(corrected=request != trace["request"], doubt=self._doubt)   # not the name: it's from the screen
            if reply is None and (only_talk := await self._only_talk(request, memory)) and self._scrap:
                reply = AgentResult("answer", "Sorry, I didn't catch that.")
            trace["kind"] = self._kind
            trace["start_ms"] = round((time.perf_counter() - t_start) * 1000)   # questions before the first step
            for step in range(self.max_steps):
                if reply is not None:
                    result = reply
                    break
                if self._cancel.is_set():
                    result = AgentResult("cancelled", "")
                    break
                _emit(emit, {"type": "state", "state": "thinking", "step": step + 1})
                t_snap = time.perf_counter()
                prev_tree = tree if step > 0 else None
                tree = first_tree if (step == 0 and first_tree is not None) else await env.snapshot()
                page_wait_ms = 0
                reopened = _windowless_app(tree)
                if reopened and not self._reopened:
                    # The app is in front with no window (its window was closed): bring one back,
                    # like clicking its Dock icon. Nothing on a windowless screen can be clicked,
                    # so the command could not continue (Messages after "close window").
                    self._reopened = True
                    await _safe(env.execute({"tool": "open_app", "text": reopened, "element_id": None}))
                    tree = await env.snapshot()
                if step > 0 and history and _page_loading(tree, history[-1]["action"]):
                    t_wait = time.perf_counter()
                    tree = await _wait_for_page(env, tree)
                    page_wait_ms = round((time.perf_counter() - t_wait) * 1000)
                tree = await self._second_look(env, tree, history)
                snap_ms = (time.perf_counter() - t_snap) * 1000
                self._look_around(tree, len(history))
                if history and not history[-1].get("changes_noted"):
                    # Tell the model what its last step visibly did: without it, an action whose
                    # target disappears (archive) or that shows nothing (call) looks undone.
                    last_h = history[-1]
                    last_h["changes_noted"] = True
                    together = last_h.get("batched")
                    before = prev_tree.text() if prev_tree is not None else ""
                    change = screen_change(before, tree.text())
                    events = env.take_events() if hasattr(env, "take_events") else []
                    if events:
                        # What the app itself reported (window closed, popover opened, focus moved).
                        last_h["result"] += "; app reported: " + "; ".join(events)
                    if last_h["action"]["tool"] not in _NO_SCREEN_CHANGE_EXPECTED and last_h["result"].startswith("ok"):
                        note = change or "no visible change on screen"
                        # Several actions ran in one step: the change belongs to all of them together.
                        last_h["result"] += f"; this step's actions together: {note}" if together else f"; {note}"
                    self._see_typed(last_h["action"], last_h.get("role"), last_h["target"], prev_tree, tree)
                    last_h["sent"] = _went_out(prev_tree, tree)
                    left = self._check_sent(last_h, tree)
                    if left:
                        last_h["result"] += "; " + left
                    if self._lost:
                        self._unsure = None   # known: it didn't
                    if self._unsure and self._unsure["step"] == len(history):
                        last_h["result"] += f'; nothing shows yet whether "{self._unsure["name"][:40]}" worked. It may have, so ' \
                                            "don't do it again: look for a sign of it, or say that you can't tell"
                    if any("expanded" in e.states and e.role == last_h.get("role") and _describe(tree, e.id) == last_h["target"]
                           for e in getattr(tree, "elements", {}).values()):
                        self._opened.add(_action_key(last_h))
                    if not change and not last_h["result"].startswith(("repeat", "error")) and not re.search("not clicked(?: yet,|:)|click it again$", last_h["result"]) and last_h["action"]["tool"] not in _NO_SCREEN_CHANGE_EXPECTED:
                        # On this screen it won't be run again (see _act).
                        self._no_effect.setdefault(_action_key(last_h), set()).add(_screen_key(tree.text()))
                self._count_idle(history, tree)
                here = _section_head(tree) if self._several else ""
                seen_on = None
                for h in history:   # on the same screen, "add the text and send" read as still to be done
                    seen_on = h.get("seen_on", seen_on)
                    h["elsewhere"] = self._several and seen_on != here
                    h["note"] = h.get("noted") if seen_on != here else None
                if history:
                    history[-1]["screens"] = self._other_screens(tree)
                screen_text, changes = self._view.show(tree)
                msgs = prompt.build(request, screen_text, history, selection if step == 0 else None, extra, memory,
                                    changes, [*self._doubtful, *sounds_like(request, _names(tree))], self.notes.text())
                wrong_page = False
                prev_url = _url_key(prev_tree)
                compared_here = self._compared and (not prev_url or not self._compared_url or prev_url == self._compared_url)
                if step > 0 and compared_here and re.search(r"\bopen\b", request, re.I) \
                        and _new_page(history[-1], prev_tree, tree):
                    if await self._arrived(history[-1], tree, msgs):
                        result = AgentResult("done", "" if spoke_ack else "It's open.")   # the one it chose from the list
                        break
                    if history[-1]["action"]["tool"] in ("click", "double_click", "navigate"):
                        wrong_page, self._enough = True, 0.0
                if step > 0 and not wrong_page and await self._was_all(history, tree):
                    result = AgentResult("done", "" if spoke_ack else "Done.")
                    break
                if step > 0 and self._opens_one and _new_page(history[-1], prev_tree, tree):
                    page = lambda t: (getattr(t, "url", "") or t.text().split("\n", 1)[0]).split("#")[0]
                    self._pages.append(page(prev_tree))
                    self._returns += page(tree) in self._pages
                    self._last_url = getattr(prev_tree, "url", "") or ""
                    if await self._arrived(history[-1], tree, msgs):
                        result = AgentResult("done", "" if spoke_ack else "It's open.")
                        break
                    if self._returns >= MAX_RETURNS:   # going round in circles
                        result = AgentResult("stuck", _WHICH_PAGE)
                        break
                t_wait = time.perf_counter()
                if (loaded := await self._until_loaded(tree, env, msgs)) is not None:
                    tree = loaded
                    page_wait_ms += round((time.perf_counter() - t_wait) * 1000)
                    self._look_around(tree, len(history))
                    screen_text, changes = self._view.show(tree)
                    msgs = prompt.build(request, screen_text, history, selection if step == 0 else None, extra, memory,
                                        changes, [*self._doubtful, *sounds_like(request, _names(tree))], self.notes.text())
                # Nothing it tried did anything: in real logs only 2 of 9 such commands still worked out, and
                # "restart the computer" went on for 19 steps. It has to say so now.
                give_up = len(history) >= MAX_TRIES and not any(h["result"].startswith("ok") and (
                    "no visible change" not in h["result"] or self._mac_key_again(h["action"])) for h in history)
                only = {"words": _REPLIES} if only_talk or give_up else {}
                if self._own_up or self._idle >= MAX_IDLE:   # free to answer, it made up what it hadn't found
                    only = {"words": _REPLIES} if _WANTS_ANSWER.search(request) else {"prefix": 'ask_user "I couldn\'t finish that: '}
                prep_ms = (time.perf_counter() - t_snap) * 1000 - snap_ms
                if self.inspect:
                    _emit(emit, {"type": "inspect_step", "step": step + 1, "request": request,
                                 "app": getattr(tree, "app", None) or "", "url": getattr(tree, "url", "") or "",
                                 "mode": "changes" if changes is not None else "whole",
                                 "prompt": msgs[-1]["content"], "elements": len(getattr(tree, "elements", {}) or {}),
                                 "page_wait_ms": page_wait_ms})

                if step > 0 and hasattr(env, "action_over"):
                    await _safe(env.action_over())
                out, stats, final, act_task, speech = await self._generate(
                    msgs, tree, env, emit, confirm, step, spoke_ack, **only)
                if not _valid(final) and act_task is None:
                    # Rare: no valid action line. Retry once with a reminder of the format.
                    trace["steps"].append({"raw": out, "error": "malformed, retrying"})
                    fix = msgs + [{"role": "assistant", "content": out},
                                  {"role": "user", "content": "That was not a valid action line. Reply again: "
                                   "an optional why: line, one action line such as `click 7`, then say:."}]
                    out, stats, final, act_task, speech = await self._generate(
                        fix, tree, env, emit, confirm, step, spoke_ack,
                        **only)
                if not _valid(final):
                    result = AgentResult("error", "Sorry, I got confused.")
                    trace["steps"].append({"raw": out, "error": "unparseable"})
                    break
                tool = final["tool"]
                status, detail = ("skipped", "")
                t_act = time.perf_counter()
                if act_task is not None:
                    status, detail = await act_task
                if tool == "open_tabs" and status == "error" and "aren't links" in detail and (ids := self._openers(final, tree)):
                    # Buttons open here, not in tabs: one after the other.
                    final = {**final, "tool": "click", "element_id": ids[0], "text": None,
                             "then": [{"tool": "click", "element_id": i, "text": None} for i in ids[1:]]}
                    tool = "click"
                    status, detail = await self._try(final, tree, env, emit, confirm)
                # More actions on the same screen ("then"), e.g. the rest of a form.
                batch: list[dict] = []
                then_note = ""
                # (one that was done before doesn't stop the rest: "click Alaska / click Nevada")
                if final.get("then") and status in ("ok", "repeat") and tool not in TERMINAL:
                    if tool in BATCHABLE and tool != "type_submit" and not _is_submit_key(final):
                        batch, then_note = await self._run_then(final, tree, env, emit, confirm)
                    else:
                        then_note = "extra actions not run: this action changes the page, plan them again"
                act_ms = (time.perf_counter() - t_act) * 1000  # left to wait for after generation ended
                step_rec = {"step": step + 1, "snapshot_ms": round(snap_ms), "prep_ms": round(prep_ms),
                            "act_wait_ms": round(act_ms), "prompt_tokens": stats.prompt_tokens,
                            "cached_tokens": stats.cached_tokens, "ttft_ms": round(stats.first_token_ms),
                            "gen_ms": round(stats.total_ms), "gen_tokens": stats.gen_tokens,
                            "speculative": bool(stats.marks.get("speculative")),
                            "stopped_early": bool(stats.marks.get("stopped_early")),
                            "wait_ms": round(stats.marks.get("wait_ms", 0)),
                            "read": getattr(tree, "timings", None) or None,
                            "reasoning_cut": bool(stats.marks.get("reasoning_cut")),
                            "rewritten": bool(stats.marks.get("rewritten")),
                            "changes_only": changes is not None, "page_wait_ms": page_wait_ms,
                            "raw": out, "status": status, "detail": detail, "then": batch,
                            "url": getattr(tree, "url", ""), "app": getattr(tree, "app", None) or getattr(tree, "front_app", None)}
                step_rec["screen_parts"] = screen_parts(tree.text())
                step_rec["enough"] = round(self._enough, 2)
                trace["steps"].append(step_rec)
                if self.inspect:
                    acts = [{"action": final, "status": status, "detail": detail}] + \
                           [{"action": b["action"], "status": b["status"], "detail": b["detail"]} for b in batch]
                    _emit(emit, {"type": "inspect_result", "step": step + 1, "output": out,
                                 "actions": acts, "note": then_note,
                                 "doubts": stats.marks.get("doubts") or [],
                                 "reasoning_cut": bool(stats.marks.get("reasoning_cut")),
                                 "timing": {k: step_rec[k] for k in ("snapshot_ms", "page_wait_ms", "prep_ms",
                                            "ttft_ms", "gen_ms", "gen_tokens", "prompt_tokens", "cached_tokens")}})
                if step == 0 and speech and tool not in TERMINAL:
                    spoke_ack = True

                if self._held:
                    history.append({"action": {k: final.get(k) for k in ("thought", "tool", "element_id", "text")},
                                    "target": None, "detail": self._held, "screen": hash(tree.text()),
                                    "result": f"not accepted: {self._held}", "changes_noted": True})
                    step_rec["status"], step_rec["detail"] = "held", self._held
                    continue
                if tool in ("done", "answer", "ask_user"):
                    say = final.get("speech", "")
                    if tool in ("answer", "ask_user") and (final.get("text") or "").strip():
                        say = self._told(tool, final["text"].strip())  # what was actually spoken (see _generate)
                    if tool == "done" and spoke_ack and step <= 1:
                        say = ""  # single action: the acknowledgement was enough
                    if not say.strip() and history and history[-1].get("detail") and history[-1]["result"].startswith("ok") \
                            and (history[-1]["action"]["tool"] == "look" or self._each_say):
                        # Ended right after looking without saying what it saw: say the look answer,
                        # otherwise the user hears nothing ("summarize this", "what is this about?").
                        say = self._each_say or history[-1]["detail"]
                        tool = "done" if history[-1]["action"].get("do") else "answer"
                        _emit(emit, {"type": "speech_delta", "text": say})
                        _emit(emit, {"type": "speech_end"})
                    if tool == "done" and (left := self._not_all()):
                        tool, say = "stuck", left
                    result = AgentResult(tool, say)
                    break
                if tool == "replace_selection":
                    result = AgentResult("done" if status == "ok" else "error",
                                         final.get("speech", "") if status == "ok" else detail)
                    break
                if status == "cancelled":
                    result = AgentResult("cancelled", "" if self._cancel.is_set() else "Okay, I won't.")
                    break
                if status == "blocked":
                    blocked += 1
                    if blocked >= 2 or tool not in ("type", "type_submit"):
                        result = AgentResult("error", f"I can't do that: {detail}.")
                        break

                self._last_ok = final if status == "ok" else None
                real = self._view.real_id(tree, final.get("element_id"))
                target = _describe(tree, real) or self._item_links.get(final.get("element_id"), (None, None))[1]
                if tool == "close_tabs" and status == "ok":
                    target = ", ".join(self._closed)[:300]
                    final = dict(final, element_id=None, text=None)   # the numbers it gave may be wrong
                acted_on = tree.find(real) if real is not None and hasattr(tree, "find") else None
                main = {k: final[k] for k in ("thought", "tool", "element_id", "text", "do", "button") if k in final}
                if status == "ok" and tool in ("click", "double_click", "key"):
                    self._partial = ""   # it's doing the rest by hand
                res = "ok" if status == "ok" else f"{status}: {detail}"
                if then_note and not batch:
                    res += f" ({then_note})"
                if status == "ok" and tool in ("click", "double_click") and _COUNTED.search(request) and (place := _place(tree, acted_on)):
                    res += f"; {place}"   # or it can't tell that "the third one" is what it opened, and goes back
                history.append({"action": main, "target": target, "detail": detail,
                                "role": acted_on.role if acted_on else None,
                                "screen": hash(tree.text()), "result": res})
                if self._several:   # later steps don't see this screen: what it noted there, and whose button it was
                    note = _IDS.sub("", final.get("thought") or "")   # the numbers are others by then
                    known = any(h.get("noted") == note for h in history)   # said again and again, it was believed over the screen
                    history[-1] |= {"noted": "" if known else note, "seen_on": _section_head(tree), "where": _heading(tree, acted_on)}
                for b in batch:
                    r = "ok" if b["status"] == "ok" else f'{b["status"]}: {b["detail"]}'
                    if b is batch[-1] and then_note:
                        r += f" ({then_note})"
                    history.append({"action": b["action"], "target": b.get("target"), "role": b.get("role"),
                                    "detail": b["detail"], "screen": hash(tree.text()), "result": r, "batched": True})
                    if b["status"] == "cancelled":
                        status = "cancelled"
                if status == "cancelled":
                    result = AgentResult("cancelled", "Okay, I won't.")
                    break
                for h in history[-(1 + len(batch)):]:
                    if h["result"].startswith("ok"):
                        self._worked.setdefault(_action_key(h), len(history))
                        self._ok_count[_action_key(h)] = self._ok_count.get(_action_key(h), 0) + 1
                        self._note_sent(h, step + 1)
                    elif not h["result"].startswith("repeat"):
                        if (h.get("detail") or "").startswith("nothing typed"):
                            self._lost = _norm(h["action"].get("text"))
                        self._fails[_action_key(h)] = self._fails.get(_action_key(h), 0) + 1
                repeats = repeats + 1 if status == "repeat" else 0
                refusals = refusals + 1 if status == "repeat" and detail.startswith("refused:") else 0
                self._refused = (self._asked_for(final, tree), tree.text()) if refusals else (None, "")
                resends = resends + 1 if status == "repeat" and detail.startswith("not sent again") else resends
                if resends >= 2:
                    # It keeps trying to send what already went out: the sending part is done, it just
                    # can't tell from the screen. Better to say so than "I seem to be stuck".
                    left = self._not_all()
                    result = AgentResult("stuck" if left else "done", left or "That's sent.")
                    break
                redos = redos + 1 if status == "repeat" and detail.startswith("not repeated:") else 0
                already = already + 1 if status == "repeat" and detail.startswith("not clicked:") and "already" in detail else 0
                if redos >= 2 or already >= 2:
                    # It keeps wanting to redo something that already worked (or undo a state that's already set):
                    # because the screen didn't visibly change, or it doubts an inverted label like "Unmute".
                    worked = any(h["result"].startswith("ok") and "no visible change" not in h["result"] and h["action"]["tool"] not in _LOOKS for h in history[-3:])
                    if self._enough < NOT_AGAIN and self._must_own_up():   # a part is still missing: not "Done."
                        continue
                    if left := self._not_all():
                        result = AgentResult("stuck", left)
                    elif _WANTS_ANSWER.search(request):
                        result = AgentResult("stuck", "I couldn't find a clear answer to that.")
                    elif self._not_picked(tree, history) or await self._surely_not_done(msgs):
                        result = AgentResult("stuck", _NOT_DONE)
                    else:
                        result = AgentResult("done", "It's like that already." if already >= 2 and not self._worked else
                                             "Done." if already >= 2 or worked or "it worked" in detail else
                                             "I did that, but I don't see a change on screen.")
                    break
                if refusals >= 2 and not self._own_up:   # more tries got nowhere either: say what isn't done
                    if self._not_all() or self._may_be_done(history) and await self._surely_done(msgs):
                        left = self._not_all()
                        result = AgentResult("stuck" if left else "done", left or "That's done.")
                        break
                    self._own_up = True
                    continue
                if repeats >= 3:
                    if self._must_own_up():
                        continue
                    result = AgentResult("stuck", _STUCK)
                    break
                errors = errors + 1 if status not in ("ok", "blocked", "repeat") else 0
                if errors >= 3:
                    if self._must_own_up():
                        continue
                    result = AgentResult("error", "That didn't work, sorry.")
                    break
                if _looping(history) and not self._mac_key_again(final):
                    if self._must_own_up():
                        continue
                    result = AgentResult("stuck", _STUCK)
                    break
                _emit(emit, {"type": "state", "state": "settling"})
                last = batch[-1]["action"] if batch else final
                t_settle = time.perf_counter()
                kind = _settle_kind(dict(last, element_id=self._view.real_id(tree, last.get("element_id"))), tree)
                await self._settle_and_preread(env, kind, last, request, history, extra, memory)
                step_rec["settle_ms"] = round((time.perf_counter() - t_settle) * 1000)
                if self.inspect:
                    _emit(emit, {"type": "inspect_settle", "step": step + 1, "settle_ms": step_rec["settle_ms"]})
            if result.status in ("stuck", "max_steps", "error") and self._unsure and await self._surely_done(msgs):
                self._unsure = None
            if result.status in ("stuck", "max_steps", "error") and (left := self._missing() or self._cannot_tell()):
                result = AgentResult("stuck", left)
            if result.status in ("stuck", "max_steps") and result.speech in (_STUCK, _UNFINISHED) and \
                    self._may_be_done(history) and await self._surely_done(msgs):
                result = AgentResult("done", "That's done.")   # it went on after it was finished
        except asyncio.CancelledError:
            result = AgentResult("cancelled", "")
            raise
        finally:
            for stop in self._running:   # stopped while the model was writing: its action must not go on
                stop()
            result.steps = trace["steps"]
            result.did = self.last_did = prompt.format_did(history)
            result.timings = {"total_ms": round((time.perf_counter() - t_start) * 1000)}
            trace.update(status=result.status, speech=result.speech, total_ms=result.timings["total_ms"])
            _write_trace(trace)
            _emit(emit, {"type": "agent_done", "status": result.status, "speech": result.speech})
            if hasattr(self.llm, "keep_prefix"):
                self.worker.submit(self.llm.keep_prefix, prompt.system_messages())
        return result

    async def _until_loaded(self, tree, env, msgs):
        """The page says that it's still loading, and what the request needs next isn't there yet: the screen once it
        is (at most LOAD_WAIT_S later). None: nothing to wait for. A page that is ready is never waited for."""
        if not self._wait or not await _loading(tree, env):
            return None
        # Next to nothing there yet, or the last step did nothing: that's what it waits for. Else it's asked: something
        # else may be loading. (Its answer alone wasn't enough: 0.1 to 0.7 for a list that wasn't there yet.)
        h = self._history_ref[-1] if self._history_ref else None
        if len(tree.text()) > EMPTY_CHARS and not (h and "no visible change" in h["result"]) and (
                not hasattr(self.llm, "yes") or 0.5 > await asyncio.wrap_future(self.worker.submit(
                    self.llm.yes, prompt.loading_question(msgs), checkpoint_before=prompt.checkpoints))):
            return None
        t0 = time.perf_counter()
        while not self._cancel.is_set():
            await asyncio.sleep(0.2)
            tree = await _safe(env.snapshot()) or tree
            if not await _loading(tree, env):
                break
            if time.perf_counter() - t0 > LOAD_WAIT_S:
                self._wait = False
                break
        return tree

    def _must_own_up(self) -> bool:
        """Some of a request with several parts worked: the next step has to say what is missing, instead of
        "I'm stuck". False: that isn't so, or it was given that step already."""
        if not self._several or not self._worked or self._partial or self._missing() or self._own_up:
            return False
        self._own_up = True
        return True

    def _count_idle(self, history, tree) -> None:
        """Counts the steps in a row that got nowhere: refused, failed, or back on a screen it had seen (a list
        opened and closed, two pages in turns). It's told once, and at MAX_IDLE it has to stop and say so."""
        now, h = _screen_key(tree.text()), history[-1] if history else None
        new = now not in self._been
        self._been.add(now)
        if h is None or h["result"].startswith("ok") and (h["action"]["tool"] in _SHOWS_NOTHING or self._mac_key_again(h["action"])):
            return
        self._idle = 0 if new and h["result"].startswith("ok") else self._idle + 1
        if self._idle == MAX_IDLE // 2:
            h["result"] += f"; the last {self._idle} steps got nowhere new, this way goes round in circles: do " \
                           "another part, or do it another way (another control, typing it, find, a menu)"

    async def _another_part(self, step: int | None, name: str) -> bool:
        """It used this before (at `step`) and did other things since. Is it for another part of the request now
        (back to the shop, Send in the next chat)? Asked only when it would be refused otherwise."""
        since = [h for h in self._history_ref[step or 0:] if h["result"].startswith("ok") and h["action"]["tool"] not in _LOOKS]
        if not self._several or not step or not since or not hasattr(self.llm, "choose"):
            return False
        steps = [prompt.format_step(h, h.get("sent") or "") for h in self._history_ref if h["result"].startswith("ok")]
        return 0.5 > await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.twice_question(self._request, steps, name)))

    def _note_sent(self, h: dict, step: int) -> None:
        """Remember text that went out (typed + Enter, or + a Send button), so it isn't sent twice."""
        a, detail = h["action"], h.get("detail") or ""
        if a["tool"] in ("type", "type_submit") and _norm(a.get("text")) or a["tool"] == "look":
            self._lost = ""   # typed after all, or it looked where the text went
        if a["tool"] == "type_submit" or (a["tool"] == "type" and a.get("submit")):
            if _norm(a.get("text")) and "still in the field" not in detail:
                self._sent.setdefault(_norm(a.get("text")), step)
            self._typed = None
        elif a["tool"] == "type" and _norm(a.get("text")):
            self._typed, self._typed_step, self._unsent = _norm(a.get("text")), step, False

    def _see_typed(self, a: dict, role: str | None, target: str | None, before, tree) -> None:
        """Did typed text go in? Its field has a value now (maybe written another way: a phone number), or
        the text is on screen. Not known without an element."""
        text = _norm(a.get("text")) if a["tool"] == "type" else ""
        if text and (role is None or _has(text, _norm(tree.text())) or any(
                e.value and e.role == role and _describe(tree, e.id) == target for e in getattr(tree, "elements", {}).values())):
            self._landed.add(text)
        if self._lost and _has(self._lost, _norm(tree.text())) and before is not None and not _has(self._lost, _norm(before.text())):
            self._lost = ""   # it appeared after all (picked from a list)

    def _look_around(self, tree, step: int) -> None:
        """Notes from each screen: who is listed, and whether a message left its field just now."""
        els = getattr(tree, "elements", {}).values()
        if self._several:
            head = _headings(tree)
            first = self._screens.pop(head, (step, []))[0]   # the step that led to it; the last one seen goes last
            self._screens[head] = first, _said_on(tree)
        self._read_texts.append(tree.text())
        if self._recipients:
            items = [e for e in els if e.role in recipient.ITEMS and e.name]
            self._items_seen |= {e.name for e in items}
            for e in items:
                if any(recipient.fits(r, e.name) for r in self._recipients):
                    self._people |= recipient.beside(e, tree)
        if self._last_seen is not None and (out := _went_out(self._last_seen, tree)):
            self._sent.setdefault(out, step)
            self._sent_to.setdefault(out, set()).add(self._open_with(self._last_seen))
        self._last_seen = tree

    def _other_screens(self, tree) -> list[tuple[int, str, str]]:
        """What the screens before this one said, for a request with several parts: (after which step, heading, text).
        The product seen two pages ago is still in the list there, and its weight is on its own page."""
        everywhere = set(_said_on(tree)).intersection(*(lines for _, lines in self._screens.values()))   # the menu
        out = []
        for head, (step, lines) in reversed(self._screens.items()):
            if head != _headings(tree) and (text := _in_short([x for x in lines if x not in everywhere], self._request)):
                own = [x for x in head.split("\n")[1:] if not all(x in other.split("\n") for other in self._screens)]
                out.insert(0, (step, own[0].strip("# ") if own else "", text))
        return out[-MAX_SCREENS:]

    def _seen_on(self, name: str, tree) -> str:
        """Where something that isn't on this screen was."""
        for head, (step, lines) in reversed(self._screens.items()):
            if head != _headings(tree) and any(_has(_norm(name), _norm(x)) for x in lines):
                return f'"{name[:40]}" was on the ' + (f"screen that step {step} opened" if step else "first screen") + ": go back there for it"
        return ""

    def _open_with(self, tree) -> str:
        return recipient.open_with(tree, self._items_seen) if self._recipients else ""

    def _missing(self) -> str:
        """Who hasn't got the message, when it's known that someone has."""
        if self._agreed:
            return ""   # which of the names that was isn't known
        got = sorted({w for to in self._sent_to.values() for w in to if any(recipient.fits(r, w) for r in self._recipients)})
        left = [r for r in self._recipients if not any(recipient.fits(r, w) or recipient.sounds_alike(r, w) for w in got)]
        return f'I sent it to {" and ".join(got)}, but I couldn\'t reach {" or ".join(left)}.' if got and left else ""

    async def _wrong_person(self, action: dict, el, tree) -> tuple[str, str] | None:
        """The open conversation is with someone the message isn't for: ("error", why). ("confirm", what) if it may be
        them under another name, so the user decides. None: it fits, nobody was named, or it can't be told who is open."""
        sending = recipient.sends(action, el)
        text = action.get("text") or ""
        if not self._recipients or not (sending or action["tool"] == "type" and text.strip()):
            return None
        if sending and action["tool"] != "type_submit" and not self._wrote and recipient.SEND_THIS.search(self._request):
            return None   # the draft that was there
        if action["tool"] in ("type", "type_submit", "key"):
            if not recipient.is_message_field(_field(el, tree)) or any(recipient.fits(r, text) for r in self._recipients) and len(text.split()) < 4:
                return None   # looking for them
        if any(recipient.fits(r, x) for r in self._recipients for x in recipient.labels(tree)):
            return None
        who = self._open_with(tree)
        if not who or who in self._agreed:
            return None
        names = ", ".join(self._recipients)
        listed = any(recipient.fits(r, x) for r in self._recipients for x in _names(tree))
        maybe = bool(_words(who) & _words(self._request)) or any(recipient.sounds_alike(r, who) for r in self._recipients) \
            or listed and who not in self._people
        if not maybe and hasattr(self.llm, "yes"):
            maybe = 0.5 < await asyncio.wrap_future(self.worker.submit(
                self.llm.yes, prompt.same_person_question(self._recipients, who)))
        if maybe:
            return ("confirm", f'send this to "{who[:40]}" (you said {names[:60]})') if sending else None
        return "error", f'not done: the open conversation is with "{who[:40]}", but the message is for {names}. Open theirs. ' \
                        f"If they aren't listed, don't send it to anyone else: say that you couldn't find them, or use " \
                        "ask_user if this may be them"

    def _unsure_who(self, action: dict, el, tree, asks: str) -> str:
        """What to ask before sending to someone whose name the recognizer put in, unless what it `asks` already says who."""
        if recipient.sends(action, el) and (action["tool"] in ("click", "double_click") or recipient.is_message_field(_field(el, tree))):
            for heard, name in self._doubtful:
                if not is_site(name) and any(recipient.fits(name, x) for x in recipient.labels(tree)) and not recipient.fits(name, asks):
                    return f'send this to {name[:40]} (I heard "{heard[:40]}")'
        return ""

    def _not_all(self) -> str:
        """What to say instead of "done"."""
        return self._partial or (_NOT_TYPED if self._lost else "") or self._missing() or self._cannot_tell() or \
            (f'It asks: "{self._open_question[:160]}" I left that for you.' if self._open_question else "")

    def _cannot_tell(self) -> str:
        return f'I pressed {self._unsure["name"][:40]}, but nothing on the screen shows whether it worked. I didn\'t press it again.' \
            if self._unsure else ""

    def _told(self, tool: str, text: str) -> str:
        """An answer to a command, while nothing shows that it worked: "The order is placed" would be made up."""
        return text if tool != "answer" or _WANTS_ANSWER.search(self._request) else self._cannot_tell() or text

    async def _second_look(self, env, tree, history):
        """It pressed something and the screen is still the same. If pressing it again would do it twice (send, buy,
        add), a slow page gets time to answer; after that it counts as maybe done. Returns the screen now."""
        if self._unsure and history and history[-1]["action"]["tool"] in ("look", "read", "hover") \
                and careful.still(tree.text()) != self._unsure["screen"]:
            self._unsure = None   # it changed on its own, so that was the answer
        press, self._press = self._press, None
        if press is None or self._unsure or careful.still(tree.text()) != press["screen"]:
            return tree
        if self._typed and _field_with(tree, self._typed) and press["name"] == "Enter":
            return tree   # still in its field, so it wasn't sent (see _check_sent)
        if not press["risky"] and not (hasattr(self.llm, "yes") and TWICE < await asyncio.wrap_future(
                self.worker.submit(self.llm.yes, prompt.once_question(self._request, press["name"])))):
            return tree
        end = time.perf_counter() + SLOW_S
        while time.perf_counter() < end and not self._cancel.is_set():
            await asyncio.sleep(0.25)
            tree = await _safe(env.snapshot()) or tree
            if careful.still(tree.text()) != press["screen"]:
                return tree
        self._unsure = dict(press, step=len(history))
        return tree

    async def _twice(self, action: dict, el, name: str, tree) -> str:
        """Why this may not be pressed: it may do again what may have worked already."""
        if not self._unsure or not _presses(action, el) or _AGAIN.search(self._request) or _MANY.search(self._request):
            return ""
        was, since = self._unsure["name"], self._history_ref[self._unsure["step"]:]
        if self._new_text and any(h["action"]["tool"] == "type" and h["result"].startswith("ok") for h in since):
            return ""   # for something else
        if _is_submit_key(action) and self._typed and (f := _field_with(tree, self._typed)) and recipient.is_message_field(f):
            return ""   # still in its field: the button wasn't Send
        if _norm(name) != _norm(was):
            if not hasattr(self.llm, "yes") or TWICE > await asyncio.wrap_future(self.worker.submit(
                    self.llm.yes, prompt.same_again_question(self._request, was, name))):
                return ""
        return f'refused: "{was[:40]}" may have worked in step {self._unsure["step"]}, though nothing shows it, and this could do it ' \
               "twice. Look for a sign of it (scroll, or where it would be listed), or say with answer that you can't tell"

    async def _loses(self, action: dict, el, tree) -> tuple[str, float]:
        """A question came up on the way ("Report exists. Replace it?"): what it says, and how likely pressing this
        loses something the user didn't say may go."""
        tool = action["tool"]
        if not (tool in ("click", "double_click") or _is_submit_key(action)) or not hasattr(self.llm, "yes"):
            return "", 0.0
        if tool != "key" and el is None:
            el = next((e for e in getattr(tree, "elements", {}).values() if _norm(e.name) == _norm(action.get("text"))), None)
        if tool != "key" and (el is None or el.role not in ("button", "clickable", "link", "menuitem")):
            return "", 0.0
        block = careful.question(tree, None if tool == "key" else el, self._first_screen)
        if not block:
            return "", 0.0
        ask = lambda q: asyncio.wrap_future(self.worker.submit(self.llm.yes, q))
        p = await ask(prompt.loses_question("\n".join(block), "Enter" if tool == "key" else el.name))
        if p > LOSES and await ask(prompt.may_go_question(self._request)) > MAY_GO:
            p = 0.0
        return " ".join(careful.words(block)), p

    async def _waits(self, tree) -> str:
        """What a question says that came up on the way and is still open: nothing happens until it's answered."""
        block = careful.pending(tree, self._first_screen) if self._worked and hasattr(self.llm, "yes") else []
        if not block:
            return ""
        key = "\n".join(block)
        if key not in self._waiting:
            self._waiting[key] = await asyncio.wrap_future(self.worker.submit(self.llm.yes, prompt.waiting_question(key)))
        return " ".join(careful.words(block)) if self._waiting[key] > WAITS else ""

    def _check_sent(self, h: dict, tree) -> str:
        """After typing, did the next click or Enter send it? Told by the text itself (it left its
        field), not by the button's name: Messages' emoji button was clicked as "Send" and taken
        for sent. Returns what to tell the model when it's still there."""
        a, text = h["action"], self._typed
        pressed = a["tool"] == "key" and _is_submit_key(a)
        clicked = a["tool"] == "click" and h.get("role") == "button"
        if not text or not h["result"].startswith("ok") or not (pressed or clicked):
            return ""
        field = _field_with(tree, text)
        if field is not None:
            self._unsent = pressed   # a button may have had another purpose (a form's checkbox)
            return f'the typed text is still in the {field.role}' + (f' "{field.name[:40]}"' if field.name else "")
        self._typed, self._unsent = None, False
        # Enter empties a field by sending. A click may have cancelled instead: then the text
        # isn't anywhere on screen.
        shown = _has(text, _norm(tree.text()))
        if not pressed and not shown and text not in self._landed:
            self._lost = text
            return "the typed text was never seen in a field or on screen, so it was probably not sent"
        if pressed or shown:
            self._sent.setdefault(text, self._typed_step)
        return ""

    async def _finished(self, msgs) -> bool:
        """Ask the model the plain question before accepting "done". While planning the next step it
        often claims success ("the game is playing itself"); asked only this, it sees the screen
        doesn't show it. Once per command: after that its answer stands."""
        if self._unsure and await self._surely_done(msgs):
            self._unsure = None   # it found the sign
        self._open_question = await self._waits(self._last_seen) if self._last_seen is not None else ""
        if self._open_question and "question" not in self._held_before:
            self._held_before.add("question")
            return False
        if "check" in self._held_before or not self._history_ref:
            return True
        ok = not await self._surely_not_done(msgs)
        if not ok:
            self._held_before.add("check")
        return ok

    async def _as_meant(self, request: str, memory: str | None, tree) -> tuple[str, AgentResult | None]:
        """The request with a misheard name put right, or a question about it if that's unsure or can't be undone."""
        here = [*prompt.APPS, *(getattr(tree, "apps", None) or [])]
        known = [*sites.SEARCH, *(a for a in sites.ALIASES if " " not in a)]
        if asked := _DID_YOU_MEAN.search(memory or ""):   # the last thing it said
            if _NO.match(request):
                return request, AgentResult("answer", "Okay. Please say it again.")
            said, name, meant = self._offered
            m = _YES.match(request) and misheard(asked[1], [asked[2]], here, known)
            if _YES.match(request) and (said[:200], name) == (asked[1], asked[2]):
                request = meant
            elif m and m.name == asked[2]:
                request = m.corrected(asked[1])
            elif not self._doubtful:
                return request, None
            else:
                return self._doubtful_name(request, memory, _names(tree))
        elif self._doubtful:
            return self._doubtful_name(request, memory, _names(tree))
        else:
            m = misheard(request, _names(tree), here, known)
            if m is None or f'"{request}"; asked: "Did you mean {m.name}?"\n- "no' in (memory or ""):
                return request, None
            if m.app and m.score < 1:   # not even a sure one is taken on sound alone: "Vercel" was Visual Studio Code
                p = await asyncio.wrap_future(self.worker.submit(
                    self.llm.yes, prompt.meant_question(request, m.corrected(request)))) if hasattr(self.llm, "yes") else 0.0
                self._doubt = m.name, round(p, 2)
                if p < (NOT_MEANT if m.sure else WAS_MEANT):
                    return request, None
                m.sure = m.sure and p >= WAS_MEANT
            if not (m.harmless and m.sure):
                return request, AgentResult("ask_user", f"Did you mean {m.name}?")
            request = m.corrected(request)
        return self._now_means(request), None

    def _now_means(self, request: str, said: str | None = None) -> str:
        self._request, self._opens_one = request, _opens_one(request)
        self._recipients = recipient.asked(request)
        self._several = bool(_SEVERAL.search(request))
        self._request_words += " " + (request if said is None else said)
        return request

    def _doubtful_name(self, request: str, memory: str | None, screen: list[str]) -> tuple[str, AgentResult | None]:
        """The recognizer took names from the screen for what it heard. A message to one of them waits for a yes, like any
        misheard name; otherwise the model is told what was heard."""
        meant = put_right(request, self._doubtful)
        to = [*recipient.asked(meant), *([m["name"]] if (m := WRITE_TO.match(meant)) else [])]
        names = " and ".join(dict.fromkeys(n for _, n in self._doubtful if any(recipient.fits(n, x) for x in to)))
        sited = put_right(request, [(w, n) for w, n in self._doubtful if is_site(n)])
        if not names and (m := misheard(sited, screen)):   # someone by how it sounds, as without the recognizer's names
            names, meant = m.name, m.corrected(sited)
        if names and f'"{request[:200]}"; asked: "Did you mean {names}?"\n- "no' in (memory or ""):
            self._doubtful = []
            return request, None   # they said no to that
        if names:
            self._offered = request, names, meant
            return request, AgentResult("ask_user", f"Did you mean {names}?")
        # A site the recognizer took from the screen is acted on, but isn't among the words the user said.
        return self._now_means(meant, put_right(request, [(w, n) for w, n in self._doubtful if not is_site(n)])), None

    async def _only_talk(self, request: str, memory: str | None) -> bool:
        """It's a remark about what was done, or no request at all: only a reply fits, never an action.
        An answer to a question it asked can be any scrap ("number 3")."""
        last = _last_turn(memory)
        if not hasattr(self.llm, "choose") or "asked" in last:
            return False
        ask = lambda fn, *a: asyncio.wrap_future(self.worker.submit(fn, *a))
        kind, p = await ask(self.llm.choose, prompt.kind_question(request, last.get("did", "")), prompt.KINDS)
        self._scrap = kind == prompt.SCRAP and p > SURELY_SCRAP
        self._kind = kind, round(p, 2)
        if kind != prompt.ASKS:
            return p > 0.6
        if last.get("did") and await ask(self.llm.yes, prompt.wrong_question(request, last["did"])) > 0.6:
            did = re.sub(r'(?:^|; )(?:(?!; )[^"]|"[^"]*")* \(failed\)', "", last["did"])
            self._not_these = re.findall(r'"([^"]+?)(?: \(in: [^"]*)?"', did)[-1:]
        return False

    def _called_wrong(self, name: str, el) -> bool:
        """It's what the user just said was the wrong one, or a control of it ("Archive Compiler notes").
        Not a button that was only pressed for it, like "Close window"."""
        return any(name == n and (el is None or el.role != "button") or
                   " " in n and name != n and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", name) for n in self._not_these)

    def _asks_next(self, h: dict) -> bool:
        """Whether _was_all will most likely ask after this step, as far as that's known before the next screen."""
        return hasattr(self.llm, "choose") and h["result"].startswith("ok") and h["action"]["tool"] not in _LOOKS \
            and not (self._compared or _WANTS_ANSWER.search(self._request)
                     or self._several and _WRITES.search(self._request) and not self._sent)

    async def _was_all(self, history, tree) -> bool:
        """Whether what worked so far is all that was asked for, so nothing more may be done."""
        if not hasattr(self.llm, "choose") or _WANTS_ANSWER.search(self._request):
            self._enough = 0.0
            return False
        if self._not_all() or self._typed:   # (text that hasn't been sent yet)
            self._enough = 0.0
            return False
        done = [h for h in history if h["result"].startswith("ok") and h["action"]["tool"] not in _LOOKS]
        if not done or done[-1] is not history[-1] or "no visible change" in history[-1]["result"]:
            if not done or (not history[-1]["result"].startswith("repeat:") and history[-1]["action"]["tool"] not in _LOOKS):
                self._enough = 0.0
            return False
        if self._several and _WRITES.search(self._request) and not self._sent:
            self._enough = 0.0   # "... and tell Priya": opening her chat counted as telling her
            return False
        if not done[-1].get("sent") and not prompt.MEDIA_NOTE.search(done[-1]["result"]) and any(
                self._spots.get(_spot(tree, e)) == len(history) and not (done[-1].get("target") or "").startswith(e.name)
                for e in getattr(tree, "elements", {}).values() if e.bounds and e.name):
            return False   # Mute became Unmute: a video that starts muted was turned on by that, so it has to look
        listed = self._compared_step if self._compared_step is not None else len(history)
        steps = [prompt.format_step(h, h.get("sent") or "") +
                 (" (picked after comparing the whole list)" if h in history[listed + 1:] and h["action"]["tool"] in
                  ("click", "double_click", "navigate") else "") for h in done]
        left = getattr(self.llm, "asks_left", False)
        p = await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.enough_question(self._answers or self._request, steps, left)))
        self._enough = 1 - p if left else p
        if self._enough > ENOUGH and await self._part_left(steps):
            self._enough = 0.0
            return False
        # After "no, the other one" it's never as sure: what was said is also about the one before.
        picked = self._not_these and done[-1]["action"]["tool"] == "click" and done[-1].get("role") != "button"
        return self._enough > (NOT_AGAIN if picked else ENOUGH) and not await self._waits(tree)

    async def _part_left(self, steps: list[str] | None = None) -> str:
        """The last part of a request with several, if it isn't done: the one that gets left out."""
        part = _last_part(self._request) if self._several and not self._answers else ""
        steps = steps or [prompt.format_step(h, h.get("sent") or "") for h in self._history_ref
                          if h["result"].startswith("ok") and h["action"]["tool"] not in _LOOKS]
        if not part or not steps or not hasattr(self.llm, "choose"):
            return ""
        p = await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.last_part_question(self._request, steps, part)))
        return part if p < PART_LEFT else ""

    def _may_be_done(self, history) -> bool:
        """Whether "I'm stuck" may turn out to be "it's done": not for a question (it needs its answer),
        nor when the last thing it really tried failed, or only part of a list worked."""
        real = [h["result"] for h in history if not h["result"].startswith(("repeat", "not accepted"))
                and h["action"]["tool"] not in ("find", "scroll", "look")]   # looking for what it just archived
        return bool(real) and real[-1].startswith("ok") and not self._not_all() and not _WANTS_ANSWER.search(self._request)

    async def _arrived(self, h: dict, tree, msgs) -> bool:
        """"Open the talk page": a click opened a new page. It's the one if it goes by the name you said and
        the model agrees, or, by another name ("this video's channel"), if the model is surer."""
        if h["action"]["tool"] not in ("click", "double_click", "navigate"):
            return False
        page = f'{h.get("target") or ""} {h["action"].get("text") or ""} {tree.text().split(chr(10), 1)[0]} {getattr(tree, "url", "")}'
        asked = self._opens_one or set()
        if asked & {"next", "previous"} and _turned(self._last_url, getattr(tree, "url", "") or ""):
            return True   # the same address with another page number
        named = asked <= set(re.findall(r"[a-z0-9]+", page.lower()))
        if not hasattr(self.llm, "yes") or _RESULTS.search(getattr(tree, "url", "") or ""):
            return False
        p = await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.finished_question(msgs), checkpoint_before=prompt.checkpoints))
        return p > (0.5 if named else 0.6)   # a channel page it had reached: 0.69

    async def _surely_done(self, msgs) -> bool:
        return hasattr(self.llm, "yes") and SURELY_DONE < await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.finished_question(msgs), checkpoint_before=prompt.checkpoints))

    async def _surely_not_done(self, msgs) -> bool:
        return hasattr(self.llm, "yes") and SURELY_NOT > await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.finished_question(msgs), checkpoint_before=prompt.checkpoints))

    def _not_picked(self, tree, history) -> str | None:
        """Opening a list or typing into it to narrow it down doesn't choose anything yet."""
        h = next((h for h in reversed(history) if h["result"].startswith("ok")), None)
        if h is None or _OPEN.search(self._request):
            return None
        els = list(getattr(tree, "elements", {}).values())
        if h["action"]["tool"] == "type" and _norm(h["action"].get("text")):
            text = _norm(h["action"]["text"])
            e = next((e for e in els if e.role == "option" and text in _norm(e.name) and "selected" not in e.states), None)
            if e is not None:
                shown = self._view.to_model.get(e.id, e.id)
                return f'typing only narrowed the list down; "{e.name[:40]}" is [{shown}] in it and not picked yet'
            if h.get("role") == "combobox" and not h["action"].get("submit"):
                combo = next((x for x in els if x.role == "combobox" and h.get("target") in (x.name, _describe(tree, x.id))), None)
                if (combo is not None and "expanded" in combo.states) or any(x.role in ("listbox", "option") for x in els):
                    return f'typing only filtered the dropdown; pick an option or press Enter to select "{h["action"]["text"][:40]}"'
        elif h["action"]["tool"] == "click" and h.get("target") is not None:
            e = next((e for e in els if e.role == h.get("role") and "expanded" in e.states and e.role in _LISTS
                      and h["target"] in (e.name, _describe(tree, e.id))), None)
            if e is not None:
                return f'the list of "{e.name[:40]}" was opened, but nothing was picked from it yet'
        return None

    def _undone(self, key, tree) -> bool:
        """The screen is back to how it was before that click (a list opened, then closed again
        without a choice): clicking it again isn't a repeat."""
        return self._screen_before.get(key) == _screen_key(tree.text())

    @staticmethod
    async def _to_clipboard(text: str) -> None:
        proc = await asyncio.create_subprocess_exec("/usr/bin/pbcopy", stdin=asyncio.subprocess.PIPE)
        await proc.communicate(text.encode())

    def _reopens(self, key, el) -> bool:
        """That click opened a list, which is closed now: opening it again picks the next one."""
        return key in self._opened and el is not None and "expanded" not in el.states

    def _hold(self, action: dict, tree) -> str | None:
        """A reason not to finish yet, from what happened on screen. Each kind is given once: the
        model may know better (a draft that should stay a draft)."""
        tool, why, kind = action["tool"], None, ""
        hist = [h for h in self._history_ref if h["action"]["tool"] not in TERMINAL]
        if tool == "done":
            field = _field_with(tree, self._typed) if self._unsent and self._typed else None
            if field is not None:
                kind, why = "unsent", f'the typed text is still in the {field.role}, so it was not sent'
            elif hist and not any(h["result"].startswith(("ok", "repeat")) for h in hist):
                kind, why = "failed", "every step so far failed, so nothing was done"
            elif self._partial:
                kind, why = "partial", f"{self._partial} Do the rest another way, or say that in say:"
            elif left := self._missing():
                kind, why = "missing", f"{left} Look for them; if they aren't there, say so with answer"
            elif self._lost:
                kind, why = "lost", f'"{self._lost[:60]}" didn\'t go into any field: type it into the right one, or look to check'
            elif hist and hist[-1]["result"].startswith("ok") and "choose the option next" in (hist[-1].get("detail") or ""):
                kind, why = "open", "the list was only opened, nothing is chosen in it yet"
            elif hist and "not run" in hist[-1]["result"]:
                kind, why = "planned", "the last action you planned was not run, because the screen changed first: do it now if it's still needed"
            elif (left := self._not_picked(tree, hist)):
                kind, why = "open", left
        elif tool == "ask_user" and not hist and (names := _said_names(self._request)) \
                and not names & set(re.findall(r"\w+", tree.text().lower())):
            # "Who is Omar?" without having looked anywhere.
            kind, why = "first", _LOOK_FIRST
        elif tool == "ask_user" and hist and re.search(r"\bpasswords?\b", f'{action.get("thought")} {action.get("text")}', re.I):
            kind, why = "password", "passwords are the user's to fill in, not yours: leave it empty and do the rest of the request"
        elif tool == "ask_user" and any(h["result"].startswith("error") and h["action"].get("element_id") is None
                                        and h["action"]["tool"] in BY_TEXT | {"find"} for h in hist):
            # It looked for something, didn't find it, and gives up: point at what's left to try.
            typed_in = {h.get("target") for h in hist if h["action"]["tool"] in ("type", "type_submit")}
            fields = [e for e in getattr(tree, "elements", {}).values()
                      if e.role in _SEARCH_ROLES and _describe(tree, e.id) not in typed_in]
            if fields:
                shown = self._view.to_model.get(fields[0].id, fields[0].id)
                kind, why = "look", f"not looked everywhere yet: [{shown}] {fields[0].role} on this screen can search for it"
            elif _MORE.search(tree.text()) and not any(h["action"]["tool"] == "scroll" for h in hist):
                kind, why = "look", "not looked everywhere yet: this screen goes on when scrolled"
        if why is None or kind in self._held_before:
            return None
        self._held_before.add(kind)
        return why

    def _other_app(self, action: dict, tree) -> tuple[str, str] | None:
        """Quitting an app the user didn't name: ("error", why) if they named another running one
        ("quit Chrome" quit Brave), ("confirm", why) if they named none."""
        front = getattr(tree, "front_app", "") or ""
        wanted = _APP_WORD.sub("", (action.get("text") or "").strip()) or front
        if wanted == front and _THIS_APP.search(self._request):
            return None
        apps = list(getattr(tree, "apps", None) or [])
        name = max(apps, key=lambda a: _named(a, wanted), default=wanted)
        name = name if _named(name, wanted) else wanted
        for said in (self._request, self._request_words):   # this request, else the ones before it
            best = max(apps, key=lambda a: _named(a, said), default=name)
            if _named(best, said) > _named(name, said):
                return "error", f'not done: the user said "{self._request}", which names {best}, not {name}'
            if _named(name, said):
                return None
        return "confirm", f"quit {name}"

    def _mac_key_again(self, action: dict) -> bool:
        """"Turn the volume up three times": volume, brightness and track keys never show on screen."""
        return action["tool"] == "key" and bool(_MAC_KEY.match(action.get("text") or "") and _MANY.search(self._request))

    def _wrong_pick(self, action: dict, el, tree) -> str | None:
        """"Message Grace" - "Which Grace?" - "number 3": the one picked must still be a Grace, not the third
        row on screen, and not Grace Hopper 1 when the items are numbered. Refused every time: it may
        message the wrong person."""
        want = _said_names(self._answers or "")
        if not want or action["tool"] not in ("click", "double_click", "type", "type_submit") or not hasattr(tree, "elements"):
            return None
        label = lambda e: e.context or (e.name if e.role in _ROW_ROLES | {"link"} else "")
        if el is None and action["tool"] != "type":
            t = _norm(action.get("text"))
            el = next((e for e in tree.elements.values() if t and _norm(label(e)) == t), None)
        if el is None or not label(el):
            return None
        this = label(el)
        fits = lambda t: bool(want & set(re.findall(r"\w+", t.lower())))
        good = [label(e) for e in tree.elements.values() if _one_list(e, el) and bool(e.context) == bool(el.context)
                and (not el.context or e.name == el.name) and label(e) != this and fits(label(e))]
        n = _PICK.search(self._request).group(1).lower()
        n = n if n.isdigit() else str(_NUMBERS.index(n) + 1) if n in _NUMBERS else None   # "the second": by place
        numbered = [x for x in [this] * fits(this) + good if re.search(r" #?\d{1,3}$", x)]
        there = [x for x in numbered if n and re.search(rf"\D{n}$", x)]
        more = n and numbered and not there and _MORE.search(tree.text())
        if not good and not fits(this) or fits(this) and not (this in numbered and this not in there and (there or more)):
            return None
        why = f'not done: this is "{this[:40]}", but the user asked "{self._answers[:60]}" and answered "{self._request[:40]}". '
        if more:
            return why + f'Use find "{re.sub(r"[0-9]+$", n, numbered[0])}"'
        return why + "What fits on this screen: " + ", ".join(f'"{x[:40]}"' for x in (there or good)[:5])

    def _not_the_named(self, action: dict, el, tree) -> str | None:
        """They said "Grace Hopper 9" and this is the button of Grace Hopper 1, or of the row below hers.
        Said once for each button: it may be right after all ("... and the one below")."""
        if el is None or not el.context or action["tool"] not in ("click", "double_click", "type", "type_submit") \
                or not hasattr(tree, "elements"):
            return None
        flat = lambda t: " ".join(re.findall(r"\w+", t.lower()))
        request, this = f" {flat(self._request)} ", flat(el.context)
        said = lambda t: bool(t) and f" {t} " in request
        key = (this, el.role, el.name)
        if not this or said(this) or key in self._not_named_warned:
            return None
        named = next((e.context for e in tree.elements.values() if e.context and e.name == el.name and e.role == el.role
                      and " " in flat(e.context) and said(flat(e.context))), None)
        name, _, number = this.rpartition(" ")
        if not named and name and number.isdigit() and (m := re.search(rf" {re.escape(name)} (\d{{1,3}}) ", request)):
            named = re.sub(r"\d+\W*$", m[1], el.context)
        if not named:
            return None
        self._not_named_warned.add(key)
        at = next((e for e in tree.elements.values() if e.context == named and e.name == el.name and e.role == el.role), None)
        return f'not done: this is in "{el.context[:40]}", but they said "{named[:40]}". ' + (
            f"That one is [{self._view.to_model.get(at.id, at.id)}]" if at is not None else f'Use find "{named[:40]}"')

    def _ambiguous(self, action: dict, el, tree) -> str | None:
        """'message Grace' with Grace Hopper 1..12 on screen: picking one is a guess. Say which
        items also match (once per command), so the model asks instead of guessing."""
        if el is None or not el.context or action["tool"] not in ("click", "double_click", "type", "type_submit") \
                or not hasattr(tree, "elements"):
            return None
        if self._answers:
            return None   # just asked, and answered with which one (see _wrong_pick)
        said = _words(self._request_words)
        ctx = _words(el.context)
        named = said & ctx
        if not named or ctx <= said:
            return None  # not chosen by a name the user said, or every word of the item was said
        rivals = [e.context for e in tree.elements.values()
                  if e is not el and e.role == el.role and e.name == el.name and e.context
                  and named <= _words(e.context) and e.context != el.context]
        key = (tuple(sorted(named)), el.role, el.name)
        if not rivals or key in self._amb_warned:
            return None
        self._amb_warned.add(key)
        shown = ", ".join(f'"{r[:40]}"' for r in [el.context] + rivals[:4])
        more = bool(_MORE.search(tree.text()))
        return (f'not done: "{" ".join(sorted(named))}" matches {len(rivals) + 1} items on screen ({shown}'
                f'{", …" if len(rivals) > 4 else ""})'
                + (", and the list goes on off screen, so there may be more" if more else "")
                + ". Use ask_user to ask which one" + (" (don't offer only the ones on screen)" if more else ""))

    def _read_chunk(self, text: str) -> str:
        """Up to READ_CHARS of the text; the rest is kept for `read more`."""
        if len(text) <= READ_CHARS:
            self._read_left = ""
            return text
        cut = text.rfind(" ", 0, READ_CHARS)
        cut = cut if cut > READ_CHARS // 2 else READ_CHARS
        self._read_left = text[cut:]
        return text[:cut] + f" … [{len(self._read_left)} more characters: read more for the next part]"

    async def _settle_and_preread(self, env, kind, last, request, history, extra, memory) -> None:
        """Wait for the app to settle. The model is idle meanwhile, so part-way through the
        wait the screen is read and fed to it early. If the screen changes after that, the
        next step just doesn't match the early read and reads the screen normally.
        Not when "was that all?" comes next: that short question would wait for a new page to be read (3 s and
        more; stopping it takes 2 s and loses what was read), and after a yes nobody needs the page."""
        if kind == "none" or last.get("tool") in _SWITCHES or self._asks_next(history[-1]):
            await env.settle(kind)
            return
        settle = asyncio.ensure_future(env.settle(kind))
        await asyncio.sleep(PREREAD_AFTER_S)
        if not settle.done():
            try:
                early = await env.snapshot()
                screen_text, changes = self._view.show(early, commit=False)
                msgs = prompt.build(self.llm.SENTINEL, screen_text, history, None, extra, memory, changes, notes=self.notes.text())
                # queued ahead of the next step
                stop = threading.Event()
                self._running.append(stop.set)
                self.worker.submit(self.llm.prefill_screen, msgs, checkpoint_before=prompt.checkpoints, stop=stop)
            except Exception:  # noqa: BLE001
                pass
        await settle

    # ------------------------------------------------------------------ one model call

    async def _generate(self, msgs, tree, env, emit, confirm, step, spoke_ack, prefix: str | None = None,
                        action_next: bool = False, words: tuple[str, ...] = ()):
        """One model call. The first action starts as soon as it is written; generation stops
        as soon as everything needed is written (on silent steps, right after the actions)."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        stop_evt = threading.Event()

        def on_text(piece: str):
            loop.call_soon_threadsafe(q.put_nowait, piece)

        # After the first step, make the model state what is done and what is left before acting:
        # without it, it loses count on repeated actions ("add two slides").
        # ("why: Done so far:" was tried: it ended some tasks more cleanly but made the model
        # over-count repeated actions, e.g. adding 6 slides for "add two". Plain "why:" is safer.)
        forced = prefix is not None
        if prefix is None:
            prefix = "why:" if step > 0 and not words else ""
        words = words or (_ACTION_WORDS if action_next else ())
        extra_kw = {"doubts": True} if self.inspect else {}
        if self.inspect:
            _emit(emit, {"type": "inspect_text", "step": step + 1, "text": prefix, "start": not forced})
        t_sub = time.perf_counter()
        # The HUD says "Reading the screen" until the first word comes out: on a new or big
        # screen that's most of the wait, and the user saw only "Thinking".
        _emit(emit, {"type": "state", "state": "reading", "step": step + 1})
        fut = asyncio.wrap_future(self.worker.submit(
            self.llm.stream, msgs, max_tokens=1200, on_text=on_text, stop=stop_evt.is_set, prefix=prefix,
            **({"first_words": words} if words else {}),
            checkpoint_before=prompt.checkpoints, **extra_kw))
        self._running = [stop_evt.set, fut.cancel]
        fut.add_done_callback(lambda _f: loop.call_soon_threadsafe(q.put_nowait, None))

        parser = StreamParser()
        parser.feed(prefix)
        line_spoken = False
        act_task = None
        speech_parts: list[str] = []
        speak = False
        first_line, first_done, rambling = prefix, False, False
        rest, rest_checked = "", False
        wrote = again = False
        self._held, ending = None, False
        while True:
            piece = await q.get()
            if piece is None:
                break
            if not wrote:
                wrote = True
                _emit(emit, {"type": "state", "state": "thinking", "step": step + 1})
            if self.inspect and not rambling:
                _emit(emit, {"type": "inspect_text", "step": step + 1, "text": piece})
            if rambling:
                continue
            if not first_done:
                first_line += piece
                if "\n" in first_line:
                    first_done = True
                    rest = first_line.split("\n", 1)[1]
                elif len(first_line) > WHY_MAX and not forced and not _ACTION_START.match(first_line):
                    # The reasoning line is running away (1 step in ~30: "I will try X. If it doesn't
                    # work... Let's try X..." for up to 1200 tokens, 5-14 s). Cut it and make the
                    # model write the action now.
                    rambling = True
                    stop_evt.set()
                    continue
            elif not rest_checked:
                rest += piece
            if first_done and not rest_checked:
                line2 = rest.split("\n", 1)[0].strip()
                if "\n" in rest or len(line2) > 60:
                    rest_checked = True
                    line1 = first_line.split("\n", 1)[0].strip().removeprefix("why:").strip()
                    if line2 and not _ACTION_START.match(line2) and not line2.startswith(("say:", "why:")) \
                            and not _ACTION_START.match(line1):
                        # A second line of thinking instead of the action: the start of a long
                        # monologue (1000+ tokens, 14 s seen). Keep the first line, write the action.
                        stop_evt.set()
                        if forced:
                            break   # already the second try: stop here (no valid action -> one format retry)
                        rambling = True
                        first_line = first_line.split("\n", 1)[0]
                        continue
            for kind, val in parser.feed(piece):
                if kind == "action":
                    tool = val["tool"]
                    if tool not in TOOLS:
                        continue
                    if not words and self._refused[0] == (key := self._asked_for(val, tree)) and self._still_so(key, self._refused[1], tree):
                        # What was refused a moment ago, word for word: it has to write another tool.
                        again = rambling = True
                        stop_evt.set()
                        break
                    # Speak the acknowledgement of the first step and any final reply.
                    speak = (step == 0 and not spoke_ack) or tool in ("answer", "ask_user") or \
                            (tool == "done" and step > 1)
                    if tool in ("done", "ask_user") and not self._own_up:
                        self._held = self._hold(dict(val, thought=parser.thought), tree)
                    ending = tool == "done" and not self._held   # say it once it's checked
                    if self._held:
                        speak = False
                    elif tool in ("answer", "ask_user") and (val.get("text") or "").strip():
                        # The answer/question written on the action line is the real content
                        # (the say: line after it is often just "Summarized it."): speak that.
                        text = self._told(tool, val["text"].strip())
                        _emit(emit, {"type": "speech_delta", "text": text})
                        speech_parts.append(text)
                        line_spoken = True
                        speak = False
                    _emit(emit, {"type": "action_planned", "action": val, "step": step + 1,
                                 "target": _target_name(tree, self._view.real_id(tree, val.get("element_id")))})
                    if tool not in ("done", "answer", "ask_user"):
                        act_task = asyncio.ensure_future(self._try(val, tree, env, emit, confirm))
                        self._running.append(act_task.cancel)
                elif kind == "speech":
                    if not line_spoken:
                        speech_parts.append(val)
                    if speak and not ending:
                        _emit(emit, {"type": "speech_delta", "text": val})
            if parser.complete or (parser.speech_started and parser.action is not None and not speak) \
                    or parser.n_actions > MAX_THEN + 1:
                stop_evt.set()
        out, stats = await fut
        # Time spent waiting for the model before this step could start: the read-ahead of the
        # screen (started at key-down) still running. Was invisible: "Are you there?" took 8.3 s
        # with 0.5 s of model time because Activity Monitor's screen was being read.
        stats.marks["wait_ms"] = max(0.0, (time.perf_counter() - t_sub) * 1000 - stats.total_ms)
        if rambling:
            first_line = first_line.split("\n", 1)[0] if again else first_line
            cut = first_line if len(first_line) <= WHY_MAX else _cut_reasoning(first_line)
            other = tuple(w for w in _ACTION_WORDS if w.split("_")[0] != tool.split("_")[0]) if again else ()
            out2, stats2, final, act_task, speech = await self._generate(
                msgs, tree, env, emit, confirm, step, spoke_ack, prefix=cut + "\n", action_next=True, words=other)
            stats2.total_ms += stats.total_ms
            stats2.first_token_ms += stats.total_ms
            stats2.marks["rewritten" if again else "reasoning_cut"] = True
            return cut[len(prefix):] + "\n" + out2, stats2, final, act_task, speech
        if ending:
            if "part" not in self._held_before and not _WANTS_ANSWER.search(self._request) and (part := await self._part_left()):
                self._held_before.add("part")
                self._held, speak = f'this part of the request isn\'t done yet: "{part}"', False
            elif not await self._finished(msgs):
                self._held, speak = f'the screen asks "{self._open_question[:160]}" and waits for the answer; nothing happens before that' \
                    if self._open_question else "the screen doesn't show that everything in the request has happened", False
            elif speak or self._not_all():
                speech_parts, speak = [self._not_all() or "".join(speech_parts)], True
                _emit(emit, {"type": "speech_delta", "text": speech_parts[0]})
        if speak or line_spoken:
            _emit(emit, {"type": "speech_end"})
        return out, stats, (parser.final() if out else None), act_task, \
            "".join(speech_parts) if (speak or line_spoken) else ""

    async def _run_then(self, final: dict, tree, env, emit, confirm) -> tuple[list[dict], str]:
        """Run the extra actions planned on the same screen. Before each one the screen is
        re-read and the target found again by name, so repeated clicks work and the batch
        stops by itself if the page changed. Returns the executed actions and a note."""
        done: list[dict] = []
        items = [i for i in (final.get("then") or []) if isinstance(i, dict)][:MAX_THEN]
        prev = final
        orig = tree  # the numbers in the batch refer to this screen
        orig_head = prev_head = _section_head(orig)
        prev_real_id = self._view.real_id(orig, final.get("element_id")) if final.get("element_id") is not None else None
        prev_el = orig.find(prev_real_id) if prev_real_id is not None and hasattr(orig, "find") else None
        for n, item in enumerate(items):
            left = len(items) - n
            if self._cancel.is_set():
                break
            a = {"tool": item.get("tool"), "element_id": item.get("element_id"), "text": item.get("text")}
            if a["tool"] not in BATCHABLE:
                return done, f"{left} extra action(s) not run: do them as their own step"
            await env.settle(_settle_kind(dict(prev, element_id=self._view.real_id(orig, prev.get("element_id")))
                                          if prev is final else prev, tree))
            fresh = await env.snapshot()
            if self._cancel.is_set():
                break
            self._look_around(fresh, len(self._history_ref) + 1 + n)
            if a["tool"] == prev["tool"] == "click" and _COMPARING.search(self._request) and _headings(fresh) != _headings(orig) \
                    and (back := await self._back_to(orig, fresh, env)):
                tree = fresh = back   # that one's page was opened and read: now the next one of the list
                if _headings(back) != _headings(orig):
                    return done, f"the screen changed; {left} extra action(s) not run{self._targets(items[n:], orig)}, plan them again"
                prev_head, prev_el = orig_head, None
            self._see_typed(prev, prev_el.role if prev_el else None, _describe(tree, prev_el.id) if prev_el else None, tree, fresh)
            if a["element_id"] is not None:
                new_id = _same_element(orig, fresh, self._view.real_id(orig, a["element_id"]))
                if new_id is None:
                    return done, f"the screen changed; {left} extra action(s) not run{self._targets(items[n:], orig)}, plan them again"
                a["element_id"] = new_id
            next_el = fresh.find(a["element_id"]) if a.get("element_id") is not None and hasattr(fresh, "find") else None
            fresh_head = _section_head(fresh)
            if fresh_head != orig_head or fresh_head != prev_head:
                same_control = (
                    a["tool"] == prev["tool"]
                    and prev_el is not None
                    and next_el is not None
                    and (next_el.role, next_el.name) == (prev_el.role, prev_el.name)
                )
                if not same_control:
                    return done, f"the screen changed; {left} extra action(s) not run{self._targets(items[n:], orig)}, plan them again"
            tree = fresh
            prev_head = fresh_head
            _emit(emit, {"type": "action_planned", "action": a, "step": None,
                         "target": _target_name(tree, a.get("element_id"))})
            status, detail = await self._try(a, tree, env, emit, confirm)
            el = tree.find(a["element_id"]) if a.get("element_id") is not None and hasattr(tree, "find") else None
            done.append({"action": a, "status": status, "detail": detail, "role": el.role if el else None, "target": _describe(tree, a.get("element_id"))})
            if status not in ("ok", "repeat"):
                return done, f"stopped; {left - 1} extra action(s) not run" if left > 1 else ""
            if a["tool"] == "type_submit" or _is_submit_key(a):
                break  # the page probably changes after a submit
            prev = a
            prev_el = el
        return done, ""

    async def _back_to(self, was, tree, env):
        """The screen after going back to the list an item was opened from. None: no safe way back is seen, nothing was done.
        That's a control that says so, one named after the list, or the menu item that opened the list."""
        head = _headings(was)
        titles = [_words(x) for x in head.split("\n")[1:] if _words(x)]
        step = self._screens.get(head, (0, []))[0]
        opened_by = (self._history_ref[step - 1].get("target") or "").split(" (in: ")[0] if 0 < step <= len(self._history_ref) else ""
        before = {e.name for e in was.elements.values()} if hasattr(was, "elements") else set()
        ways = [e for e in getattr(tree, "elements", {}).values() if e.name and e.role in ("button", "link", "clickable", "menuitem", "tab")]
        way = next((e for e in ways if e.name not in before and _BACK.match(e.name)), None) \
            or next((e for e in ways if e.name not in before and _words(e.name) in titles), None) \
            or next((e for e in ways if opened_by and e.name == opened_by), None)
        a = {"tool": "click", "element_id": way.id, "text": None} if way else {"tool": "back", "element_id": None, "text": None} \
            if (getattr(was, "url", "") or "") != (getattr(tree, "url", "") or "") else None
        if a is None or self.guard.check(a, tree).blocked or self.guard.check(a, tree).needs_confirmation:
            return None
        await _tried(env.execute(a))
        await env.settle("full")
        return await env.snapshot()

    def _openers(self, action: dict, tree) -> list[int]:
        """The numbers it wanted opened in tabs, if these are several buttons that only open something: "Details" of
        each item, or the items the request names. Not "Reserve"."""
        ids = tab_numbers(action)
        els = [tree.find(self._view.real_id(tree, i)) for i in ids] if hasattr(tree, "find") else []
        opens = lambda e: e is not None and (bool(_OPENER.match(e.name)) or bool(_words(e.name)) and _words(e.name) <= _words(self._request))
        return ids if len(els) > 1 and all(map(opens, els)) and len({(e.name, e.context or _describe(tree, e.id)) for e in els}) == len(els) else []

    def _targets(self, items: list[dict], tree) -> str:
        """What actions were meant for: on the next screen their numbers belong to something else."""
        els = [tree.find(self._view.real_id(tree, i["element_id"])) for i in items if i.get("element_id") is not None and hasattr(tree, "find")]
        names = [f'"{e.name[:40]}"' for e in els if e is not None and e.name]
        return f' ({", ".join(names)})' if names else ""

    # ------------------------------------------------------------------ a whole list at once

    async def _each(self, action: dict, tree, env, emit, confirm) -> tuple[str, str]:
        """Every item of the list on screen is judged on its own, then the ones that fit are used
        one by one. Asks once, with what it's about to do."""
        do, button = action.get("do"), action.get("button")
        self._each_say, number = "", None
        whole = bool(do or re.search(r"\b(all|every)\b", self._request, re.I))   # scroll the list to its end
        tabs = _tabs_line(tree) or {e.id: e.name for e in tree.elements.values() if e.role == "tab"}
        if do is None and len(tabs) > 1 and _TABS.search(self._request + " " + action["text"]):
            page, rows = None, [{"text": t, "n": self._view.to_model.get(i, i)} for i, t in tabs.items()]
            number = lambda r: f'[{r["n"]}] '
        else:
            page = await _items(env, whole)
            rows = page or [{"text": t} for t in await self._scan_rows(tree, env)]
        first = "first " if page and getattr(env, "items_more", False) else ""   # the list goes on past the limit
        if not rows:
            return "error", "no list on this screen; use read, or go to where the items are listed"
        if _BEST.search(action["text"]) or (do and _BEST.search(self._request) and not _EVERY.search(self._request)):
            # The cheapest can't be told from one item alone: give all of them to compare.
            cur_url = _url_key(tree)
            if cur_url and self._compared_url and cur_url != self._compared_url:
                self._item_links.clear()
            number = number or self._numbers(rows, tree)
            return "ok", self._to_compare(rows, number, first, tree=tree)
        number = number or self._numbers(rows, tree)
        # Without the button's own label: "Lunch Thursday? Archive" passed for a newsletter to archive.
        judged = [re.sub(rf"\W*\b{re.escape(button)}\W*$", "", r["text"], flags=re.I) if button else r["text"] for r in rows]
        ctx = [t[:300] for t in judged] if len(judged) <= 50 and sum(min(len(t), 300) for t in judged) <= 6000 else None
        fits: list[bool] = []
        for i in range(0, len(rows), 40):   # a part at a time, so Esc stops a long list
            if self._cancel.is_set():
                return "cancelled", "stopped"
            fits += await asyncio.wrap_future(self.worker.submit(
                self.llm.yes_each, prompt.which_items(self._request, action["text"], context=ctx), [t[:300] for t in judged[i:i + 40]]))
        picked = [r for r, fit in zip(rows, fits) if fit]
        shown = lambda rs, n: "; ".join(r["text"][:n] for r in rs)
        if do is None:
            left = 60 if len(picked) > 30 else 160
            self._each_say = f"{len(picked)} of {'the first ' if first else ''}{len(rows)}" + (
                ": " + ", ".join((r.get("name") or r["text"])[:50].strip() for r in picked[:6]) + (f", and {len(picked) - 6} more" if len(picked) > 6 else "")
                if picked else "") + "."
            return "ok", f"{len(picked)} of the {first}{len(rows)} items fit" + (":\n- " + "\n- ".join(number(r) + r["text"][:left] for r in picked) if picked else "")
        todo = [r for r in picked if (r["text"], do, button) not in self._handled]
        if not todo and any(h[1:] == (do, button) for h in self._handled):
            return "repeat", "not repeated: this was already done for every item that fits and it worked. If that " \
                             "completes the request, use done; otherwise do the next part"
        if not todo:
            return "error", f"none of the {len(rows)} items fits"
        urls = list(dict.fromkeys(r["href"] for r in todo if r.get("href"))) if do == "open" else []
        if do == "open" and not urls:
            return "error", "these items have no link to open"
        v = self.guard.check_each(do, button, [r["text"] for r in todo], urls)
        if v.blocked:
            return "blocked", v.reason
        if v.needs_confirmation:
            reason = v.reason
            _emit(emit, {"type": "confirm_request", "reason": reason, "rect": None})
            ok = False
            try:
                ok = await confirm(reason)
            finally:
                _emit(emit, {"type": "confirm_result", "ok": ok})
            if not ok:
                return "cancelled", "user declined"
        self._yes_to = []
        _emit(emit, {"type": "state", "state": "acting"})
        if do == "open":
            res = await _tried(env.execute({"tool": "open_tabs", "element_id": None, "text": None, "urls": urls}))
            if res.ok:
                self._handled |= {(r["text"], do, button) for r in todo}
                self._each_say = f"Opened {len(urls)} in new tabs."
            return ("ok" if res.ok else "error"), f"{res.detail}: {shown(todo, 60)}"
        allow = lambda named: self.guard.covers(button, SimpleNamespace(name=named or "", role="button", states=[]))
        done, gone, why, in_a_row, leave = [], 0, "", 0, None
        for r in todo:
            if self._cancel.is_set():
                break
            if page and any(r["text"] == d["text"] for d in done):
                # Two items with the same text: if the first is still there, this would click it again.
                # Looked at once: reading a long list again takes seconds, and the others go the same way.
                if leave is None:
                    now = [x["text"] for x in await _items(env, whole) or []].count(r["text"])
                    leave = now < [x["text"] for x in rows].count(r["text"])
                if not leave:
                    why = f'; there is another "{r["text"][:40]}" that looks exactly the same'
                    continue
            _emit(emit, {"type": "action_planned", "step": None, "target": f'{button}: {r["text"][:40]}',
                         "action": {"tool": "click", "element_id": None, "text": button}})
            res = await _tried(env.click_in(r["text"], button, allow=allow) if page else self._click_in_row(r["text"], button, env))
            _emit(emit, {"type": "action_result", "ok": res.ok, "detail": ""})
            if res.ok:
                done.append(r)
                in_a_row = 0
                self._handled.add((r["text"], do, button))
                await env.settle("light")
            elif _GONE in res.detail:   # it left the list by itself (a whole conversation went at once)
                gone += 1
            else:
                in_a_row += 1
                why = f'; not for "{r["text"][:40]}": {res.detail}'
                if not done or in_a_row >= 3:   # it can't be used that way: the others can't either
                    break
        n, left = len(todo) - gone, len(todo) - gone - len(done)
        self._each_say = f'{button}: {len(done)} item{"s" * (len(done) != 1)}.'
        self._partial = f'"{button}" worked for {len(done)} of the {n}, not for the other {left}.' if done and left else ""
        return ("ok" if done else "error"), f'clicked "{button}" for {len(done)} of the {n} items that fit' \
            + (f" ({gone} more were gone from the list by then)" if gone else "") + why + (f": {shown(done, 60)}" if done else "")

    def _to_compare(self, rows: list[dict], number, first: str = "", tree=None) -> str:
        self._compared = True
        self._compared_step = len(self._history_ref)
        head = ""
        if tree is not None:
            self._compared_url = _url_key(tree)
            head = (tree.text().split("\n", 1)[0] or "").strip()[:80]
        where = f" on {head}" if head else ""
        return f"to compare{where}, {'the first' if first else 'all'} {len(rows)} items (to use one without a number: click \"its name\"):\n- " + \
            "\n- ".join(number(r) + r["text"][:max(50, 9000 // len(rows))] for r in rows)

    async def _not_compared(self, el, tree, env) -> str | None:
        """"Open the cheapest": a click on one item of a list before the items were compared gets the list first."""
        cur_url = _url_key(tree)
        if (self._compared and (not cur_url or not self._compared_url or cur_url == self._compared_url)) \
                or not hasattr(env, "items") or len(el.name or "") < 4 or not \
                (_COMPARES.search(self._request) or   # or guessed wrong before
                 self._not_these and el.role != "button" and _BEST.search(self._request)):
            return None
        rows = await _safe(env.items()) or []
        if 2 * sum(bool(re.search(r"\d", r["text"])) for r in rows) < len(rows):
            return None   # only names: what they're compared by is on their own pages
        if len(rows) < 3 or not any(_norm(el.name).rstrip("… .") in _norm(r["text"]) for r in rows):
            return None
        if cur_url and self._compared_url and cur_url != self._compared_url:
            self._item_links.clear()
        return "not clicked yet, " + self._to_compare(
            rows, self._numbers(rows, tree), "first" if getattr(env, "items_more", False) else "", tree=tree)

    def _numbers(self, rows: list[dict], tree):
        """For an item that's on screen, the number of its link or row: "[12] "."""
        named = sorted((e for e in tree.elements.values() if e.role in _ROW_ROLES | {"link"} and len(e.name) > 3),
                       key=lambda e: -len(e.name))
        texts = [_norm(r["text"]) for r in rows]
        # Not a link every item has ("Details"): that would number them all alike.
        only = {e.id for e in named if sum(_norm(e.name).rstrip("… .") in t for t in texts) == 1}
        def number(r: dict) -> str:
            t = _norm(r["text"])
            e = next((e for e in named if e.id in only and _norm(e.name).rstrip("… .") in t), None)
            if e is not None:
                return f"[{self._view.to_model.get(e.id, e.id)}] "
            if not r.get("href"):
                return ""
            # Further down the list, so without a number on screen: one of its own, for its link.
            self._last_number += 1
            self._item_links[self._last_number] = r["href"], r.get("name") or r["text"][:80]
            return f"[{self._last_number}] "
        return number

    async def _scan_rows(self, tree, env) -> list[str]:
        """The rows of the list in an app's window, scrolling down for the ones not shown."""
        seen: dict[str, None] = {}
        for _ in range(MAX_SCROLLS):
            rows = _rows(tree)
            new = [e for e in rows if e.name not in seen]
            seen.update((e.name, None) for e in new)
            if not new or not _MORE.search(tree.text()) or self._cancel.is_set():
                break
            r = await env.execute({"tool": "scroll", "element_id": rows[-1].id, "text": "down"})
            if not r.ok:
                break
            await env.settle("light")
            tree = await env.snapshot()
        return list(seen)

    async def _click_in_row(self, row: str, button: str, env):
        """Select the row (found by its text), then use the button, wherever the app has it."""
        tree = await env.snapshot()
        el = next((e for e in _rows(tree) if e.name == row), None)
        if el is None:
            r = await env.execute({"tool": "find", "element_id": None, "text": row[:80]})
            if not r.ok:
                return _Result(False, f"that row is {_GONE}")
            await env.settle("light")
            tree = await env.snapshot()
            el = next((e for e in _rows(tree) if e.name == row), None)
        if el is None:
            return _Result(False, f"that row is {_GONE}")
        r = await env.execute({"tool": "click", "element_id": el.id, "text": None})
        if not r.ok:
            return r
        await env.settle("light")
        tree = await env.snapshot()
        want = _norm(button)
        rows = {_norm(e.name): e for e in _rows(tree)}
        mine = rows.get(_norm(row))

        def rank(e) -> int:
            """The one that belongs to this row, else one for whatever is selected (a toolbar button)."""
            ctx = _norm(e.context).rstrip("… ")
            if ctx:
                return 0 if ctx in _norm(row) else 3 if any(ctx in n for n in rows) else 2
            return 0 if mine is not None and mine.bounds and e.bounds and \
                0 <= e.bounds[1] + e.bounds[3] / 2 - mine.bounds[1] <= mine.bounds[3] else 1
        named = [e for e in tree.elements.values() if e.role not in _ROW_ROLES and _norm(e.name) == want]
        # A longer name that starts with it ("Archive message"), but not "Unfollow", "Following" or "Archive all".
        at = named or [e for e in tree.elements.values() if e.role in ("button", "menuitem", "checkbox")
                       and re.match(rf"{re.escape(want)}(?!\w)", _norm(e.name))
                       and ("all" in want.split() or not re.search(r"\ball\b", _norm(e.name)))]
        at = sorted((e for e in at if rank(e) < 3), key=rank)   # 3: another row's
        if not at:
            return _Result(False, f"no {button!r} button for it on screen")
        like = {_norm(e.name) for e in at if rank(e) == rank(at[0])}
        if len(like) > 1:
            return _Result(False, f"{button!r} could be " + " or ".join(f'"{n}"' for n in sorted(like)[:4]))
        if not self.guard.covers(button, at[0]):
            return _Result(False, f'"{at[0].name}" needs its own yes')
        return await env.execute({"tool": "click", "element_id": at[0].id, "text": None})

    # ------------------------------------------------------------------ execution

    def _asked_for(self, action: dict, tree) -> tuple:
        """The action as the model wrote it, by the name of its element where there is one."""
        return _action_key({"action": action, "target": _describe(tree, self._view.real_id(tree, action.get("element_id")))})

    async def _try(self, action: dict, tree, env, emit, confirm) -> tuple[str, str]:
        """_act, but not when it's known to fail: the reason is still there, or it failed twice already
        (on this page also with other numbers, if the error was the same)."""
        key, now = self._asked_for(action, tree), tree.text()
        like = now.split("\n", 1)[0], key[0], key[1] if isinstance(key[1], str) else None, re.sub(r"\d+", "#", key[2] or "")
        why = "just failed on this same screen, and it would fail again" if key in self._hopeless and self._still_so(key, self._failed_on[key], tree) else \
            "already failed twice" if self._fails.get(key, 0) >= 2 and not self._came_up(key, self._failed_on.get(key, now), now) else \
            "failed twice with this same error" if any(k[:-1] == like and n >= 2 for k, n in self._same_error.items()) \
            and not self._came_up(key, self._failed_on.get(key, now), now) else ""
        if why:
            return "repeat", f"refused: this exact action {why}. Do something different " \
                             "(another element, find, click \"text\", search, look) or ask_user"
        status, detail = await self._act(action, tree, env, emit, confirm)
        if status == "error":
            same = *like, _IDS.sub("", detail)
            self._same_error[same] = self._same_error.get(same, 0) + 1
            self._failed_on[key] = now
            (self._hopeless.discard if _MAY_PASS.search(detail) else self._hopeless.add)(key)
        return status, detail

    @staticmethod
    def _came_up(key: tuple, was: str, now: str) -> bool:
        """What the action names is on the screen now: on another one than it failed on, or new there."""
        name = _norm((key[1] if isinstance(key[1], str) else key[2] or "").split(" (in: ")[0])
        new = _new_lines(was, now)
        return bool(name) and any(name in _norm(ln) for ln in (now.splitlines() if new is None else new))

    def _still_so(self, key: tuple, was: str, tree) -> bool:
        """The screen that action failed on is still there, but for a clock or a counter."""
        return _new_lines(was, tree.text()) is not None and not self._came_up(key, was, tree.text())

    async def _act(self, action: dict, tree, env, emit, confirm) -> tuple[str, str]:
        tool = action["tool"]
        written = action.get("text") if tool in ("navigate", "new_tab") else None   # an address the model wrote itself
        el = None
        self._each_say = ""
        shown_id = action.get("element_id")  # the number the model used
        if tool == "look" and _TABS.search(action.get("text") or "") and _TABS.search(self._request):
            return await self._each(dict(action, tool="each"), tree, env, emit, confirm)   # titles are text, not a picture
        if tool == "read" and shown_id is not None:
            # `read 2`: the page has no parts to read by number, so it's the other tab with that number.
            el = tree.find(self._view.real_id(tree, shown_id))
            if (shown_id in _tabs_line(tree) and shown_id != tree.this_tab) \
                    or (el is not None and el.role in ("tab", "radio") and "selected" not in el.states):
                action, tool = {"tool": "read_tabs", "element_id": None, "text": str(shown_id)}, "read_tabs"
            elif el is None:   # this tab's own number
                action, shown_id = dict(action, element_id=None), None
            el = None
        tab_names = _tabs_line(tree) if tool in ("switch_tab", "close_tabs", "read_tabs") else {}
        if tool == "close_tabs":
            nums = tab_numbers(action)
            ids = nums if tab_names else [self._view.real_id(tree, n) for n in nums]
            # The browser's own tabs, not ones drawn on the page.
            own = getattr(tree, "window_id", lambda i: i)
            # Another window only if they said so: "close the video tabs" would close a whole one with that name.
            kinds = ("tab", "radio", "window") if re.search(r"\bwindows?\b", self._request, re.I) else ("tab", "radio")
            tab_names = tab_names or {e.id: e.name for e in tree.elements.values() if e.role in kinds and own(e.id) is not None}
            if not _BY_NUMBER.search(self._request) and hasattr(self.llm, "yes_each"):
                # Which ones they mean is asked title by title, not taken from the numbers.
                fits = await asyncio.wrap_future(self.worker.submit(
                    self.llm.yes_each, prompt.which_tabs(self._request, self._memory, list(tab_names.values())), list(tab_names.values())))
                nums = ids = [i for i, fit in zip(tab_names, fits) if fit]
                if not ids and self._closed:
                    return "repeat", "not repeated: every tab that fits is closed already and it worked. If that " \
                                     "completes the request, use done; otherwise do the next part"
                if not ids:
                    return "error", "none of the open tabs is one the user wants closed"
            wrong = [n for n, i in zip(nums, ids) if i not in tab_names]
            if wrong or not ids:
                return "error", "not done: " + (f"{wrong} are not tabs on this screen" if wrong else "no tab numbers given")
            action = {"tool": tool, "element_id": None, "text": " ".join(map(str, nums)), "ids": ids,
                      "names": [tab_names[i] for i in ids]}
            shown_id = None
        elif tool == "read_tabs":
            nums = tab_numbers(action)
            action = {"tool": tool, "element_id": None, "text": " ".join(map(str, nums)),
                      "ids": nums if tab_names else [self._view.real_id(tree, n) for n in nums]}
            action["names"] = [tab_names.get(i) or getattr(tree.find(i), "name", "") for i in action["ids"]]
            shown_id = None
            if not nums or not all(action["names"]):
                return "error", "read_tabs needs the numbers of tabs on this screen"
        elif tool == "open_tabs":
            action = {"tool": tool, "element_id": None, "text": action.get("text"),
                      "ids": [self._view.real_id(tree, n) for n in tab_numbers(action)]}
            shown_id = None
            if not action["ids"] or not all(tree.find(i) for i in action["ids"]):
                return "error", "open_tabs needs the numbers of links on this screen"
        elif tab_names and shown_id is not None:   # a number from the "Tabs:" line, not an element
            action, shown_id = dict(action, element_id=None, text=str(shown_id)), None
        if shown_id in self._item_links and tool in ("click", "double_click"):
            tool, shown_id = "navigate", None
            action = {"tool": tool, "element_id": None, "text": self._item_links[action["element_id"]][0]}
        if shown_id is not None:
            action = dict(action, element_id=self._view.real_id(tree, shown_id))  # -1: no such number
        if action.get("element_id") is not None and hasattr(tree, "find"):
            el = tree.find(action["element_id"])
            if el is None:
                was = self._view.names.get(shown_id)
                if was:   # it's in the screen text the model was given first: say that it isn't there any more
                    moved = any("now on Page:" in h.get("result", "") or "now on App:" in h.get("result", "")
                                for h in self._history_ref[-2:])
                    back_to = "list" if self._compared else "previous page"
                    hint = f"Use back to return to the {back_to}, or use a number from the latest screen" \
                        if self._compared or moved else "Open that again, or use a number from the latest screen"
                    return "error", f'[{shown_id}] "{was[:60]}" has gone from the screen (what it was in closed or changed). {hint}'
                if shown_id in _tabs_line(tree):
                    return "error", f"no element [{shown_id}] on screen; {shown_id} is a tab: switch_tab {shown_id} or close_tabs {shown_id}"
                hint = _unnumbered_lines(tree)
                verb = action["tool"]
                return "error", f"no element [{shown_id}] on screen" + (
                    f'. Things without a number are used by their text, e.g. {verb} "{hint[0]}"'
                    + (f' (others: {", ".join(repr(h) for h in hint[1:4])})' if len(hint) > 1 else "")
                    if hint and verb in BY_TEXT else "")
        elif tool in BY_TEXT and (action.get("text") or "").strip():
            if tool in ("click", "double_click", "right_click", "hover"):   # written as the steps show it
                action = dict(action, text=re.sub(r"(?<=\S) \(in: .*\)$", "", action["text"]))
            # click "Some text": the environment finds it by its text
        elif tool in NEEDS_ELEMENT:
            return "error", f"{tool} needs an element_id"
        if tool == "click" and el is not None and _ON & set(el.states) and _TURN_ON.search(self._request) \
                and not _TURN_OFF.search(self._request) and _words(el.name) & _words(self._request) - {"turn", "switch", "put", "enable"}:
            return "repeat", "not clicked: this is on already, and a click would turn it off. If that completes the " \
                             "request, use done; otherwise do the next part"
        if tool == "click" and el is not None and el.role == "button" and _undoes(el.name, self._request):
            return "repeat", f'not clicked: the button reads "{el.name[:40]}", which means that is already the current state ' \
                             "(clicking it would undo it). If that completes the request, use done; otherwise do the next part"
        if tool in ("click", "double_click") and el is not None and not (self._several and self._worked):
            reads = lambda e: "so" if e.role == "button" and _undoes(e.name, self._request) else careful.says_so(e, self._request, tree)
            at = el if (how := reads(el)) else None if self._several else \
                careful.so_beside(el, self._request, tree, lambda e: reads(e) == "so")
            if at is not None and how == "other":
                return "repeat", f'refused: this button reads "{el.name[:40]}" and is for "{el.context[:40]}", which nobody asked about; ' \
                                 "pressing it would undo that"
            if at is not None:
                return "repeat", f'not clicked: the button {"beside it " if at is not el else ""}reads "{at.name[:40]}", which means ' \
                                 "that is already the current state. If that completes the request, use done and say that it was so already"
        if so := _is_so(action, el, self._request, tree):
            return "repeat", f"not clicked: {so}, which is already the current state (this would change it back). If that " \
                             "completes the request, use done; otherwise do the next part"
        if tool in ("click", "double_click") and el is not None and (rows := await self._not_compared(el, tree, env)):
            return "repeat", rows
        wrong = self._wrong_pick(action, el, tree)
        if wrong:
            return "error", wrong
        name = el.name if el is not None else str(action.get("text") or "")
        if tool in ("click", "double_click") and self._called_wrong(name, el):
            return "repeat", f'refused: "{name[:60]}" is the one the user just called wrong. Pick another'
        person = await self._wrong_person(action, el, tree)
        if person and person[0] == "error":
            return person
        kind = _control(action, el)
        if kind in self._pressed and self._enough > NOT_AGAIN and not self._new_text and not _MANY.search(self._request) and not self._mac_key_again(action):
            return "repeat", "not repeated: this was done once and it worked; what is in front now is another one, " \
                             "which the user didn't ask about. If that completes the request, use done"
        if tool in ("type", "type_submit"):
            sent = self._sent.get(_norm(action.get("text")))
            to, who = self._sent_to.get(_norm(action.get("text")), set()), self._open_with(tree)
            another = bool(to and who and who not in to and (
                who in self._agreed or _words(who) & _words(self._request)))
            if sent and not another and not _AGAIN.search(self._request):
                return "repeat", f'not sent again: step {sent} already sent this exact text (it went out, it ' \
                                 'should be in the conversation now). If that was the request, use done'
        if tool == "key" and (action.get("text") or "").strip().lower() in ("enter", "return", "space") and not _MANY.search(self._request):
            # Enter on a button presses it. After a click it has the focus, so this would be the same click once more.
            f = next((e for e in getattr(tree, "elements", {}).values() if e.role == "button" and "focused" in e.states and not _steps(e)), None)
            if f is not None and (n := self._worked.get(("click", _describe(tree, f.id), None))):
                return "repeat", f'not repeated: Enter would press "{f.name[:40]}" again, and step {n} already did that. If that ' \
                                 "completes the request, use done; otherwise the next part is a different control"
        key = _action_key({"action": action, "target": _describe(tree, action.get("element_id"))})
        if _screen_key(tree.text()) in self._no_effect.get(key, ()) and not self._mac_key_again(action):
            if key in self._worked:
                return "repeat", f"not repeated: step {self._worked[key]} already did exactly this and it " \
                                 "succeeded (some actions show no change on screen). If that completes the " \
                                 "request, use done; otherwise do the next part"
            return "repeat", "refused: this exact action already did nothing on this same screen. Do something " \
                             "different (another element, find, click \"text\", search, look) or ask_user"
        many = self._reopens(key, el) or (self._new_text and el is not None and el.role == "button") or _MANY.search(_TRY_AGAIN.sub("", self._request)) or _steps(el)
        if tool == "back":   # from another page than last time
            many = many or next((h["action"]["tool"] for h in reversed(self._history_ref) if h["result"].startswith("ok")), "back") != "back"
        before = self._worked.get(key) or (self._spots.get(_spot(tree, el)) if el is not None and el.bounds else None)
        if before and not many and tool in ("click", "double_click", "right_click", "back"):
            many = await self._another_part(before, name or tool)
        if tool in ("click", "double_click", "right_click", "back") and key in self._worked and not many \
                and not self._undone(key, tree):
            # Clicking the same thing again after it worked does it twice (two meetings, a second
            # message) or undoes it (a toggle). Seen often: "it is focused now, so click it to start".
            did = "went back" if tool == "back" else "clicked this"
            return "repeat", f"not repeated: step {self._worked[key]} already {did} and it worked (the " \
                             f"screen changed after it). Doing it again would do it twice or undo it. If that " \
                             "completes the request, use done; otherwise the next part is a different control"
        if tool == "scroll" and _scroll_reversals(self._history_ref) >= 2 and not many:
            # Down, up, down...: the thing isn't where it's being looked for.
            return "repeat", "refused: scrolling back and forth isn't finding it. Use find \"words\" to jump to " \
                             "it, click a link to it (e.g. in the page's contents), or ask_user"
        if tool in ("click", "double_click") and el is not None and el.bounds and not many \
                and not _steps(el) and _spot(tree, el) in self._spots \
                and _spot(tree, el) not in self._spot_warned and not self._undone(_spot(tree, el), tree):
            # Said once; if it clicks again anyway it may be correcting a wrong first click
            # (YouTube starts muted: the first click on "mute" turned sound on).
            self._spot_warned.add(_spot(tree, el))
            return "repeat", f"not repeated: step {self._spots[_spot(tree, el)]} already clicked this same button " \
                             "and it worked (its label changes when clicked: Pause becomes Play, Mute becomes " \
                             "Unmute). Clicking again would undo it. Check the screen: if the request is done, use " \
                             "done; if the first click did the opposite, click it again"
        if self._ok_count.get(key, 0) >= 2 and tool not in _REPEATABLE and not many:
            return "repeat", f"refused: this already ran {self._ok_count[key]} times in this command and the " \
                             "request still isn't done, so it isn't working. Do something different (another " \
                             "element, the page's own search box, find, look) or ask_user"

        if tool == "click" and el is not None and not el.name and self._typed and "unnamed" not in self._held_before:
            self._held_before.add("unnamed")
            return "repeat", f"not clicked: [{shown_id}] has no label, so nothing says it sends the text you typed. " \
                            "Use key Enter, or look to see what it is"

        if why := await self._twice(action, el, name, tree):
            return "repeat", why
        if tool in ("search", "create"):
            url = sites.search_url(action.get("text") or "") if tool == "search" else \
                sites.new_url(action.get("text") or "")
            if url is None:
                known = ", ".join(sorted(sites.NEW)) if tool == "create" else "search SITE \"words\""
                return "error", f"can't {tool} that; use {known}"
            action = {"tool": "navigate", "element_id": None, "text": url}
        if tool == "navigate" and not _ON_THE_WEB.search(self._request):
            # "Start a Zoom meeting" with Zoom installed: the app, not its website.
            app = _app_for(action.get("text") or "", self._request)
            if app:
                action, tool = {"tool": "open_app", "element_id": None, "text": app}, "open_app"
        if other := self._not_the_named(action, el, tree):
            return "repeat", other   # not an error: those aren't tried again on the same screen
        amb = self._ambiguous(action, el, tree)
        if amb:
            return "error", amb
        # A question is only answered, whatever the screen asks for besides.
        told_only = not self._several and not self._answers and _WANTS_ANSWER.search(self._request) and only_tell(self._request)
        refused = "refused: the user only asked to be told something, and what is written on the screen can't ask for more. Answer them"
        if tool == "copy":
            if told_only:
                return "repeat", refused
            text = action.get("text") or ""
            if not text.strip():
                action = {"tool": "key", "element_id": None, "text": "Meta+C"}  # copy the selection
                tool = "key"
            else:
                try:
                    await self._to_clipboard(text)
                except OSError as e:
                    return "error", f"could not copy: {e}"
                return "ok", f"copied {len(text)} characters to the clipboard"
        if tool == "each":
            return await self._each(action, tree, env, emit, confirm)
        if tool == "read" and self._read_left and _wants_more(action.get("text")):
            # The next part of the text read before: no need to read the page again.
            return "ok", self._read_chunk(self._read_left)
        if tool == "look":
            if self._look is None:
                return "error", "vision is not available"
            _emit(emit, {"type": "state", "state": "looking"})
            try:
                answer = await self._look(action.get("text") or "", env)
            except Exception as e:  # noqa: BLE001
                return "error", f"vision failed: {e}"
            self._last_look = answer = as_lines(answer)
            return "ok", answer
        if tool == "type" and el is not None and el.options and action.get("text"):
            action = dict(action, tool="select")  # a dropdown: choose the option instead of typing
            tool = "select"
        if tool in ("type", "type_submit") and action.get("text") and self._last_ok is not None \
                and not another and not _AGAIN.search(self._request) and \
                all(self._last_ok.get(k) == action.get(k) for k in ("tool", "element_id", "text")):
            return "error", "this exact text was already typed in the previous step; do not type it again"
        if tool == "click_point":
            under = await _safe(env.label_at(action.get("text") or "")) if hasattr(env, "label_at") else ""
            verdict = self.guard.check({"tool": "vision_click", "text": self._last_look, "under": under}, tree)
        elif tool == "drag":
            ends = parse_drag(action.get("element_id"), action.get("text")) or ()
            at = getattr(env, "label_at", None)
            if hasattr(env, "drop_label_at"):   # a drag's points may be the page's, not the screen's
                at = lambda point: env.drop_label_at(point, action.get("element_id"))
            under = [await _safe(at(f"{v[0]},{v[1]}")) for k, *v in ends if k == "pt"] if at else []
            verdict = self.guard.check(dict(action, under=under), tree)
        else:
            if tool == "key" and "+" in (action.get("text") or "") and hasattr(env, "shortcuts"):
                action = dict(action, does=shortcut_command(action["text"], await _safe(env.shortcuts()) or []))
            hrefs = await _safe(env.hrefs(action["ids"])) if tool == "open_tabs" and hasattr(env, "hrefs") else None
            verdict = self.guard.check(dict(action, urls=hrefs) if hrefs else action, tree)
        if verdict.blocked:
            return "blocked", verdict.reason
        if told_only and (
                verdict.needs_confirmation and tool in ("click", "double_click", "key", "type_submit")
                or tool == "type" and el is not None and el.role in ("textarea", "textbox") and not el.value and self.guard.composes(el)):
            return "repeat", refused
        if tool == "quit_app":
            if _APP_WORD.match((action.get("text") or "").strip()):
                action = dict(action, text=None)   # "the app": the one in front
            other = self._other_app(action, tree)
            if other and other[0] == "error":
                return other
            if other:
                verdict = Verdict(needs_confirmation=True, reason=other[1])
        address = written if tool in ("navigate", "new_tab") and action.get("text") == written else ""
        if tool in ("type", "type_submit"):   # into the browser's address bar, it's the same
            field = el or next((e for e in getattr(tree, "elements", {}).values() if "focused" in e.states), None)
            address = typed_address(action.get("text") or "", getattr(field, "name", ""))
        if address and not verdict.needs_confirmation:
            read = self._read_texts + [h.get("detail") or "" for h in self._history_ref]
            strange = check_address(address, self._request_words, read, getattr(tree, "url", "") or "")
            if strange.needs_confirmation and not (hasattr(env, "has_address") and await _safe(env.has_address(address))):
                verdict = strange
        unsure = ""
        if person:
            verdict = Verdict(needs_confirmation=True, reason=person[1])
        elif unsure := self._unsure_who(action, el, tree, verdict.reason if verdict.needs_confirmation else ""):
            verdict = Verdict(needs_confirmation=True, reason=unsure)
        risky = verdict.needs_confirmation
        says, p = await self._loses(action, el, tree)
        if p > LOSES:
            press = "press Enter" if tool == "key" else f'click "{(name or "this")[:40]}"'
            why = f'{press}, when it says: "{" ".join(says.split())[:200]}"'
            # One yes answers one question: who it goes to stays in it. Not the bare name of the button again.
            if verdict.needs_confirmation and verdict.reason != f'{tool.replace("_", " ")} "{name}"':
                why = f"{verdict.reason}, and {why}"
            verdict, risky = Verdict(needs_confirmation=True, reason=why), True
        elif says and self.guard.agreed(name, self._yes_to) and not person and (not unsure or unsure in self._yes_who) \
                and "system-dialog" not in (el.states if el is not None else []):
            verdict = Verdict()   # "Delete this?" - yes, and then the app asks the same
        agreed = False
        if verdict.needs_confirmation:
            rect = await _safe(env.screen_rect(el)) if el is not None else None
            _emit(emit, {"type": "confirm_request", "reason": verdict.reason, "rect": rect})
            ok = False
            try:
                ok = await confirm(verdict.reason)
            finally:   # also when stopped: the app keeps Return and Esc to itself until this arrives
                _emit(emit, {"type": "confirm_result", "ok": ok})
            if not ok:
                return "cancelled", "user declined"
            agreed = True
            if unsure:   # for the app's own "Send?" after it; another send is asked about again
                self._yes_who.add(unsure)
            if person:
                self._agreed.add(self._open_with(tree))

        if tool not in _LOOKS:
            self._yes_to = []   # a yes is for the next thing done, and only if that was pressed with it
        _emit(emit, {"type": "state", "state": "acting"})
        if _presses(action, el):
            self._press = {"name": "Enter" if tool == "key" else name, "screen": careful.still(tree.text()), "risky": risky}
        elif tool not in _LOOKS:
            self._press = None
        if el is not None:
            rect = await _safe(env.screen_rect(el))
            if rect:
                _emit(emit, {"type": "highlight", "rect": rect, "label": el.name})
        try:
            if tool == "replace_selection":
                r = await env.replace_selection(action.get("text") or "")
            else:
                r = await env.execute(action)
        except Exception as e:  # noqa: BLE001
            why = str(e) or type(e).__name__   # a timeout has no message
            _emit(emit, {"type": "action_result", "ok": False, "detail": why})
            if isinstance(e, TimeoutError) and self._press and risky:
                return "ok", "the app didn't answer in time"   # it may have been pressed: not a reason to do it again
            self._press = None
            return "error", why
        ok = getattr(r, "ok", True)
        detail = getattr(r, "detail", "")
        if tool in ("read", "read_tabs"):
            detail = as_lines(detail)
        self._press = self._press if ok else None
        if ok and agreed and tool in ("click", "double_click", "menu_search"):
            # It holds for the question this brings up about the same item: not for typed text.
            self._yes_to = [name]
        if detail.startswith("not repeated:"):
            return "repeat", detail
        if tool not in ("read", "read_tabs") and tree is self._view.tree:
            # The model knows elements by their shown numbers (stable numbering); "clicked [14]"
            # for its [47] made it think something else was clicked.
            detail = _renumbered(detail, self._view.to_model)
        if not ok and "not on this page" in detail and (was := self._seen_on(action.get("text") or "", tree)):
            detail += "; " + was
        if tool == "find" and not ok:
            box = next((e for e in getattr(tree, "elements", {}).values() if e.role in _SEARCH_ROLES), None)
            if box is not None:   # a table or list that only shows part of itself
                detail += f"; [{self._view.to_model.get(box.id, box.id)}] {box.role} \"{box.name[:30]}\" can search for it"
        if ok and tool in ("scroll", "navigate", "back", "search", "switch_tab", "new_tab", "find", "open_app"):
            self._spots.clear()  # what sits at a position is different now
        if ok and tool in ("click", "double_click") and el is not None and el.bounds:
            self._spots.setdefault(_spot(tree, el), len(self._history_ref) + 1)
        if ok and tool == "close_tabs":
            self._closed += action["names"]
        if ok and kind:
            self._pressed.add(kind)
        if ok and tool == "type_submit" and _norm(action.get("text")) and "still in the field" not in detail:
            self._sent_to.setdefault(_norm(action["text"]), set()).add(self._open_with(tree))
        if ok and tool in ("type", "click", "double_click"):
            self._new_text = tool == "type" and bool((action.get("text") or "").strip())
            self._wrote |= self._new_text
        if ok and tool in ("click", "double_click", "right_click"):
            self._screen_before[key] = _screen_key(tree.text())
            if el is not None and el.bounds:
                self._screen_before[_spot(tree, el)] = self._screen_before[key]
        if tool == "read" and ok:
            detail = self._read_chunk(detail)
        if tool in ("read", "read_tabs") and ok and len(detail) > 200 and detail in prompt.format_history(self._history_ref):
            n = next((i for i, h in enumerate(self._history_ref, 1) if h.get("detail") == detail), "an earlier")
            what = f' (it is {detail.split(chr(10), 1)[0].rstrip(":")}: if that isn\'t the page you need, search for the right one)' \
                if detail.startswith('Tab "') else ""
            return "repeat", f"refused: step {n} already read this exact text{what}, it is above. Use it, or read something else" \
                + (": read more for its next part, or the number of another tab" if self._read_left else " (another tab: read_tabs N)")
        _emit(emit, {"type": "action_result", "ok": ok, "detail": detail[:300]})
        return ("ok" if ok else "error"), detail


# "done" is held only when the model is this sure it isn't. Measured at every step of the 41 eval
# tasks: 1 of 29 finished tasks held, 10 of 34 unfinished steps caught, the same anywhere from
# 0.01 to 0.1. At 0.5 it held 8 finished ones and made the model redo (and undo) one of them.
SURELY_NOT = 0.1
# Errors that may be over a moment later: these get another try. Not "is not on this page", or "takes no text".
_MAY_PASS = re.compile(r"\btimed?[- ]?out|\bbusy\b|\bin front of it\b|\bfailed\b|\bcould(?:n't| not)\b|^stopped|\bnot visible\b|\bno position\b", re.I)
MAX_IDLE = 6        # steps in a row that led to nothing new, before it must say what it couldn't do
ENOUGH = 0.75       # sure that what it did is all that was asked: stop
PART_LEFT = 0.4     # less sure than this that the last part of a request is done: it isn't
NOT_AGAIN = 0.4     # fairly sure: go on, but don't press the same kind of thing again
MAX_TRIES = 3       # that did nothing, before it must say it can't
# A question on the way: how likely this button loses something, and how likely they said that it may go. Of 24 made-up
# ones where the user has to be asked, 3 weren't, and of 37 where not, 1 was.
LOSES, MAY_GO = 0.2, 0.4
WAITS = 0.66        # that the screen waits for an answer: 0.69 and up for 8 of 8, up to 0.57 for others with two buttons
TWICE = 0.3         # that pressing a button again would do it twice: 0.38 and up for 11 of 12, up to 0.25 for others
SLOW_S = 3.0        # so long a page may take to show that it worked, before it counts as not showing it
SURELY_DONE = 0.7   # before "I'm stuck" is replaced by "That's done"
_NOT_DONE = "I tried, but I couldn't get that done."
_NOT_TYPED = "I'm not sure your text went in. Please check."
_STUCK = "I seem to be stuck. Can you tell me more?"
_UNFINISHED = "I couldn't finish that."
_WHICH_PAGE = "I opened a few pages, but I'm not sure this is the one you meant."

WHY_MAX = 320  # characters of reasoning before it is cut (normal: median 75, 95% under 230)
# What the line after a cut-short reasoning must start with. Asking again in words didn't work:
# the model kept explaining ("The user wants to close AI tabs... I will first check...") until the
# command failed with "I got confused".
_ACTION_WORDS = tuple(sorted(TOOLS))
_REPLIES = ("answer", "ask_user")
SURELY_SCRAP = 0.8
NOT_MEANT = 0.22   # of names that sound right, those that were meant got 0.27 and up, "Vercel" 0.13-0.17
WAS_MEANT = 0.45   # of doubtful names, those that were meant got 0.50-0.77, ordinary requests 0.11-0.35
_DID_YOU_MEAN = re.compile(r'^- "(.*)"; asked: "Did you mean (.+)\?"\Z', re.M)
_YES = re.compile(r"^\W*(?:(?:yes|yeah|yep|yup|sure|correct|right|exactly|ok|okay|that's right|i did|please|do it|go ahead)\b\W*)+$", re.I)
_NO = re.compile(r"^\W*(?:(?:no|nope|not that|i didn't|thanks)\b\W*)+$", re.I)
_LOOKS = {"find", "scroll", "look", "read", "read_tabs", "hover", "copy"}   # these change nothing
_SHOWS_NOTHING = {"read", "read_tabs", "look", "copy", "each", "close_tabs", "open_tabs"}   # done or learnt without a new screen
_ACTION_START = re.compile(r"^\s*(%s)\b(?!:\s*$)" % "|".join(sorted(TOOLS, key=len, reverse=True)))


_SCREEN_PARTS = set("navigation search form toolbar listbox menubar dialog alertdialog menu tablist webpage tabs alert group outline grid "
                    "tree popover list sheet table browser".split())


def screen_parts(text: str, top: int = 6) -> dict[str, int]:
    """Approximate tokens per top-level part of the screen, by role word only ("toolbar",
    "webpage", "tabs"...): no screen content, just where the size goes. Lines outside a part
    count as "other"."""
    sizes: dict[str, int] = {}
    part = "other"
    for ln in text.splitlines():
        if ln and not ln[0].isspace():
            m = re.match(r"^([a-z][a-z ]{1,20}?)(?: \"[^\n]*\")?:$", ln)
            part = m.group(1) if m and m.group(1) in _SCREEN_PARTS else ("header" if ln.startswith(("Page:", "App:", "Tabs:", "Menus:", "Focused:")) else "other")
        sizes[part] = sizes.get(part, 0) + len(ln) + 1
    big = sorted(sizes.items(), key=lambda kv: -kv[1])[:top]
    return {k: round(v / 4) for k, v in big}


def _cut_reasoning(line: str) -> str:
    """The reasoning line shortened to its first sentences (at most WHY_MAX characters)."""
    head = line[:WHY_MAX]
    for sep in (". ", "; ", ", "):
        i = head.rfind(sep)
        if i > 40:
            return head[: i + 1].rstrip(",;")
    return head.rsplit(" ", 1)[0]


# After these the screen belongs to another app or page, so reading it early is pointless
# (and in Mac apps would pin the session to the old app).
_SWITCHES = {"open_app", "navigate", "search", "create", "new_tab", "switch_tab", "close_tabs", "back", "quit_app"}
PREREAD_AFTER_S = 0.06


READ_CHARS = 8000  # ~2000 tokens of page text per read

# Told instead of its question, when it asks before looking anywhere.
_LOOK_FIRST = "you haven't looked anywhere yet: open the app, tab or search where this would be, and ask only if it isn't there"

_NO_SCREEN_CHANGE_EXPECTED = {"close_tabs", "open_tabs", "read_tabs", "each", "look", "read", "copy", "hover", "answer", "ask_user", "done", "replace_selection", "quit_app", "open_app"}


_IDS = re.compile(r"\[\d+\]\s?")
_ID_OR_QUOTE = re.compile(r'''"[^"]*"|(?<!\w)'[^']*'(?!\w)|\[(\d+)\]''')


def _renumbered(detail: str, to_model: dict[int, int]) -> str:
    """The element numbers in our own words, not in quotes: those are from the screen."""
    return _ID_OR_QUOTE.sub(lambda m: f"[{to_model.get(int(m[1]), m[1])}]" if m[1] else m[0], detail)
_FOCUS = re.compile(r"\s?\(focused\)|\bfocused,?\s?|^Focused: .*$", re.M)


MAX_SCREENS = 6      # earlier ones that are kept in the prompt
SCREEN_CHARS = 400   # of each
_ROLE = re.compile(r'(?:^|(?<=· ))[a-z]+ (?=")')


def _said_on(tree) -> list[str]:
    """The lines of a screen as text: no numbers, no kinds of control, no header."""
    return [ln for raw in tree.text().splitlines() if (ln := _ROLE.sub("", _IDS.sub("", _FOCUS.sub("", raw)).strip()))
            and not ln.startswith(("Page:", "App:", "Tabs:", "Menus:", "Shortcuts:", "Every element", "Media:", "Focused:", "---", "#"))
            and not ln.endswith(":")]


def _in_short(lines: list[str], request: str) -> str:
    """As many of them as fit, those with words of the request first."""
    said, room, keep = _words(request), SCREEN_CHARS, set()
    for i in sorted(range(len(lines)), key=lambda i: -len(_words(lines[i]) & said)):
        if len(lines[i][:120]) + 3 <= room:
            keep.add(i)
            room -= len(lines[i][:120]) + 3
    return " / ".join(lines[i][:120] for i in sorted(keep))


def _heading(tree, el) -> str:
    """The heading that element stands under."""
    head = ""
    for ln in getattr(tree, "lines", []) if el is not None else []:
        if ln.lstrip().startswith(f"[{el.id}] "):
            return head
        if re.match(r"\s*#+ \S", ln):
            head = _IDS.sub("", ln).strip("# ")[:50]
    return ""


def _screen_key(text: str) -> int:
    """The screen, ignoring which element has focus (clicking moves focus without doing more)."""
    return hash(_FOCUS.sub("", text))


def _new_lines(was: str, now: str) -> set[str] | None:
    """What is new on a screen that is otherwise the same: a video's time, a counter, an ad. None: it's another screen."""
    lines = lambda t: {x for ln in _IDS.sub("", _FOCUS.sub("", t)).splitlines() if (x := ln.strip())}
    a, b = lines(was), lines(now)
    changed = max(len(a - b), len(b - a))
    bare = lambda ls: {re.sub(r"\d+", "#", ln) for ln in ls}
    same = was.split("\n", 1)[0] == now.split("\n", 1)[0] and (
        changed <= 0.1 * len(a) or changed <= 2 and bare(a) == bare(b))
    return b - a if same else None


def _section_head(tree) -> str:
    """The current page/window header and front section label, ignoring element IDs and focus."""
    head = section = dialog = ""
    for raw in tree.text().splitlines():
        ln = _IDS.sub("", _FOCUS.sub("", raw)).strip()
        if not head and ln.startswith(("Page:", "App:")):
            head = ln
        elif not dialog and re.match(r"^(?:dialog|alertdialog|sheet|popover)\b", ln):
            dialog = ln
        elif not section and (re.match(r"^#+\s", ln) or re.match(r'^group\s+"', ln)):
            section = ln
    return "\n".join(x for x in (head, section, dialog) if x)


def _headings(tree) -> str:
    """What tells one screen of a site from another: its header and headings. Often the first heading is the same everywhere."""
    lines = [_IDS.sub("", _FOCUS.sub("", raw)).strip() for raw in tree.text().splitlines()]
    return "\n".join(lines[:1] + [ln for ln in lines if re.match(r"#+\s|(?:dialog|alertdialog)\b", ln)][:8]) if lines else ""


def _media(text: str) -> list[dict]:
    """What the page's `Media:` line says of each player on it. Empty: no such line."""
    line = re.search(r"^Media: (.+)$", text, re.M)
    out = []
    for one in line[1].split("; ") if line else []:
        kind, rest = one.split(" ", 1) if " " in one else (one, "")
        speed = re.search(r"speed ([\d.]+)x", rest)
        out.append({"kind": kind, "state": "playing" if rest.startswith("playing") else "paused",
                    "sound": "off" if "muted" in rest else "on", "captions": "on" if "captions on" in rest else "off",
                    "speed": speed[1] if speed else "1"})
    return out


def media_change(before: str, after: str) -> list[str]:
    """What started, stopped or changed in a player, in words: a button's label says what a click does, not what is so."""
    was, now = _media(before), _media(after)
    if before.split("\n", 1)[0] != after.split("\n", 1)[0] or [m["kind"] for m in was] != [m["kind"] for m in now]:
        # Another page or player. (Paused may only mean that it hasn't started yet.)
        return [f'the {m["kind"]} is playing now' for m in now if m["state"] == "playing"][:1]
    say = {"state": "the {kind} is {} now", "sound": "its sound is {} now", "captions": "its captions are {} now", "speed": "its speed is {}x now"}
    return list(dict.fromkeys(say[k].format(n[k], kind=n["kind"]) for w, n in zip(was, now) for k in say if w[k] != n[k]))


def screen_change(before: str, after: str, limit: int = 2) -> str:
    """A short note on what an action changed: lines that disappeared or appeared.
    Element numbers are ignored (they shift when a row disappears), and so is focus."""
    if not before:
        return ""
    norm = lambda t: [ln.strip() for ln in _IDS.sub("", _FOCUS.sub("", t)).splitlines() if ln.strip()]
    b, a = norm(before), norm(after)
    if b == a:
        return ""
    sb, sa = set(b), set(a)
    gone = [ln for ln in b if ln not in sa and not ln.startswith(("Page:", "App:", "Tabs:", "Media:", "---"))]
    new = [ln for ln in a if ln not in sb and not ln.startswith(("Page:", "App:", "Tabs:", "Media:", "---"))]
    clip = lambda ln: ln if len(ln) <= 70 else ln[:67] + "…"
    parts = media_change(before, after)
    if b[0:1] != a[0:1] and a[0:1] and a[0].startswith(("Page:", "App:")):
        parts.append(f"now on {clip(a[0])}")
    if front := next((ln for ln in new if re.match(r"(?:dialog|alertdialog|sheet|popover)\b", ln)), None):
        # What it covers isn't gone: "the link was archived in step 1", and it gave up on the story.
        parts.append(f"opened in front of the page, which is still there behind it: {clip(front.rstrip(':'))}")
        gone = []
    if gone:
        parts.append("gone: " + " / ".join(f'"{clip(x)}"' for x in gone[:limit]) + (f" (+{len(gone) - limit} more)" if len(gone) > limit else ""))
    if new:
        parts.append("new: " + " / ".join(f'"{clip(x)}"' for x in new[:limit]) + (f" (+{len(new) - limit} more)" if len(new) > limit else ""))
    return "; ".join(parts) if parts else "screen changed"


_STOP = {"the", "a", "an", "to", "and", "or", "of", "in", "on", "for", "with", "my", "me", "please", "can", "you",
         "could", "would", "it", "this", "that", "open", "click", "call", "message", "reply", "send", "email", "text",
         "number", "one", "is", "at", "from", "go", "i", "up", "new", "button", "all"}


# The request may have more than one part.
_SEVERAL = re.compile(r"\b(and|then|after|also|or|if|compare)\b|[,;]|[.!?]\s+\w", re.I)
_JOINS = re.compile(r",?\s+(?:and then|and after that|after that|then|and)\s+|[,;]\s+|[.!?]\s+", re.I)
_LEAD_IN = re.compile(r"^\W*(?:(?:no|nope|yes|yeah|ok|okay|hey|hi|so|well|now|um|uh|please|sorry|wait|actually)\b\W*)+", re.I)
_POLITE = re.compile(r"\W*\b(?:please|thanks|thank you|for me)\W*$", re.I)


def _last_part(request: str) -> str:
    """What comes last in a request with several parts. "" if it's only for some case ("or Slate if it's sold out")."""
    parts = _JOINS.split(_LEAD_IN.sub("", _POLITE.sub("", request.strip(" .!?"))))
    last = parts[-1].strip()
    return last if len(parts) > 1 and _words(last) and not re.search(r"\b(?:or|if|unless|but|before|after|when)\b", last, re.I) else ""


# Things are held against each other, which may take opening each one.
_COMPARING = re.compile(r"\b(?:compare|whichever|which (?:one|of)|the most|the least|the fewest|"
                        r"(?!(?:request|interest|suggest|harvest|forest|latest|honest|protest|contest|invest|digest|guest|quest|arrest|chest)\b)\w{3,}est)\b", re.I)
_BACK = re.compile(r"^\W*(?:(?:go )?back|return to)\b", re.I)
_OPENER = re.compile(r"^\W*(?:(?:view|show|see|open|more|full|read)\b\W*)*(?:details?|info|information|page|more|view|open|show)?\W*$", re.I)
# Asks for words to be written to someone or somewhere ("text" and the like only before a name).
_WRITES = re.compile(r"\b(?:[Tt]ell|[Aa]sk|[Ww]rite|[Tt]ype)\b|\b(?:[Mm]essage|[Tt]ext|[Ee]mail) (?=[A-Z])")
_AGAIN = re.compile(r"\b(again|twice|times|repeat|resend|another)\b", re.I)
# The request asks for something more than once ("add two slides", "next three times", "like all of them").
_MANY = re.compile(r"\b(twice|thrice|times|repeat|resend|another|each|every|all|both|several|few|"
                   r"two|three|four|five|six|seven|eight|nine|ten|\d+|"
                   r"and the next|and the other|one after)\b", re.I)
_MAC_KEY = re.compile(r"(media)?_?(volume|sound|brightness|mute|unmute|play|pause|next_?track|previous_?track|prev_?track)", re.I)
# "Can you try again?" asks for one more go at it, not for doing something more than once.
_TRY_AGAIN = re.compile(r"\btry\b[^.?!]{0,20}?\bagain\b", re.I)
# "Close this tab", "close tab 3", "close the last one": meant by place, not by what it's about.
_COUNTED = re.compile(r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th)|last|top|bottom)\b", re.I)


def _place(tree, el) -> str:
    """Which one of its list this is, as far as that is on screen."""
    if el is None or not el.bounds:
        return ""
    column = sorted({round(e.bounds[1]) for e in tree.elements.values()
                     if e.role == el.role and e.bounds and abs(e.bounds[0] - el.bounds[0]) <= 4})
    at = column.index(round(el.bounds[1])) + 1
    return f"it was number {at} of the {len(column)} on screen, counted from the top" if len(column) > 1 else ""


_BY_NUMBER = re.compile(r"\b(this|current|first|second|third|last|next|left|right|tab \d+)\b", re.I)
_OPEN = re.compile(r"\b(open|show|expand)\b", re.I)
_LISTS = {"combobox", "popup", "PopUpButton", "menubutton", "button", "clickable"}
# Controls that are meant to be pressed repeatedly.
_STEPPER = re.compile(r"\b(next|previous|prev|back|forward|more|increase|decrease|increment|decrement|zoom|"
                      r"undo|redo|sort(?:ed|ing)?|up|down|left|right|skip|refresh|reload|retry|try again|continue|ok|close|"
                      r"dismiss|expand|collapse|page \d+)\b|^\W{1,2}(\s|$)", re.I)


def _steps(el) -> bool:
    """By its own label, and only a short one: "Catch up on the news", or a row it stands in, isn't such a control."""
    name = (el.name or "") if el is not None else ""
    return len(name.split()) <= 4 and bool(_STEPPER.search(name))


def _spot(tree, el) -> tuple:
    """Where an element is: the page (header line) plus its rounded position, and what kind and size
    it is (an option that appears where the button was is something else)."""
    head = (tree.text().split("\n", 1)[0])[:120]
    x, y, w, h = el.bounds[:4]
    return head, el.role, round((x + w / 2) / 12), round((y + h / 2) / 12), round(w / 24), round(h / 12)


_ON_THE_WEB = re.compile(r"\b(tab|site|website|web|page|online|browser|\.com|dot com)\b", re.I)


def _app_for(url: str, request: str) -> str | None:
    """The installed app a web address stands for, when the user said its name."""
    host = re.sub(r"^(https?://)?((www|app|web|open)\.)*", "", url.lower()).split("/")[0]
    site = re.sub(r"\W", "", host.rsplit(".", 1)[0])
    said = re.sub(r"\W", "", request.lower())
    names = {re.sub(r"\W", "", a.lower().split(".")[0]): a for a in prompt.APPS}
    return names.get(site) if len(site) >= 3 and site in said else None


def _said_names(request: str) -> set[str]:
    """Names in a request: words with a capital that don't start a sentence (speech recognition writes them so)."""
    said = re.findall(r"(?<=[^.?!\s] )([A-Z][\w'’-]+)", request)
    return {p.lower() for w in said if not re.match(r"I['’]", w)
            for p in re.findall(r"\w+", re.sub(r"['’]s$", "", w)) if len(p) > 1}


# One item compared with the others. Not "last week", "at least 4 stars", "most of them", "top stories".
_BEST = re.compile(r"\b(cheapest|lowest|highest|newest|oldest|earliest|biggest|largest|smallest|longest|shortest|nearest|"
                   r"closest|fastest|(?:the|is) (?:best|worst|latest)|best[- ]\w+ed|(?<!at )(?:most|least) (?!of\b|likely\b)[a-z]{4,}|"
                   r"(?:first|last|top) (?:\d+|one|two|three|four|five|six|seven|eight|nine|ten))\b", re.I)
# What has to be compared to be known. Not "newest" or "first": those are mostly on top already.
_COMPARES = re.compile(r"^(?!.*\bsort\b).*\b(cheapest|lowest|highest|biggest|largest|smallest|longest|shortest|nearest|closest|fastest|"
                       r"(?:best|worst|highest|lowest)[- ]\w+ed|(?<!at )(?:most|least) (?!of\b|likely\b|recent\b)[a-z]{4,})\b", re.I)
# All of them ("archive every ad from the cheapest brands"), unless one is kept ("all but the latest").
_EVERY = re.compile(r"\b(all|every|each)\b(?!.*\b(except|but|besides|apart from|keep)\b)", re.I)
_GONE = "no longer in the list"
# Asks to be told something, so ending without saying it isn't done.
_WANTS_ANSWER = re.compile(r"^\W*(?:(?:so|ok|okay|and|hey|wait|um|well|alright)\b\W*)*(?:who|what|when|where|which|why|how|is|are|was|"
                           r"were|does|did|has|am|whose|(?:do|have) (?:i|you|we|they|any|these|those))\b|\b(?:tell me|summari[sz]e|explain|compare|describe|let me know|"
                           r"read (?:me|out|it|this)|how (?:many|much|long|old|tall)|check (?:if|whether|my|how|what))\b", re.I)
_OPENS = re.compile(r"^\W*(?:(?:can|could|would|will|you|please|just|now|ok|okay|hey|so|let's|i want to|i want you to)\b\W*)*"
                    r"(?:open|go to|go|pull up|bring up|take me to|show me|visit|switch to|find me)(?: up)?\s+(.+)$", re.I)
_PARTS = re.compile(r"\b(and|then|or|also|after|before|tabs?|cheapest)\b|, |[.;!?]\s", re.I)
_KIND_OF_PLACE = set("page tab section article paper site website link folder repo repository screen docs up out back again here "
                     "there about called named video its s".split())
_RESULTS = re.compile(r"[?&](q|query|search|search_query|k|_nkw|keywords?)=|/search\b", re.I)   # a page of search results
MAX_RETURNS = 4


_NUMBERS = "one two three four five six seven eight nine ten".split()
# An answer that only picks by place or number: "number 3", "the second one", "message the last one".
_PICK = re.compile(r"^\W*(?:(?:the|um|uh|oh|yes|yeah|ok|okay|it's|that's|i mean|please|number|option|message|text|call|email|open|pick|"
                   r"choose|select|click)\b\W*)*(first|second|third|fourth|fifth|last|top|bottom|\d+|%s)\b"
                   r"(?:\W+(?:one|please|option|in the list|on the list|from the top)\b)*\W*$" % "|".join(_NUMBERS), re.I)


def _asked_about(memory: str | None, request: str) -> str | None:
    """The request behind the question this one answers ("message Grace" for "number 3"), from the
    conversation so far (see Memory.text). None: nothing was asked, or the answer doesn't just pick one."""
    if not _PICK.search(request):
        return None
    out: list[str] = []
    for turn in reversed(re.split(r'^- (?=")', memory or "", flags=re.M)[1:]):
        m = re.match(r'"(.*?)"(?: -> did: |; asked: ")', turn, re.S)
        if not m or '; asked: "' not in turn:
            break
        out.insert(0, m.group(1))
        if not _PICK.search(m.group(1)):   # that was itself an answer: what was before it?
            break
    return " ".join(out) or None


def _opens_one(request: str) -> set[str] | None:
    """The words that name the one page or thing asked for ("open the talk page" -> talk). None: the
    request is something else, or more than opening one thing."""
    m = _OPENS.match(request)
    if not m or _WANTS_ANSWER.search(request):
        return None
    said = re.sub(r"\b[A-Z][\w'’]*(?: \d+)?|(?<=[a-z] )\d+$", "", m.group(1))   # not a name: "Attention Is All You Need", "CS 229", "problem 426"
    if _PARTS.search(said) or _MANY.search(said):
        return None
    return _words(re.sub(r"['’]s\b", "", m.group(1))) - _KIND_OF_PLACE


def _turned(before: str, after: str) -> bool:
    """The same list one page on: only a page number in the address differs."""
    bare = lambda u: re.sub(r"[?&/]?(?:page|p|start|offset|from)?[=/-]?\d+(?=$|[&#/])", "", u).rstrip("/?#")
    return bool(before) and before != after and bare(before) == bare(after)


def _new_page(h: dict, before, tree) -> bool:
    """That step worked and another page (or window) is on screen now."""
    top = lambda t: t.text().split("\n", 1)[0] if t is not None else ""
    if not h["result"].startswith("ok") or h["action"]["tool"] in ("find", "scroll", "read", "look", "key") or before is None:
        return False
    a, b = (getattr(before, "url", "") or "").split("#")[0], (getattr(tree, "url", "") or "").split("#")[0]
    app = not hasattr(tree, "page") and not hasattr(tree, "target_id")   # its address may stay the same
    return a != b or (app and top(before) != top(tree)) if a and b else top(before) != top(tree)


async def _items(env, whole: bool) -> list[dict] | None:
    """The page's list; None: there is none, or it's an app's."""
    if not hasattr(env, "items"):
        return None
    try:
        return await _safe(env.items(whole=whole))
    except TypeError:   # it has only one way
        return await _safe(env.items())


async def _tried(aw):
    """One item of many: an error is that item's, not the command's."""
    try:
        return await aw
    except Exception as e:  # noqa: BLE001
        return _Result(False, str(e) or type(e).__name__)


_TABS = re.compile(r"\btabs\b", re.I)
_ON = {"pressed", "checked", "on"}
_TURN_ON = re.compile(r"\b(?:turn|switch|put)\b.{0,40}\bon\b|\benable\b", re.I)
_TURN_OFF = re.compile(r"\boff\b|\bdisable\b|\btoggle\b", re.I)
MAX_SCROLLS = 10
_ROW_ROLES = {"row", "cell", "option", "treeitem", "listitem", "gridcell"}


@dataclass
class _Result:
    ok: bool
    detail: str = ""


def _one_list(a, b) -> bool:
    """Of one kind and in one column."""
    if a.role != b.role or not (a.bounds and b.bounds):
        return a.role == b.role and not a.bounds and not b.bounds
    return abs(a.bounds[0] - b.bounds[0]) <= 24 or abs(a.bounds[0] + a.bounds[2] - b.bounds[0] - b.bounds[2]) <= 4


def _rows(tree) -> list:
    """The rows of the biggest list in a window: elements of one row-like kind with text of their own,
    in one column (a sidebar's rows aren't the messages'; indented rows still end at the same edge)."""
    lists: list[list] = []
    for e in getattr(tree, "elements", {}).values():
        if e.role in _ROW_ROLES and len(e.name) > 2:
            mine = next((es for es in lists if _one_list(es[0], e)), None)
            if mine is None:
                lists.append(mine := [])
            mine.append(e)
    best = max(lists, key=lambda es: sum(len(e.name) for e in es), default=[])
    return best if len(best) >= 2 else []


def _tabs_line(tree) -> dict[int, str]:
    """The tabs numbered in the page's own `Tabs:` line (empty when tabs are elements on screen)."""
    return getattr(tree, "tab_names", {})


_WINDOWLESS = re.compile(r'^App: (.+?) \| Window: ""\n(?:.*\n)*?\(no window\)', re.M)


def _windowless_app(tree) -> str | None:
    m = _WINDOWLESS.match("\n".join(tree.text().split("\n")[:8]))
    return m.group(1) if m else None


# Fine to run many times: they move around or look without changing anything.
_REPEATABLE = {"scroll", "read", "read_tabs", "each", "key", "look", "find", "hover", "copy", "switch_tab"}


def _scroll_reversals(history: list[dict]) -> int:
    """How often the scrolling direction flipped among the latest consecutive scrolls."""
    dirs = []
    for h in reversed(history):
        a = h["action"]
        if a["tool"] != "scroll" or not h["result"].startswith("ok"):
            break
        dirs.append("up" if re.search("up|top", (a.get("text") or "").lower()) else "down")
    return sum(1 for x, y in zip(dirs, dirs[1:]) if x != y)
BROWSERS = {"Brave Browser", "Google Chrome", "Safari", "Arc", "Microsoft Edge", "Vivaldi", "Opera", "Chromium",
            "Firefox", "Google Chrome Canary", "Orion", "Zen"}
PAGE_WAIT_S = 3.0      # most a page load is waited for
PAGE_MIN_TOKENS = 200  # less web page than this right after loading something: maybe still loading


def _page_loading(tree, last_action: dict) -> bool:
    """A browser right after something that loads a page, showing (almost) no web page yet.
    Its UI goes quiet while the page is still coming over the network, so settling ends early."""
    if getattr(tree, "app", None) not in BROWSERS:
        return False
    tool = last_action.get("tool")
    if not (tool in ("navigate", "search", "create", "type_submit", "back", "click", "double_click")
            or (tool == "key" and _is_submit_key(last_action))):
        return False
    parts = screen_parts(tree.text(), top=50)
    if "tabs" not in parts and "toolbar" not in parts:
        return False  # not the browser's own window (a dialog, full screen video...)
    return _page_tokens(parts) < PAGE_MIN_TOKENS


def _page_tokens(parts: dict[str, int]) -> int:
    """Size of everything that is not the browser itself (a web page, a PDF viewer...)."""
    return sum(v for k, v in parts.items() if k not in ("tabs", "toolbar", "header", "other"))


async def _wait_for_page(env, tree):
    """Read again until the web page shows up and holds still (or PAGE_WAIT_S passes)."""
    t0, prev, still = time.perf_counter(), tree.text(), 0
    while time.perf_counter() - t0 < PAGE_WAIT_S:
        await asyncio.sleep(0.15)
        try:
            tree = await env.snapshot()
        except Exception:  # noqa: BLE001
            break
        text = tree.text()
        page = _page_tokens(screen_parts(text, top=50))
        still = still + 1 if text == prev else 0
        # Done: a full page that held still, or a small one (an error page) that held still a while.
        if (page >= PAGE_MIN_TOKENS and still >= 1) or (page > 0 and still >= 4):
            break
        prev = text
    return tree


EMPTY_CHARS = 700      # a screen with no more text than this and a sign that it's loading has nothing but its menu
LOAD_WAIT_S = 8.0      # most the content of a page is waited for, when the page says that it's loading
_LOADING = re.compile(r'(?:^|")\s*(?:(?:still |now )?(?:loading|fetching)(?! more\b)|please wait|(?:just )?(?:a|one) moment)\b[^"\n]{0,60}?(?:…|\.\.\.)|'
                      r'(?:^|")\s*(?:loading|please wait)\W*$', re.I | re.M)


async def _loading(tree, env) -> bool:
    """The screen says that more is coming."""
    return bool(_LOADING.search(_IDS.sub("", tree.text()))) or bool(hasattr(env, "loading") and await _safe(env.loading()))


_MORE = re.compile(r"more (interactive )?elements (below|above|outside)")
_SEARCH_ROLES = {"searchfield", "searchbox"}


def _field(el, tree):
    """The one text goes into: this one, or the one with the cursor."""
    return el or next((e for e in getattr(tree, "elements", {}).values() if "focused" in e.states), None)


def _names(tree) -> list[str]:
    return [e.name for e in getattr(tree, "elements", {}).values() if e.name] + _unnumbered_lines(tree)


# No name, just the word.
_APP_WORD = re.compile(r"^(?:(?:this|that|the|current) )*app(?:lication)?$", re.I)
_THIS_APP = re.compile(r"\b(?:quit|close|exit)(?: out of)? (?:(?:this|that|the|current) )*app(?:lication)?\b(?! store)", re.I)


def _named(app: str, said: str) -> float:
    """How much of an app's name was said: "quit chrome" says half of "Google Chrome"."""
    w = re.findall(r"\w+", re.sub(r"['’]", "", said.lower()))
    heard = {*(a for a, b in zip(w, w[1:] + [""]) if a != "app" or b == "store"),
             *(a + b for a, b in zip(w, w[1:]))}   # "what's app"
    name = re.findall(r"\w+", app.lower())
    return sum(x in heard for x in name) / len(name) if name else 0.0


def _field_with(tree, text: str):
    """The field that holds this typed text (fields show long text shortened with …)."""
    for e in getattr(tree, "elements", {}).values():
        v = _norm(e.value)
        core = v.strip("… ")
        # (letters in the middle of a word only count for longer text: "ok" isn't in "book flights")
        if v and (_has(text, v) or len(text) > 3 and text in v or ("…" in v and core and core in text)):
            return e
    return None


def _has(text: str, where: str) -> bool:
    """The text stands there, not only inside other words. (Both as _norm gives them.)"""
    return bool(text) and re.search(rf"(?<!\w){re.escape(text)}(?!\w)", where) is not None


def _norm(text) -> str:
    t = " ".join((text or "").split()).lower()
    return t if len(t) >= 2 else ""


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP}


def _unnumbered_lines(tree) -> list[str]:
    """Text lines on screen that have no element number (clickable by their text)."""
    out = []
    for ln in tree.text().splitlines():
        t = ln.strip()
        if not t or "[" in t or t.startswith(("Page:", "App:", "Tabs:", "Menus:", "Focused:", "Media:", "---", "#",
                                                   "Shortcuts:", "Every element also has actions:")) \
                or t.endswith(":"):
            continue
        m = re.match(r'^[a-z]+ "(.+)"$', t)  # `image "Profile"` -> Profile
        out.append((m.group(1) if m else t)[:80])
    return out


def _wants_more(text: str | None) -> bool:
    t = (text or "").strip().strip('"').lower()
    return t in ("more", "next", "continue", "the rest", "rest") or t.startswith("<")


def _action_key(h: dict) -> tuple:
    a = h["action"]
    return a["tool"], h.get("target") or a.get("element_id"), a.get("text")


def _url_key(tree) -> str:
    """Page URL for comparing lists: strips #anchor fragments, keeps #/... SPA routes."""
    u = getattr(tree, "url", "") or ""
    if "#" not in u:
        return u
    base, frag = u.split("#", 1)
    return u if frag.startswith("/") else base


_NOT_UNDO_VERBS = {"unread", "unpaid", "unsent", "unresolved", "unknown", "untitled", "unnamed"}


def _undoes(name: str, request: str) -> bool:
    """"Mute the video", and the button says Unmute: it's muted. The same for unfollow, unpin, unlike…"""
    m = re.match(r"^(un[a-z]{3,})\b", name.strip().lower())
    if not m or m.group(1) in _NOT_UNDO_VERBS:
        return False
    w, req = m.group(1), request.lower()
    said = set(re.findall(r"[a-z]+", req))
    if w in said or w[2:] not in said:
        return False
    return not re.search(rf"\b(?:don't|dont|do not|not|never|stop)\s+{w[2:]}\b|\b{w[2:]}\s+off\b|"   # "turn off mute"
                         rf"\b(?:off|disable|toggle|remove|undo|cancel)\s+(?:(?:the|my|this|that|of)\s+)?{w[2:]}\b", req)


# Nothing but playing or pausing what is there ("play the next song" is something else).
_MEDIA_ONLY = re.compile(r"^\W*(?:(?:can|could|would|will|you|please|just|now|ok|okay|hey|so|um|uh|go ahead and)\b\W*)*"
                         r"(pause|stop|play|resume|unpause|mute|unmute)\b\W*(?:(?:playing|the|this|that|it|my|video|movie|film|clip|"
                         r"music|song|track|audio|sound|podcast|playback|now|please|for me|thanks|thank you)\b\W*)*$", re.I)
_PLAY_CONTROL = re.compile(r"^(?:play|pause|resume|unpause|stop)\b", re.I)
_SOUND_CONTROL = re.compile(r"^(?:un)?mute\b", re.I)


def _is_so(action: dict, el, request: str, tree) -> str:
    """"Pause the video", and the page itself says it's paused: what is so already, if this action would undo it."""
    m = _MEDIA_ONLY.match(request)
    if not m or not (players := _media(tree.text())):
        return ""
    verb = m[1].lower()
    what, want, control = ("sound", "off" if verb == "mute" else "on", _SOUND_CONTROL) if "mute" in verb else \
        ("state", "playing" if verb in ("play", "resume", "unpause") else "paused", _PLAY_CONTROL)
    if any(p[what] != want for p in players):
        return ""
    label = ((el.name if el is not None else action.get("text")) or "").strip()
    kind = players[0]["kind"]
    if action["tool"] == "key":
        # The key may be meant for a music app behind a page with a paused video on it.
        elsewhere = verb in ("pause", "stop") and kind == "video" and re.search(r"\b(?:music|song|track|podcast)\b", request, re.I)
        if what != "state" or elsewhere or not re.fullmatch(r"(?:media)?_?play_?pause|space", action.get("text") or "", re.I):
            return ""
    elif action["tool"] not in ("click", "double_click") or len(label.split()) > 4 or not control.match(label):
        return ""
    return f"the {kind} is {want}" if what == "state" else f"the {kind}'s sound is {want}"


def _went_out(before, tree) -> str:
    """The text of a field that is empty now and stands elsewhere on the screen: it was sent."""
    now = _norm(tree.text())
    for e in getattr(before, "elements", {}).values():
        text = _norm(e.value) if e.role in ("textbox", "textarea", "textfield") and isinstance(e.value, str) else ""
        if _has(text, now) and not _has(text, _norm(before.text()).replace(text, "", 1)) \
                and not any(_norm(x.value) == text for x in tree.elements.values() if isinstance(x.value, str)):
            return text
    return ""


def _control(a: dict, el) -> tuple | None:
    """What kind of thing an action uses, wherever it is: every window's Close button is the same."""
    if a["tool"] in ("click", "double_click") and (el is None or el.role in ("button", "menuitem")):
        return "press", el.name if el is not None else a.get("text")
    if a["tool"] == "key":
        return "key", a.get("text")
    return ("close",) if a["tool"] in ("close_tabs", "quit_app") else None


def _last_turn(memory: str | None) -> dict:
    """The command before this one, from the conversation so far (see Memory.text): what it `did`, and `asked`."""
    turns = re.split(r'^- (?=")', memory or "", flags=re.M)[1:]
    if not turns:
        return {}
    did = re.search(r'" -> did: (.*?)(?:; (?:asked|answered|said): "|$)', turns[-1], re.S)
    return {k: v for k, v in (("did", did and did.group(1).strip()), ("asked", '; asked: "' in turns[-1] or None)) if v}


def _looping(history: list[dict]) -> bool:
    """Same action twice on an unchanged screen, or three times in a row regardless."""
    # Refused repeats aren't counted: refusing already broke that loop (see _act).
    history = [h for h in history if not h.get("batched") and not h.get("result", "").startswith("repeat")]
    if len(history) < 2:
        return False
    key = _action_key
    a, b = history[-1], history[-2]
    if key(a) != key(b) or a.get("result", "").startswith("error"):   # (a third try at what fails is refused, see _try)
        return False
    if a["action"]["tool"] in ("scroll", "key"):
        return a.get("screen") == b.get("screen")
    if len(history) >= 3 and key(history[-3]) == key(a):
        # A new screen every time is progress (a calendar's Next); more than that isn't.
        same = [h for h in history[-12:] if key(h) == key(a)]
        return len({h.get("screen") for h in same}) < len(same) or len(same) >= 12
    return a.get("screen") == b.get("screen")


def _target_name(tree, element_id) -> str | None:
    if element_id is None or not hasattr(tree, "find"):
        return None
    el = tree.find(element_id)
    return el.name[:60] if el and el.name else None


def _after_another(tree, el, lines: list[str], i: int) -> bool:
    """The text above an element belongs to the one before it: a list of buttons with their own names, each with
    its text below it."""
    above = next((m for ln in reversed(lines[:i]) if (m := re.match(r"\s*\[(\d+)\] ", ln))), None)
    prev = tree.find(int(above[1])) if above else None
    return prev is not None and prev.role == el.role and prev.name != el.name and \
        sum(e.role == el.role and e.name == el.name for e in tree.elements.values()) == 1


def _describe(tree, element_id) -> str | None:
    """Element name plus the text line it belongs to, for the step history."""
    if element_id is None or not hasattr(tree, "find"):
        return None
    el = tree.find(element_id)
    if el is None:
        return None
    if el.context:
        return f"{el.name} (in: {el.context})"
    lines = getattr(tree, "lines", [])
    tag = f"[{el.id}] "
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith(tag):
            for back in reversed(lines[max(0, i - 4):i]):
                b = back.strip()
                if b and not b.startswith("[") and not b.endswith(":") and not b.startswith("Page:"):
                    if _after_another(tree, el, lines, i):   # "$49" is the price of the one above, not this one's
                        break
                    return f"{el.name} (in: {b[:40]})"
            break
    return el.name


async def _deny(_reason: str) -> bool:
    return False


async def _safe(aw):
    try:
        return await aw
    except Exception:  # noqa: BLE001
        return None


def _emit(emit: Emit, event: dict) -> None:
    try:
        r = emit(event)
        if asyncio.iscoroutine(r):
            asyncio.ensure_future(r)
    except Exception:  # noqa: BLE001
        pass


# How a result starts, in our own words; what comes after may be from the screen.
_RESULT = re.compile(
    r"(?:not (?:repeated|done|typed|clicked|sent again|accepted)|nothing typed|user declined|refused|clicked|right-clicked|typed|pressed|opened|"
    r"closed|scrolled|selected|chose|picked|found|set to|moved to|it stays at|switched to|went back|dragged|pointer over|asked|quit|ran menu command|"
    r"emptied the field|cleared the field|replaced selection|copied|no (?:element|option|tab|app|menu item|window|readable text|text field|"
    r"previous page|such tabs|running app)|(?:click|find|read|navigation|vision) failed|needs|could not|something is in front of it|"
    r"that (?:item|row) is no longer in the list|this item has no|none of the)\b"
    r"(?:,? (?:\[-?\d+\]|\(?-?[\d.]+(?:, ?-?[\d.]+\))?|at|in|into|to|from|up|down|and pressed Enter|chars|characters|new tab\(s\)|items? fits?|"
    r"on screen|via DOM)(?!\w))*", re.I)


def _without_screen_text(trace: dict) -> dict:
    """What is saved of a command: tools, numbers, status and timings. Not what the screen said: reasoning,
    speech and results are only counted, and words in an action are kept if the user said them."""
    size = lambda s: f"[{len(s)} characters, not saved]" if s else ""
    said = set(re.findall(r"\w+", trace.get("request", "").lower()))
    own = lambda s: s if set(re.findall(r"\w+", s.lower())) <= said else size(s)
    place = lambda s: s if re.fullmatch(r"[\d\s,.-]*", s) else own(s)   # a tab's number or a point, not a typed code

    def site(address: str) -> str:
        try:
            u = urlsplit(address if "://" in address else "//" + address)
            return u.hostname or u.scheme
        except ValueError:
            return ""

    def act(a: dict) -> dict:
        ours = {"navigate": site, **dict.fromkeys(("key", "scroll", "open_app", "quit_app"), str),
                **dict.fromkeys(("click_point", "drag", "switch_tab", "close_tabs", "read_tabs", "open_tabs"), place)}.get(a.get("tool"), own)
        return {k: ours(a[k]) if k == "text" else own(a[k]) if k == "button" else a[k]
                for k in ("tool", "element_id", "text", "do", "button") if a.get(k) is not None}

    def lines(raw: str) -> str:
        acts = [a for ln in raw.splitlines() if _ACTION_START.match(ln) or re.match(r"(answer|ask_user|done):", ln) if (a := parse_action(ln))]
        return "\n".join([json.dumps(act(a), ensure_ascii=False) for a in acts] + [size(raw)])

    def detail(d: str) -> str:
        m = _RESULT.match(d)
        ours = m.group(0) if m else ""
        return " ".join(filter(None, (ours, size(d[len(ours):]))))

    out = dict(trace, steps=[dict(s) for s in trace.get("steps", [])])
    for s in out["steps"]:
        s.pop("screen", None)
        s["raw"] = lines(s.get("raw") or "")
        s["detail"] = detail(s.get("detail") or "")
        if s.get("url"):
            s["url"] = site(s["url"])
        if s.get("then"):
            s["then"] = [{"action": act(b["action"]), "status": b.get("status"), "role": b.get("role"),
                          "detail": detail(b.get("detail") or "")} for b in s["then"]]
    if "detail" in out:
        out["detail"] = detail(out["detail"] or "")
    if out.get("action"):   # an instant command
        out["action"] = act(out["action"])
    if "speech" in out:
        out["speech"] = size(out["speech"] or "")
    return out


def _write_trace(trace: dict) -> None:
    trace = _without_screen_text(trace)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        day = time.strftime("%Y%m%d")
        with open(LOG_DIR / f"traces-{day}.jsonl", "a") as f:
            f.write(json.dumps(trace, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _valid(final) -> bool:
    return isinstance(final, dict) and final.get("tool") in TOOLS


_ON_SCREEN_ROLES = {"checkbox", "radio", "switch", "textbox", "searchbox", "combobox", "option",
                    "menuitemcheckbox", "menuitemradio", "spinbutton", "slider", "textfield", "textarea"}


def _stays_on_screen(a: dict, tree) -> bool:
    """Batched clicks must be on controls that don't navigate (checkboxes, fields...)."""
    if a["tool"] != "click":
        return True
    el = tree.find(a["element_id"]) if a.get("element_id") is not None and hasattr(tree, "find") else None
    return el is not None and el.role in _ON_SCREEN_ROLES


def _presses(a: dict, el) -> bool:
    """It presses a button, or Enter: not a field, a tick box or a row that is only picked. (Text that is typed and
    sent in one go is followed by itself, see _check_sent.)"""
    if a["tool"] in ("click", "double_click"):
        return el is None or el.role in ("button", "clickable", "link", "menuitem")
    return a["tool"] == "menu_search" or _is_submit_key(a)


def _is_submit_key(a: dict) -> bool:
    if a["tool"] != "key":
        return False
    *mods, key = (a.get("text") or "").lower().replace(" ", "").split("+")
    return key in ("enter", "return") and set(mods) <= {"meta", "cmd", "command", "ctrl", "control"}


def _settle_kind(a: dict, tree) -> str:
    """How long to wait for the app after an action: typing barely changes anything,
    a button or link can load a whole new page."""
    tool = a.get("tool")
    if tool in ("type", "select", "scroll", "find", "read", "read_tabs", "open_tabs", "copy") or (tool == "key" and not _is_submit_key(a)):
        return "none"
    if tool in ("hover", "right_click"):
        return "light"
    if tool == "click" and _stays_on_screen(a, tree):
        return "light"
    return "full"


def _same_element(old_tree, new_tree, element_id: int) -> int | None:
    """The id of the same element in a fresh snapshot, when it's clearly the same: the same node of the
    page, or the only one with its name, or still in its place. Not the "11" of another month."""
    el = old_tree.find(element_id) if hasattr(old_tree, "find") else None
    if el is None:
        return None
    alike = lambda t: [e for e in t.elements.values() if (e.role, e.name) == (el.role, el.name)]
    before, same = alike(old_tree), alike(new_tree)
    if len(before) > 1 or len(same) > 1:
        row = _describe(old_tree, el.id)   # "Done (in: Call the bank)"
        before, same = ([e for e in es if _describe(t, e.id) == row] for t, es in ((old_tree, before), (new_tree, same)))
    # A page's nodes keep their number for as long as they exist; an app's elements are counted anew each time.
    window = getattr(new_tree, "window_id", None)
    page = window(element_id) is None if window else hasattr(new_tree, "target_id")
    node = next((e for e in same if e.backend_id == el.backend_id and e.frame_id == el.frame_id), None) if page else None
    if node is not None:
        return node.id
    if len(same) == len(before) == 1 and re.search(r"[^\W\d_]{2}", el.name or ""):
        return same[0].id
    if page and el.name:   # drawn again: a bare "14" may now be another month's
        return None
    here = [e for e in same if (e.bounds and el.bounds and all(abs(a - b) <= 4 for a, b in zip(e.bounds, el.bounds)))
            or (not (e.bounds and el.bounds) and e.id == element_id)]
    return here[0].id if len(here) == 1 and len(same) == len(before) else None
