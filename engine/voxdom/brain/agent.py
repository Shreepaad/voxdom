"""The agent loop: screen -> model -> (guard) -> action -> settle -> repeat.

Environment-agnostic: works with BrowserSession (CDP) or NativeSession (the
Swift daemon's accessibility layer), anything with the `Env` methods below.
"""
from __future__ import annotations

import asyncio
import re
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from ..safety.guard import Guard, Verdict
from . import prompt, sites
from .llm import LLM, MLXWorker
from .screenview import ScreenView
from .schema import BATCHABLE, BY_TEXT, MAX_THEN, NEEDS_ELEMENT, TERMINAL, TOOLS
from .soundalike import sounds_like
from .stream import StreamParser

LOG_DIR = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom")) / "logs"
TRACE_SCREENS = os.environ.get("VOXDOM_TRACE_SCREENS") == "1"  # also log what the model saw each step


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
                 max_steps: int = 12):
        self.llm = llm
        self.guard = guard or Guard()
        self.worker = worker or MLXWorker.get()
        self.max_steps = max_steps
        self._cancel = asyncio.Event()
        self._look = None
        self._last_look = ""
        self._last_ok: dict | None = None
        self._read_left = ""
        self._amb_warned: set = set()
        self._sent, self._typed, self._request = {}, None, ""
        # The inspector window is open: send what the model sees and decides (live only, never saved).
        self.inspect = False
        self._history_ref: list[dict] = []
        self._request_words = ""
        self.last_did = ""

    def cancel(self) -> None:
        self._cancel.set()

    async def warm(self) -> None:
        await asyncio.wrap_future(self.worker.submit(self.llm.warm_prefix, prompt.system_messages()))
        # One real generation compiles the GPU kernels for this shape of request.
        await asyncio.wrap_future(self.worker.submit(
            self.llm.stream, prompt.build("warm up", "Page: \"Blank\" | about:blank", []), max_tokens=40))

    # ------------------------------------------------------------------ run

    async def run(self, request: str, env: Env, *, emit: Emit | None = None, confirm: Confirm | None = None,
                  look: Look | None = None, first_tree=None, selection: str | None = None,
                  extra: str | None = None, memory: str | None = None, meta: dict | None = None) -> AgentResult:
        self._cancel.clear()
        self.last_did = ""
        self._look = look
        self._last_look = ""
        self._last_ok: dict | None = None
        self._fails: dict[tuple, int] = {}          # action -> times it failed this command
        self._ok_count: dict[tuple, int] = {}       # action -> times it succeeded this command
        self._spots: dict[tuple, int] = {}          # (screen, position) clicked successfully -> step
        self._spot_warned: set = set()
        self._no_effect: dict[tuple, set] = {}      # action -> screens where it changed nothing
        emit = emit or (lambda e: None)
        confirm = confirm or _deny
        history: list[dict] = []
        trace = {"request": request, "t0": time.time(), "steps": [], **(meta or {})}
        t_start = time.perf_counter()
        errors = 0
        blocked = 0
        repeats = resends = redos = 0
        tree = None
        self._worked: dict[tuple, int] = {}         # action -> step number where it succeeded
        self._read_left = ""                        # the unread rest of the last read
        self._amb_warned: set = set()
        self._view = ScreenView()                   # whole screen, or earlier screen + changes
        self._sent: dict[str, int] = {}             # text already sent this command -> step
        self._typed: str | None = None
        self._typed_step = 0
        self._unsent = False                        # typed text was still in its field after sending it
        self._held: str | None = None               # why this done / ask_user isn't accepted yet
        self._held_before: set[str] = set()         # each is held back once per command
        self._request = request
        # The words the user said: this request and, for follow-ups, the earlier ones.
        self._request_words = request + " " + " ".join(re.findall(r'^- "([^"]*)"', memory or "", re.M))
        result = AgentResult("max_steps", "I couldn't finish that.")
        spoke_ack = False
        self._history_ref = history
        self._reopened = False

        try:
            for step in range(self.max_steps):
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
                snap_ms = (time.perf_counter() - t_snap) * 1000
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
                    left = self._check_sent(last_h, tree)
                    if left:
                        last_h["result"] += "; " + left
                    if not change and "not clicked:" not in last_h["result"] and last_h["action"]["tool"] not in _NO_SCREEN_CHANGE_EXPECTED:
                        # On this screen it won't be run again (see _act).
                        self._no_effect.setdefault(_action_key(last_h), set()).add(_screen_key(tree.text()))
                screen_text, changes = self._view.show(tree)
                msgs = prompt.build(request, screen_text, history, selection if step == 0 else None, extra, memory,
                                    changes, sounds_like(request, _names(tree)))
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
                    msgs, tree, env, emit, confirm, step, spoke_ack)
                if not _valid(final) and act_task is None:
                    # Rare: no valid action line. Retry once with a reminder of the format.
                    trace["steps"].append({"raw": out, "error": "malformed, retrying"})
                    fix = msgs + [{"role": "assistant", "content": out},
                                  {"role": "user", "content": "That was not a valid action line. Reply again: "
                                   "an optional why: line, one action line such as `click 7`, then say:."}]
                    out, stats, final, act_task, speech = await self._generate(
                        fix, tree, env, emit, confirm, step, spoke_ack)
                if not _valid(final):
                    result = AgentResult("error", "Sorry, I got confused.")
                    trace["steps"].append({"raw": out, "error": "unparseable"})
                    break
                tool = final["tool"]
                status, detail = ("skipped", "")
                t_act = time.perf_counter()
                if act_task is not None:
                    status, detail = await act_task
                # More actions on the same screen ("then"), e.g. the rest of a form.
                batch: list[dict] = []
                then_note = ""
                if final.get("then") and status == "ok" and tool not in TERMINAL:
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
                            "changes_only": changes is not None, "page_wait_ms": page_wait_ms,
                            "raw": out, "status": status, "detail": detail, "then": batch,
                            "url": getattr(tree, "url", ""), "app": getattr(tree, "app", None) or getattr(tree, "front_app", None)}
                step_rec["screen_parts"] = screen_parts(tree.text())
                if TRACE_SCREENS:
                    step_rec["screen"] = tree.text()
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
                        say = final["text"].strip()  # what was actually spoken (see _generate)
                    if tool == "done" and spoke_ack and step <= 1:
                        say = ""  # single action: the acknowledgement was enough
                    if not say.strip() and history and history[-1]["action"]["tool"] == "look" \
                            and history[-1].get("detail"):
                        # Ended right after looking without saying what it saw: say the look answer,
                        # otherwise the user hears nothing ("summarize this", "what is this about?").
                        say = history[-1]["detail"]
                        tool = "answer"
                        _emit(emit, {"type": "speech_delta", "text": say})
                        _emit(emit, {"type": "speech_end"})
                    result = AgentResult(tool, say)
                    break
                if tool == "replace_selection":
                    result = AgentResult("done" if status == "ok" else "error",
                                         final.get("speech", "") if status == "ok" else detail)
                    break
                if status == "cancelled":
                    result = AgentResult("cancelled", "Okay, I won't.")
                    break
                if status == "blocked":
                    blocked += 1
                    if blocked >= 2 or tool not in ("type", "type_submit"):
                        result = AgentResult("error", f"I can't do that: {detail}.")
                        break

                self._last_ok = final if status == "ok" else None
                real = self._view.real_id(tree, final.get("element_id"))
                target = _describe(tree, real)
                acted_on = tree.find(real) if real is not None and hasattr(tree, "find") else None
                main = {k: final.get(k) for k in ("thought", "tool", "element_id", "text")}
                res = "ok" if status == "ok" else f"{status}: {detail}"
                if then_note and not batch:
                    res += f" ({then_note})"
                history.append({"action": main, "target": target, "detail": detail,
                                "role": acted_on.role if acted_on else None,
                                "screen": hash(tree.text()), "result": res})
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
                        self._fails[_action_key(h)] = self._fails.get(_action_key(h), 0) + 1
                repeats = repeats + 1 if status == "repeat" else 0
                resends = resends + 1 if status == "repeat" and detail.startswith("not sent again") else resends
                if resends >= 2:
                    # It keeps trying to send what already went out: the sending part is done, it just
                    # can't tell from the screen. Better to say so than "I seem to be stuck".
                    result = AgentResult("done", "That's sent.")
                    break
                redos = redos + 1 if status == "repeat" and detail.startswith("not repeated:") else 0
                if redos >= 2:
                    # It keeps wanting to redo something that already worked: because the screen didn't
                    # visibly change (a call button, a background action), or it doubts a click that did.
                    worked = any("it worked" in (h.get("result") or "") for h in history[-3:])
                    result = AgentResult("done", "Done." if worked or "it worked" in detail else
                                         "I did that, but I don't see a change on screen.")
                    break
                if repeats >= 3:
                    result = AgentResult("stuck", "I seem to be stuck. Can you tell me more?")
                    break
                errors = errors + 1 if status not in ("ok", "blocked", "repeat") else 0
                if errors >= 3:
                    result = AgentResult("error", "That didn't work, sorry.")
                    break
                if _looping(history):
                    result = AgentResult("stuck", "I seem to be stuck. Can you tell me more?")
                    break
                if tool == "look" and look is not None and status == "ok":
                    pass  # vision answer already appended via detail
                _emit(emit, {"type": "state", "state": "settling"})
                last = batch[-1]["action"] if batch else final
                t_settle = time.perf_counter()
                kind = _settle_kind(dict(last, element_id=self._view.real_id(tree, last.get("element_id"))), tree)
                await self._settle_and_preread(env, kind, last, request, history, extra, memory)
                step_rec["settle_ms"] = round((time.perf_counter() - t_settle) * 1000)
                if self.inspect:
                    _emit(emit, {"type": "inspect_settle", "step": step + 1, "settle_ms": step_rec["settle_ms"]})
        except asyncio.CancelledError:
            result = AgentResult("cancelled", "")
            raise
        finally:
            result.steps = trace["steps"]
            result.did = self.last_did = prompt.format_did(history)
            result.timings = {"total_ms": round((time.perf_counter() - t_start) * 1000)}
            trace.update(status=result.status, speech=result.speech, total_ms=result.timings["total_ms"])
            _write_trace(trace)
            _emit(emit, {"type": "agent_done", "status": result.status, "speech": result.speech})
        return result

    def _note_sent(self, h: dict, step: int) -> None:
        """Remember text that went out (typed + Enter, or + a Send button), so it isn't sent twice."""
        a, detail = h["action"], h.get("detail") or ""
        if a["tool"] == "type_submit" or (a["tool"] == "type" and a.get("submit")):
            if _norm(a.get("text")) and "still in the field" not in detail:
                self._sent.setdefault(_norm(a.get("text")), step)
            self._typed = None
        elif a["tool"] == "type" and _norm(a.get("text")):
            self._typed, self._typed_step, self._unsent = _norm(a.get("text")), step, False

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
        # Enter empties a field by sending. A click may have cancelled instead: then the text
        # isn't anywhere on screen.
        if pressed or text in _norm(tree.text()):
            self._sent.setdefault(text, self._typed_step)
        self._typed, self._unsent = None, False
        return ""

    async def _finished(self, msgs) -> bool:
        """Ask the model the plain question before accepting "done". While planning the next step it
        often claims success ("the game is playing itself"); asked only this, it sees the screen
        doesn't show it. Once per command: after that its answer stands."""
        if "check" in self._held_before or not self._history_ref or not hasattr(self.llm, "yes"):
            return True
        ok = SURELY_NOT <= await asyncio.wrap_future(self.worker.submit(
            self.llm.yes, prompt.finished_question(msgs), checkpoint_before=prompt.checkpoints))
        if not ok:
            self._held_before.add("check")
        return ok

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
        wanted = (action.get("text") or "").strip() or front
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

    def _ambiguous(self, action: dict, el, tree) -> str | None:
        """'message Grace' with Grace Hopper 1..12 on screen: picking one is a guess. Say which
        items also match (once per command), so the model asks instead of guessing."""
        if el is None or not el.context or action["tool"] not in ("click", "double_click", "type", "type_submit") \
                or not hasattr(tree, "elements"):
            return None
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
        next step just doesn't match the early read and reads the screen normally."""
        if kind == "none" or last.get("tool") in _SWITCHES:
            await env.settle(kind)
            return
        settle = asyncio.ensure_future(env.settle(kind))
        await asyncio.sleep(PREREAD_AFTER_S)
        if not settle.done():
            try:
                early = await env.snapshot()
                screen_text, changes = self._view.show(early, commit=False)
                msgs = prompt.build(self.llm.SENTINEL, screen_text, history, None, extra, memory, changes)
                # queued ahead of the next step
                self.worker.submit(self.llm.prefill_screen, msgs, checkpoint_before=prompt.checkpoints)
            except Exception:  # noqa: BLE001
                pass
        await settle

    # ------------------------------------------------------------------ one model call

    async def _generate(self, msgs, tree, env, emit, confirm, step, spoke_ack, prefix: str | None = None,
                        action_next: bool = False):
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
            prefix = "why:" if step > 0 else ""
        extra_kw = {"doubts": True} if self.inspect else {}
        if self.inspect:
            _emit(emit, {"type": "inspect_text", "step": step + 1, "text": prefix, "start": not forced})
        t_sub = time.perf_counter()
        # The HUD says "Reading the screen" until the first word comes out: on a new or big
        # screen that's most of the wait, and the user saw only "Thinking".
        _emit(emit, {"type": "state", "state": "reading", "step": step + 1})
        fut = asyncio.wrap_future(self.worker.submit(
            self.llm.stream, msgs, max_tokens=1200, on_text=on_text, stop=stop_evt.is_set, prefix=prefix,
            **({"first_words": _ACTION_WORDS} if action_next else {}),
            checkpoint_before=prompt.checkpoints, **extra_kw))
        fut.add_done_callback(lambda _f: loop.call_soon_threadsafe(q.put_nowait, None))

        parser = StreamParser()
        parser.feed(prefix)
        line_spoken = False
        act_task = None
        speech_parts: list[str] = []
        speak = False
        first_line, first_done, rambling = prefix, False, False
        rest, rest_checked = "", False
        wrote = False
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
                    # Speak the acknowledgement of the first step and any final reply.
                    speak = (step == 0 and not spoke_ack) or tool in ("answer", "ask_user") or \
                            (tool == "done" and step > 1)
                    if tool in ("done", "ask_user"):
                        self._held = self._hold(val, tree)
                    ending = tool == "done" and not self._held   # say it once it's checked
                    if self._held:
                        speak = False
                    elif tool in ("answer", "ask_user") and (val.get("text") or "").strip():
                        # The answer/question written on the action line is the real content
                        # (the say: line after it is often just "Summarized it."): speak that.
                        _emit(emit, {"type": "speech_delta", "text": val["text"].strip()})
                        speech_parts.append(val["text"].strip())
                        line_spoken = True
                        speak = False
                    _emit(emit, {"type": "action_planned", "action": val, "step": step + 1,
                                 "target": _target_name(tree, self._view.real_id(tree, val.get("element_id")))})
                    if tool not in ("done", "answer", "ask_user"):
                        act_task = asyncio.ensure_future(self._act(val, tree, env, emit, confirm))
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
            cut = first_line if len(first_line) <= WHY_MAX else _cut_reasoning(first_line)
            out2, stats2, final, act_task, speech = await self._generate(
                msgs, tree, env, emit, confirm, step, spoke_ack, prefix=cut + "\n", action_next=True)
            stats2.total_ms += stats.total_ms
            stats2.first_token_ms += stats.total_ms
            stats2.marks["reasoning_cut"] = True
            return cut[len(prefix):] + "\n" + out2, stats2, final, act_task, speech
        if ending:
            if not await self._finished(msgs):
                self._held, speak = "the screen doesn't show that everything in the request has happened", False
            elif speak:
                _emit(emit, {"type": "speech_delta", "text": "".join(speech_parts)})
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
            if a["element_id"] is not None:
                new_id = _same_element(orig, fresh, self._view.real_id(orig, a["element_id"]))
                if new_id is None:
                    return done, f"the screen changed; {left} extra action(s) not run, plan them again"
                a["element_id"] = new_id
            tree = fresh
            _emit(emit, {"type": "action_planned", "action": a, "step": None,
                         "target": _target_name(tree, a.get("element_id"))})
            status, detail = await self._act(a, tree, env, emit, confirm)
            el = tree.find(a["element_id"]) if a.get("element_id") is not None else None
            done.append({"action": a, "status": status, "detail": detail, "role": el.role if el else None, "target": _describe(tree, a.get("element_id"))})
            if status != "ok":
                return done, f"stopped; {left - 1} extra action(s) not run" if left > 1 else ""
            if a["tool"] == "type_submit" or _is_submit_key(a):
                break  # the page probably changes after a submit
            prev = a
        return done, ""

    # ------------------------------------------------------------------ execution

    async def _act(self, action: dict, tree, env, emit, confirm) -> tuple[str, str]:
        tool = action["tool"]
        el = None
        shown_id = action.get("element_id")  # the number the model used
        if shown_id is not None:
            action = dict(action, element_id=self._view.real_id(tree, shown_id))  # -1: no such number
        if action.get("element_id") is not None and hasattr(tree, "find"):
            el = tree.find(action["element_id"])
            if el is None:
                hint = _unnumbered_lines(tree)
                verb = action["tool"]
                return "error", f"no element [{shown_id}] on screen" + (
                    f'. Things without a number are used by their text, e.g. {verb} "{hint[0]}"'
                    + (f' (others: {", ".join(repr(h) for h in hint[1:4])})' if len(hint) > 1 else "")
                    if hint and verb in BY_TEXT else "")
        elif tool in BY_TEXT and (action.get("text") or "").strip():
            pass  # click "Some text": the environment finds it by its text
        elif tool in NEEDS_ELEMENT:
            return "error", f"{tool} needs an element_id"
        if tool in ("type", "type_submit"):
            sent = self._sent.get(_norm(action.get("text")))
            if sent and not _AGAIN.search(self._request):
                return "repeat", f'not sent again: step {sent} already sent this exact text (it went out, it ' \
                                 'should be in the conversation now). If that was the request, use done'
        key = _action_key({"action": action, "target": _describe(tree, action.get("element_id"))})
        if self._fails.get(key, 0) >= 2:
            return "repeat", "refused: this exact action already failed twice. Do something different " \
                             "(another element, find, click \"text\", search, look) or ask_user"
        if _screen_key(tree.text()) in self._no_effect.get(key, ()):
            if key in self._worked:
                return "repeat", f"not repeated: step {self._worked[key]} already did exactly this and it " \
                                 "succeeded (some actions show no change on screen). If that completes the " \
                                 "request, use done; otherwise do the next part"
            return "repeat", "refused: this exact action already did nothing on this same screen. Do something " \
                             "different (another element, find, click \"text\", search, look) or ask_user"
        many = _MANY.search(self._request) or _STEPPER.search(key[1] if isinstance(key[1], str) else "")
        if tool in ("click", "double_click", "right_click", "back") and key in self._worked and not many:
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
                and not _STEPPER.search(el.name or "") and _spot(tree, el) in self._spots \
                and _spot(tree, el) not in self._spot_warned:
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

        if tool in ("search", "create"):
            url = sites.search_url(action.get("text") or "") if tool == "search" else \
                sites.new_url(action.get("text") or "")
            if url is None:
                known = ", ".join(sorted(sites.NEW)) if tool == "create" else "search SITE \"words\""
                return "error", f"can't {tool} that; use {known}"
            action = {"tool": "navigate", "element_id": None, "text": url}
        amb = self._ambiguous(action, el, tree)
        if amb:
            return "error", amb
        if tool == "copy":
            text = action.get("text") or ""
            if not text.strip():
                action = {"tool": "key", "element_id": None, "text": "Meta+C"}  # copy the selection
                tool = "key"
            else:
                try:
                    proc = await asyncio.create_subprocess_exec("/usr/bin/pbcopy", stdin=asyncio.subprocess.PIPE)
                    await proc.communicate(text.encode())
                except OSError as e:
                    return "error", f"could not copy: {e}"
                return "ok", f"copied {len(text)} characters to the clipboard"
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
            self._last_look = answer
            return "ok", answer
        if tool == "type" and el is not None and el.options and action.get("text"):
            action = dict(action, tool="select")  # a dropdown: choose the option instead of typing
            tool = "select"
        if tool in ("type", "type_submit") and action.get("text") and self._last_ok is not None \
                and not _AGAIN.search(self._request) and \
                all(self._last_ok.get(k) == action.get(k) for k in ("tool", "element_id", "text")):
            return "error", "this exact text was already typed in the previous step; do not type it again"
        if tool == "click_point":
            verdict = self.guard.check({"tool": "vision_click", "text": self._last_look}, tree)
        else:
            verdict = self.guard.check(action, tree)
        if verdict.blocked:
            return "blocked", verdict.reason
        if tool == "quit_app":
            other = self._other_app(action, tree)
            if other and other[0] == "error":
                return other
            if other:
                verdict = Verdict(needs_confirmation=True, reason=other[1])
        if verdict.needs_confirmation:
            rect = await _safe(env.screen_rect(el)) if el is not None else None
            _emit(emit, {"type": "confirm_request", "reason": verdict.reason, "rect": rect})
            ok = await confirm(verdict.reason)
            _emit(emit, {"type": "confirm_result", "ok": ok})
            if not ok:
                return "cancelled", "user declined"

        _emit(emit, {"type": "state", "state": "acting"})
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
            _emit(emit, {"type": "action_result", "ok": False, "detail": str(e)})
            return "error", str(e)
        ok = getattr(r, "ok", True)
        detail = getattr(r, "detail", "")
        real = action.get("element_id")
        if shown_id is not None and real is not None and real != shown_id:
            # The model knows this element by its shown number (stable numbering); "clicked [14]"
            # for its [47] made it think something else was clicked.
            detail = detail.replace(f"[{real}]", f"[{shown_id}]")
        if ok and tool in ("scroll", "navigate", "back", "search", "switch_tab", "new_tab", "find", "open_app"):
            self._spots.clear()  # what sits at a position is different now
        if ok and tool in ("click", "double_click") and el is not None and el.bounds:
            self._spots.setdefault(_spot(tree, el), len(self._history_ref) + 1)
        if tool == "read" and ok:
            detail = self._read_chunk(detail)
        _emit(emit, {"type": "action_result", "ok": ok, "detail": detail[:300]})
        return ("ok" if ok else "error"), detail


# "done" is held only when the model is this sure it isn't. Measured at every step of the 41 eval
# tasks: 1 of 29 finished tasks held, 10 of 34 unfinished steps caught, the same anywhere from
# 0.01 to 0.1. At 0.5 it held 8 finished ones and made the model redo (and undo) one of them.
SURELY_NOT = 0.1

WHY_MAX = 320  # characters of reasoning before it is cut (normal: median 75, 95% under 230)
# What the line after a cut-short reasoning must start with. Asking again in words didn't work:
# the model kept explaining ("The user wants to close AI tabs... I will first check...") until the
# command failed with "I got confused".
_ACTION_WORDS = tuple(sorted(TOOLS))
_ACTION_START = re.compile(r"^\s*(%s)\b(?!:\s*$)" % "|".join(sorted(TOOLS, key=len, reverse=True)))


def screen_parts(text: str, top: int = 6) -> dict[str, int]:
    """Approximate tokens per top-level part of the screen, by role word only ("toolbar",
    "webpage", "tabs"...): no screen content, just where the size goes. Lines outside a part
    count as "other"."""
    sizes: dict[str, int] = {}
    part = "other"
    for ln in text.splitlines():
        if ln and not ln[0].isspace():
            m = re.match(r"^([a-z][a-z ]{1,20}?)(?: \"[^\n]*\")?:$", ln)
            part = m.group(1) if m else ("header" if ln.startswith(("Page:", "App:", "Tabs:", "Menus:", "Focused:")) else "other")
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
_SWITCHES = {"open_app", "navigate", "search", "create", "new_tab", "switch_tab", "back", "quit_app"}
PREREAD_AFTER_S = 0.06


READ_CHARS = 8000  # ~2000 tokens of page text per read

_NO_SCREEN_CHANGE_EXPECTED = {"look", "read", "copy", "hover", "answer", "ask_user", "done", "replace_selection", "quit_app", "open_app"}


_IDS = re.compile(r"\[\d+\]\s?")
_FOCUS = re.compile(r"\s?\(focused\)|\bfocused,?\s?|^Focused: .*$", re.M)


def _screen_key(text: str) -> int:
    """The screen, ignoring which element has focus (clicking moves focus without doing more)."""
    return hash(_FOCUS.sub("", text))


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
    gone = [ln for ln in b if ln not in sa and not ln.startswith(("Page:", "App:", "Tabs:", "---"))]
    new = [ln for ln in a if ln not in sb and not ln.startswith(("Page:", "App:", "Tabs:", "---"))]
    clip = lambda ln: ln if len(ln) <= 70 else ln[:67] + "…"
    parts = []
    if b[0:1] != a[0:1] and a[0:1] and a[0].startswith(("Page:", "App:")):
        parts.append(f"now on {clip(a[0])}")
    if gone:
        parts.append("gone: " + " / ".join(f'"{clip(x)}"' for x in gone[:limit]) + (f" (+{len(gone) - limit} more)" if len(gone) > limit else ""))
    if new:
        parts.append("new: " + " / ".join(f'"{clip(x)}"' for x in new[:limit]) + (f" (+{len(new) - limit} more)" if len(new) > limit else ""))
    return "; ".join(parts) if parts else "screen changed"


_STOP = {"the", "a", "an", "to", "and", "or", "of", "in", "on", "for", "with", "my", "me", "please", "can", "you",
         "could", "would", "it", "this", "that", "open", "click", "call", "message", "reply", "send", "email", "text",
         "number", "one", "is", "at", "from", "go", "i", "up", "new", "button", "all"}


_AGAIN = re.compile(r"\b(again|twice|times|repeat|resend|another)\b", re.I)
# The request asks for something more than once ("add two slides", "next three times", "like all of them").
_MANY = re.compile(r"\b(again|twice|thrice|times|repeat|resend|another|each|every|all|both|several|few|"
                   r"two|three|four|five|six|seven|eight|nine|ten|\d+)\b", re.I)
# Controls that are meant to be pressed repeatedly.
_STEPPER = re.compile(r"\b(next|previous|prev|back|forward|more|increase|decrease|increment|decrement|zoom|"
                      r"undo|redo|up|down|left|right|skip|refresh|reload|retry|try again|continue|ok|close|"
                      r"dismiss|expand|collapse|page \d+)\b|^\W{1,2}(\s|$)", re.I)


def _spot(tree, el) -> tuple:
    """Where an element is: the page (header line) plus its rounded position."""
    head = (tree.text().split("\n", 1)[0])[:120]
    x, y, w, h = el.bounds[:4]
    return head, round((x + w / 2) / 12), round((y + h / 2) / 12)


_WINDOWLESS = re.compile(r'^App: (.+?) \| Window: ""\n(?:.*\n)*?\(no window\)', re.M)


def _windowless_app(tree) -> str | None:
    m = _WINDOWLESS.match("\n".join(tree.text().split("\n")[:8]))
    return m.group(1) if m else None


# Fine to run many times: they move around or look without changing anything.
_REPEATABLE = {"scroll", "read", "key", "look", "find", "hover", "copy", "switch_tab"}


def _scroll_reversals(history: list[dict]) -> int:
    """How often the scrolling direction flipped among the latest consecutive scrolls."""
    dirs = []
    for h in reversed(history):
        a = h["action"]
        if a["tool"] != "scroll" or not h["result"].startswith("ok"):
            break
        dirs.append("up" if "up" in (a.get("text") or "").lower() else "down")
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


_MORE = re.compile(r"more (interactive )?elements (below|above|outside)")
_SEARCH_ROLES = {"searchfield", "searchbox"}


def _names(tree) -> list[str]:
    return [e.name for e in getattr(tree, "elements", {}).values() if e.name] + _unnumbered_lines(tree)


def _named(app: str, said: str) -> float:
    """How much of an app's name was said: "quit chrome" says half of "Google Chrome"."""
    w = re.findall(r"\w+", re.sub(r"['’]", "", said.lower()))
    heard = {*w, *(a + b for a, b in zip(w, w[1:]))}   # "what's app"
    name = re.findall(r"\w+", app.lower())
    return sum(x in heard for x in name) / len(name) if name else 0.0


def _field_with(tree, text: str):
    """The field that holds this typed text (fields show long text shortened with …)."""
    for e in getattr(tree, "elements", {}).values():
        v = _norm(e.value)
        core = v.strip("… ")
        if v and (text in v or ("…" in v and core and core in text)):
            return e
    return None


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
        if not t or "[" in t or t.startswith(("Page:", "App:", "Tabs:", "Menus:", "Focused:", "Media:", "---", "#")) \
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


def _looping(history: list[dict]) -> bool:
    """Same action twice on an unchanged screen, or three times in a row regardless."""
    # Refused repeats aren't counted: refusing already broke that loop (see _act).
    history = [h for h in history if not h.get("batched") and not h.get("result", "").startswith("repeat")]
    if len(history) < 2:
        return False
    key = _action_key
    a, b = history[-1], history[-2]
    if key(a) != key(b):
        return False
    if a["action"]["tool"] in ("scroll", "key"):
        return a.get("screen") == b.get("screen")
    if len(history) >= 3 and key(history[-3]) == key(a):
        return True
    return a.get("screen") == b.get("screen")


def _target_name(tree, element_id) -> str | None:
    if element_id is None or not hasattr(tree, "find"):
        return None
    el = tree.find(element_id)
    return el.name[:60] if el and el.name else None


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


def _write_trace(trace: dict) -> None:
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


def _is_submit_key(a: dict) -> bool:
    return a["tool"] == "key" and (a.get("text") or "").lower().replace(" ", "") in {
        "enter", "return", "meta+enter", "cmd+enter", "ctrl+enter"}


def _settle_kind(a: dict, tree) -> str:
    """How long to wait for the app after an action: typing barely changes anything,
    a button or link can load a whole new page."""
    tool = a.get("tool")
    if tool in ("type", "select", "scroll", "find", "read", "copy") or (tool == "key" and not _is_submit_key(a)):
        return "none"
    if tool in ("hover", "right_click"):
        return "light"
    if tool == "click" and _stays_on_screen(a, tree):
        return "light"
    return "full"


def _same_element(old_tree, new_tree, element_id: int) -> int | None:
    """The id of the same element in a fresh snapshot (matched by role, name and context)."""
    el = old_tree.find(element_id) if hasattr(old_tree, "find") else None
    if el is None:
        return None
    same = [e for e in new_tree.elements.values() if e.role == el.role and e.name == el.name]
    if len(same) > 1:
        same = [e for e in same if e.context == el.context]
    if len(same) > 1:
        same = [e for e in same if e.id == element_id] or same[:0]
    return same[0].id if len(same) == 1 else None
