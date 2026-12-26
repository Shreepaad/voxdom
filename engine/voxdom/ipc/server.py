"""`voxdom engine`: keeps every model loaded and serves the daemon and CLI.

See docs/PROTOCOL.md for the wire format.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import threading
import time
import traceback

from ..brain import dictation, prompt, sites
from ..brain.agent import Agent, _names
from ..brain.llm import DEFAULT_MODEL, LLM, MLXWorker
from ..brain.memory import Memory
from ..brain.soundalike import expected, surely_right
from ..brain.splash import SplashLLM
from ..browser.cdp import CDPError
from ..browser.extension import ExtensionHub
from ..browser.session import BrowserSession
from ..native.session import DaemonLink, NativeSession
from ..speech import ClauseChunker
from .framing import JSON, SOCKET_PATH, Conn

log = logging.getLogger("voxdom.engine")

YES = re.compile(r"\b(yes|yeah|yep|yup|sure thing|sure|ok|okay|do it|go ahead|go for it|that's right|confirm|send it|correct)\b", re.I)
NO = re.compile(r"\b(no|nope|cancel|stop|don't|not|wait|never mind)\b", re.I)
_CLI_MAY = {"ask", "confirm", "cancel"}   # `voxdom ask`; the rest is the app's to say
_FILLER = set("it that this them the a an to in on and just now please thanks thank you um uh oh well way yet do "
              "actually i said".split())
CONFIRM_S = 20.0
HELD_S = 120.0     # at most this long for a question the app holds back while you dictate
REWRITE_S = 3.0   # dictation waits this long for the model, which may be busy with a command
START_OVER = re.compile(r"^(start over|forget (about )?(that|this|everything|it all|it|all of (it|that))|new conversation|"
                        r"clear (the )?(context|memory))$")
NOTHING = re.compile(r"^(stop|cancel|((alright|all right|no|actually) )*(never ?mind|cancel that|stop it))$")
# "Remember that ...", or without "that" unless it goes on like a question or a reminder.
REMEMBER = re.compile(r"^(?:(?:hey|okay|ok|please|voxdom)[, ]+)*((?:can|could) you (?:please )?)?remember "
                      r"(?:that (?!time\b)|(?(1)(?!))(?!(?:that|this|these|it|me|to|when|what|how|where|who|"
                      r"which|why|if|last|the time)\b))(.{6,}?)(?(1)\??|(?<!\?))$", re.I)
_SECRET = re.compile(r"\b(password|passcode|passphrase|pin|cvv|cvc|(verification|security|login|one.time|\d.digit) code)s?\b", re.I)


def read_answer(text: str, reason: str) -> str:
    """What was said to "Should I <reason>?": "yes", "no", "unclear" (ask again), or "new": a
    different request ("no, send it to Omar instead"), which must never count as a yes."""
    words = lambda t: set(re.findall(r"[\w']+", t.lower().replace("\u2019", "'")))
    text = text.replace("\u2019", "'")
    no, yes = NO.search(text), YES.search(text)
    # Not the names after the colon ('click "Archive" for 3 items: "..."'): those are the page's words.
    # Nor the message itself: "yes, to Priya" isn't a yes to 'send "Hi Priya" to Omar'.
    asked = re.sub(r'^(send|run) ".*"', r"\1", reason, flags=re.S).split(': "')[0]
    more = words(NO.sub(" ", YES.sub(" ", text))) - _FILLER - words(asked)
    if more and (no or yes or len(more) > 1):
        return "new"
    return "no" if no else "yes" if yes and not more else "unclear"


class Engine:
    def __init__(self, model_id: str, speech: bool = True, vision: bool = True):
        self.model_id = model_id
        self.speech_enabled = speech
        self.vision_enabled = vision
        self.worker = MLXWorker.get()
        self.llm: LLM | None = None
        self.agent: Agent | None = None
        self.vision = None
        self.daemon: Conn | None = None
        self.link: DaemonLink | None = None
        self.clients: set[Conn] = set()
        self.browser: BrowserSession | None = None
        self.extensions = ExtensionHub()   # the browser extension, in your everyday browser
        self.task: asyncio.Task | None = None
        self._asker: Conn | None = None   # the client whose `ask` is running
        self.confirm_fut: asyncio.Future | None = None
        self.confirm_reason = ""
        self.answering = False              # the key is held to answer it
        self.confirm_timer: asyncio.TimerHandle | None = None
        self.confirm_held = False           # the app isn't showing it yet (you're dictating)
        self.ahead = None                   # the screen being read into the model early, and
        self.ahead_stop = threading.Event()   # what stops that when it's no longer needed
        self.told_old = False               # said once that the browser extension is an old one
        self.dictating = asyncio.Lock()     # one after the other, in the order they were said
        self.context: dict = {}             # the app in front when the key went down
        self.prefetch: asyncio.Task | None = None   # the screen, read while the key is held
        # speech output
        self.utterance = 0
        self.say_q: asyncio.Queue = asyncio.Queue()
        self.chunker = ClauseChunker()
        self.speaking_utt = 0
        self.ready = asyncio.Event()
        self.memory = Memory()          # recent commands: what was asked, done and said

    # ------------------------------------------------------------------ startup

    async def load(self) -> None:
        t0 = time.perf_counter()
        self.llm = await self._mlx(SplashLLM, self.model_id)
        self.agent = Agent(self.llm, worker=self.worker)
        await self.agent.warm()
        log.info("LLM %s ready in %.1fs", self.model_id, time.perf_counter() - t0)
        if self.vision_enabled:
            from ..vision.vlm import Vision
            self.vision = Vision(self.worker)  # loads lazily on first use
        self.ready.set()

    def _mlx(self, fn, *a, **kw):
        return asyncio.wrap_future(self.worker.submit(fn, *a, **kw))

    # ------------------------------------------------------------------ connections

    async def serve(self) -> None:
        SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(SOCKET_PATH.parent, 0o700)   # logs, notes and the socket are the user's alone
        if SOCKET_PATH.exists():
            SOCKET_PATH.unlink()
        server = await asyncio.start_unix_server(self._handle, path=str(SOCKET_PATH))
        os.chmod(SOCKET_PATH, 0o600)
        try:
            await self.extensions.start()
        except OSError as e:
            log.warning("the browser extension can't connect: %s", e)
        asyncio.ensure_future(self.extensions.look_for_old())
        asyncio.ensure_future(self._speaker())
        log.info("listening on %s", SOCKET_PATH)
        async with server:
            await server.serve_forever()

    async def _handle(self, reader, writer) -> None:
        conn = Conn(reader, writer)
        role = "cli"
        try:
            ftype, payload = await conn.recv()
            hello = json.loads(payload) if ftype == JSON else {}
            role = hello.get("role", "cli")
            await self.ready.wait()
            await conn.send({"type": "hello_ok", "model": self.model_id, "speech": self.speech_enabled})
            if role == "daemon":
                if self.daemon is not None:
                    await self.daemon.close()
                self.daemon, self.link = conn, DaemonLink(conn)
                log.info("daemon connected")
            else:
                self.clients.add(conn)
            while True:
                ftype, payload = await conn.recv()
                if ftype == JSON:
                    await self._on_message(conn, role, json.loads(payload))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if role == "daemon" and self.daemon is conn:
                if self.link:
                    self.link.fail_all()
                self.daemon, self.link = None, None
                log.info("daemon disconnected")
            self.clients.discard(conn)
            await conn.close()

    async def _on_message(self, conn: Conn, role: str, msg: dict) -> None:
        t = msg.get("type")
        if role != "daemon" and t not in _CLI_MAY:
            log.warning("ignored %r from a client that isn't the app", str(t)[:20])
            return
        if t == "reply" and self.link:
            self.link.on_reply(msg)
        elif t == "ptt_down":
            await self._ptt_down(msg.get("context") or {})
        elif t == "ptt_up":
            asyncio.ensure_future(self._ptt_up(msg))
        elif t == "dictation":
            asyncio.ensure_future(self._dictate(msg.get("text") or ""))
        elif t == "text_command":
            await self._text_command(msg.get("text") or "", msg.get("context") or {})
        elif t == "cancel":
            await self._cancel()
        elif t == "confirm" and (role == "daemon" or conn is self._asker):   # not a yes to what someone else asked
            self._resolve_confirm(bool(msg.get("ok")))
        elif t == "confirm_shown":
            self._confirm_shown(bool(msg.get("shown")))
        elif t == "inspector":
            self.agent.inspect = bool(msg.get("on"))
        elif t == "ask":
            if self.task and not self.task.done():
                await conn.send({"type": "error", "message": "busy"})
                return
            self._asker = conn
            self.task = asyncio.ensure_future(self._ask(conn, msg))

    async def broadcast(self, event: dict, cli: Conn | None = None) -> None:
        # What the inspector shows is the whole screen: for the app's own window only.
        others = () if str(event.get("type", "")).startswith("inspect_") else self.clients
        targets = [c for c in [self.daemon, *others] if c is not None]
        await asyncio.gather(*(c.send(event) for c in targets), return_exceptions=True)

    # ------------------------------------------------------------------ environments

    async def _browser(self) -> BrowserSession | None:
        if self.browser is not None:
            try:
                await self.browser.refresh_page()
                self.browser.hung.clear()   # kept from command to command: a frame may answer again
                return self.browser
            except Exception:  # noqa: BLE001
                self.browser = None
        try:
            self.browser = await BrowserSession.connect()
            await self.browser.refresh_page()
            return self.browser
        except (CDPError, OSError):
            return None

    async def _is_debug_chrome(self, context: dict) -> bool:
        if context.get("chrome_debug"):
            return True
        if not context.get("bundle", "").startswith("com.google.Chrome") or not context.get("pid"):
            return False
        b = await self._browser()
        return b is not None and await b.browser_pid() == context["pid"]

    async def _env(self, context: dict, target: str = "auto"):
        if target == "browser" or (target == "auto" and await self._is_debug_chrome(context)):
            b = await self._browser()
            if b is not None:
                return b
        if self.link is not None and target != "browser":
            return NativeSession(self.link, context.get("pid"), hub=self.extensions)
        b = await self._browser()
        if b is not None:
            return b
        raise RuntimeError("no environment: start the daemon (macOS apps) or scripts/chrome-debug.sh (browser)")

    # ------------------------------------------------------------------ push-to-talk

    async def _ptt_down(self, context: dict) -> None:
        await self._stop_speaking()
        self._stop_ahead()
        if self.confirm_fut is None and self.task and not self.task.done():
            # Barge-in: a new request replaces the running one.
            await self._cancel()
        await self.broadcast({"type": "state", "state": "listening"})
        self.context, self.prefetch = context, None
        self.answering = self.confirm_fut is not None
        if self.confirm_fut is None:
            self.prefetch = asyncio.ensure_future(self._prefetch(context))

    async def _answer(self, text: str) -> bool:
        """Use what was said as the answer to a pending "Should I ...?". False: it's a new request."""
        self.answering = False
        if self.confirm_fut is None:
            return False
        said = read_answer(text, self.confirm_reason)
        if said == "new":
            await self._cancel()
            return False
        if said == "unclear":   # nothing heard, or a stray word: keep the question up
            await self.broadcast({"type": "confirm_request", "reason": self.confirm_reason, "rect": None})
        else:
            self._resolve_confirm(said == "yes")
        return True

    async def _text_command(self, text: str, context: dict) -> None:
        """A typed command (menu bar › Type a Command…): same path as a spoken one."""
        text = text.strip()
        if not text:
            return
        await self._stop_speaking()
        await self.broadcast({"type": "transcript", "text": text, "ms": 0, "reused_live": False, "typed": True})
        if await self._answer(text):
            return
        if self.task and not self.task.done():
            await self._cancel()
        self._stop_ahead()
        self.prefetch = asyncio.ensure_future(self._prefetch(context))
        self._asker = None
        self.task = asyncio.ensure_future(self._run(text, self.prefetch, None, auto_confirm=False))

    async def _prefetch(self, context: dict):
        env = await self._env(context)
        tree = await env.snapshot()
        # While the user is still talking, read the screen into the model's cache. The selected text
        # can take a second to get and there mostly is none: only if there is, it's read again with it.
        needed = lambda: self.prefetch is asyncio.current_task()
        if needed():
            self._read_ahead(tree)
            await self._send_names(tree)
        selection = ""
        try:
            selection = await asyncio.wait_for(env.read_selection(), 1.0)
        except Exception:  # noqa: BLE001
            pass
        if selection and needed():
            self._read_ahead(tree, selection)
        return env, tree, selection

    async def _send_names(self, tree) -> None:
        """Names on screen, for the speech recognizer. Only to the app, and never logged."""
        try:
            if self.daemon is not None:
                await self.daemon.send({"type": "names", "names": expected(_names(tree), prompt.APPS, sites.SEARCH)})
        except Exception:  # noqa: BLE001
            pass   # it's heard as before, without them

    def _read_ahead(self, tree, selection: str | None = None) -> None:
        if self.llm is None:
            return
        self._stop_ahead()
        self.ahead_stop = threading.Event()
        msgs = prompt.build(self.llm.SENTINEL, tree.text(), [], selection, memory=self.memory.text(),
                            notes=self.agent.notes.text())
        self.ahead = self.worker.submit(self.llm.prefill_screen, msgs, checkpoint_before=prompt.checkpoints,
                                        stop=self.ahead_stop)

    def _stop_ahead(self) -> None:
        """It's no longer needed: the model shouldn't be busy with it when the next command comes."""
        self.ahead_stop.set()
        if self.ahead is not None:
            self.ahead.cancel()   # still queued
            self.ahead = None

    async def _ptt_up(self, msg: dict) -> None:
        """What was said, transcribed by the daemon: answer a pending confirmation, or run it."""
        text, stt_ms = msg.get("text") or "", round(float(msg.get("stt_ms") or 0))
        await self.broadcast({"type": "transcript", "text": text, "ms": stt_ms,
                              "reused_live": bool(msg.get("reused_live"))})
        if await self._answer(text):
            return
        text, doubtful = self._first_heard(text, msg.get("heard"))
        if not text:
            self._stop_ahead()
            self.prefetch = None
            await self.broadcast({"type": "state", "state": "idle"})
            return
        self.speech_meta = {"mic_start_ms": msg.get("mic_start_ms"), "stt_ms": stt_ms,
                            "audio_s": float(msg.get("audio_s") or 0)}
        self._asker = None
        self.task = asyncio.ensure_future(self._run(text, self.prefetch, None, auto_confirm=False, context=self.context,
                                                    doubtful=doubtful))

    @staticmethod
    def _first_heard(text: str, heard) -> tuple[str, list[tuple[str, str]]]:
        """The app changed words to names on screen: what it heard first, and the changes that may be the wrong person.
        So the request that is remembered and saved has no name from the screen."""
        try:
            return surely_right(heard["text"], [(str(w), str(n)) for w, n in heard["changes"]], prompt.APPS, sites.SEARCH)
        except (TypeError, KeyError, ValueError, AttributeError):
            return text, []   # nothing was changed, or an older app

    async def _dictate(self, said: str) -> None:
        """Dictation (Shift + the talk key): write what was said where the cursor is. Never logged.
        A running command or a question waiting for a yes goes on; `dictated` is always sent."""
        async with self.dictating:
            text = dictation.tidy(said)
            if text and dictation.corrected(text) and self.llm is not None:
                try:
                    out, _ = await asyncio.wait_for(self._mlx(
                        self.llm.stream, dictation.question(text), max_tokens=60 + len(text) // 2), REWRITE_S)
                    if dictation.kept_to(text, out):
                        text = out.strip()
                except Exception:  # noqa: BLE001
                    pass   # busy or failed: what was said, as it was said
            r = {"ok": False, "detail": "Couldn't write it here" if text else "Didn't hear anything"}
            if text and self.link is not None:
                try:
                    r = await self.link.request("insert_text", text=text, timeout=5.0)
                except (asyncio.TimeoutError, OSError):
                    pass
        await self.broadcast({"type": "dictated", "ok": bool(r.get("ok")), "text": text, "detail": r.get("detail") or ""})

    # ------------------------------------------------------------------ running the agent

    async def _ask(self, conn: Conn, msg: dict) -> None:
        context = {}
        target = msg.get("target", "auto")
        if msg.get("app") and self.link is not None:
            r = await self.link.request("activate_app", name=msg["app"], timeout=5.0)
            context = {"pid": r.get("pid")}
            target = "native"
            await asyncio.sleep(0.4)
        elif target == "auto":
            context = {"chrome_debug": self.link is None}
            if self.link is not None:
                try:
                    r = await self.link.request("frontmost", timeout=2.0)
                    context = r.get("context", {})
                except Exception:  # noqa: BLE001
                    pass
        await self._run(msg["request"], None, conn, auto_confirm=bool(msg.get("auto_confirm")),
                        context=context, target=target)

    async def _run(self, request: str, prefetch: asyncio.Task | None, cli: Conn | None,
                   auto_confirm: bool, context: dict | None = None, target: str = "auto", doubtful: list = ()) -> None:
        assert self.agent is not None
        try:
            if prefetch is not None:
                env, tree, selection = await asyncio.wait_for(prefetch, 5.0)
            else:
                env = await self._env(context or {}, target)
                tree, selection = None, ""
                try:
                    selection = await asyncio.wait_for(env.read_selection(), 1.0)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            why = str(e) or "I can't see the screen"   # a timeout has no text
            await self.broadcast({"type": "error", "message": why})
            await self._say(f"Sorry, {why}." if len(why) < 80 else "Sorry, I can't see the screen.")
            await self.broadcast({"type": "state", "state": "idle"})
            return

        spoke = {"any": False}
        memory = self.memory.text()
        last = self.memory.last
        answering = last is not None and last["status"] == "ask_user" and time.time() - last["t"] < 90
        self.agent.last_did = ""

        async def emit(event: dict):
            if event["type"] == "speech_delta":
                spoke["any"] = True
                for piece in self.chunker.feed(event["text"]):
                    await self.say_q.put(piece)
            elif event["type"] == "speech_end":
                for piece in self.chunker.flush():
                    await self.say_q.put(piece)
            await self.broadcast(event)

        async def confirm(reason: str) -> bool:
            if auto_confirm:
                return True
            loop = asyncio.get_running_loop()
            fut = self.confirm_fut = loop.create_future()
            self.confirm_reason = reason
            await self.broadcast({"type": "state", "state": "confirm"})
            await self._say(f"Should I {reason}?")
            if not self.confirm_held:
                self._confirm_within(CONFIRM_S)
            try:
                return await fut
            finally:
                self.confirm_timer.cancel()
                self.confirm_fut, self.answering, self.confirm_held = None, False, False

        async def look(question: str, env_) -> str:
            if self.vision is None:
                raise RuntimeError("vision disabled")
            return await self.vision.look(question, env_)

        from ..brain.fastpath import normalize
        try:
            dropped = answering and NOTHING.match(t := normalize(request)) and t not in ("stop", "cancel")
            if (not answering or dropped or START_OVER.match(normalize(request))) and await self._conversational(request):
                if dropped:   # so the next request isn't taken for the answer
                    self.memory.remember(request, "cancelled", "", "")
                self._stop_ahead()
                return
            if not answering and not doubtful and await self._instant(request, env, tree, cli):
                self._stop_ahead()
                return
            result = await self.agent.run(request, env, emit=emit, confirm=confirm, look=look,
                                          first_tree=tree, selection=selection or None, memory=memory,
                                          meta=self.__dict__.pop("speech_meta", None), doubtful=doubtful)
            self.memory.remember(request, result.status, result.did, result.speech)
            if answering and result.status == "done":
                asyncio.ensure_future(self._learn(last, request))
            failed = result.status in ("error", "stuck", "cancelled", "max_steps")
            if result.speech and (failed or not spoke["any"]):
                await self._say(result.speech)
        except asyncio.CancelledError:
            self.memory.remember(request, "cancelled", self.agent.last_did, "")
            await self.broadcast({"type": "agent_done", "status": "cancelled", "speech": ""})
        except Exception as e:  # noqa: BLE001
            # Where it failed, not the message: that can quote the screen.
            log.error("agent failed: %s\n%s", type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
            await self.broadcast({"type": "error", "message": str(e) or type(e).__name__})
        finally:
            await self.broadcast({"type": "state", "state": "idle"})
            await self._mention_old_extension()

    async def _mention_old_extension(self) -> None:
        """Once, after a command: the browser still runs the extension it loaded long ago. One that
        still works waits for a command that went well; one that can't connect any more doesn't."""
        lost = self.extensions.too_old
        name = lost or next((b.name for b in self.extensions.browsers if b.outdated), None)
        when = ("done", "answer", "error", "stuck", "max_steps") if lost else ("done", "answer")
        if not name or self.told_old or not self.memory.last or self.memory.last["status"] not in when:
            return
        self.told_old = True
        page = "brave://extensions" if "brave" in name.lower() else "chrome://extensions"
        tip = (f"By the way, the Voxdom extension in {name} is an older version"
               + (" and no longer works" if lost else "") + f". To update it, open {page} and press its reload button.")
        if self.speech_enabled:
            await self._say(tip)
        else:
            await self.broadcast({"type": "error", "message": tip})

    async def _learn(self, asked: dict, answer: str) -> None:
        """You answered its question and it worked: keep the answer if it will hold next time too."""
        said = asked["said"] or ""
        if len(answer) > 80 or read_answer(answer, "") in ("yes", "no") or _SECRET.search(f'{asked["request"]} {said} {answer}'):
            return
        try:
            lasts = await self._mlx(self.llm.yes, prompt.lasting(asked["request"], said, answer))
        except Exception as e:  # noqa: BLE001
            log.warning("couldn't judge an answer: %s", type(e).__name__)
            return
        if lasts > 0.5:
            self.agent.notes.add(f'for "{asked["request"][:80]}" the user said: "{answer}"')

    async def _cancel(self) -> None:
        if self.agent:
            self.agent.cancel()
        self._stop_ahead()
        self.prefetch = None
        if self.task and not self.task.done():
            self.task.cancel()
            # Let it finish unwinding so it is in the memory before the next command reads it.
            await asyncio.wait({self.task}, timeout=1.0)
        self._resolve_confirm(False)
        await self._stop_speaking()

    def _resolve_confirm(self, ok: bool) -> None:
        if self.confirm_fut is not None and not self.confirm_fut.done():
            self.confirm_fut.set_result(ok)

    def _confirm_within(self, seconds: float) -> None:
        """How long the question stays up from now."""
        if self.confirm_timer is not None:
            self.confirm_timer.cancel()
        self.confirm_timer = asyncio.get_running_loop().call_later(seconds, self._confirm_expired)

    def _confirm_expired(self) -> None:
        if self.answering:   # you're answering right now
            self._confirm_within(CONFIRM_S)
        else:
            self._resolve_confirm(False)

    def _confirm_shown(self, shown: bool) -> None:
        """The app holds a question back while you dictate: its time starts when you can see it."""
        if self.confirm_fut is None or shown != self.confirm_held:
            return
        self.confirm_held = not shown
        self._confirm_within(CONFIRM_S if shown else HELD_S)

    HELP = ("I can open apps and websites, search sites like YouTube or Spotify, click, type and fill in forms, "
            "read and summarize pages, answer questions about the screen, send messages after you confirm, "
            "rewrite selected text, and remember what we just did, so you can say things like send that to Omar.")

    async def _conversational(self, request: str) -> bool:
        """Requests about the conversation itself, answered without the model."""
        from ..brain.fastpath import normalize
        t = normalize(request)
        say = None
        if NOTHING.match(t):   # what was running has been stopped already
            return True
        if re.match(r"^(help|what can you do|what are you able to do|what can i (say|ask you)|what do you do)$", t):
            say = self.HELP
        elif re.match(r"^(repeat that|say that again|what did you (just )?say|come again|repeat)$", t):
            last = next((m for m in reversed(self.memory.items) if (m["said"] or "").strip()), None)
            say = last["said"] if last else "I haven't said anything yet."
        elif START_OVER.match(t):
            self.memory = Memory()
            say = "Okay, starting fresh."
        elif m := REMEMBER.match(request.strip()):
            if _SECRET.search(m.group(2)):
                say = "I don't keep passwords or codes."
            else:
                self.agent.notes.add(m.group(2))
                say = "Okay, I'll remember that."
        elif re.match(r"^what do you (remember|know)( about me)?$", t):
            say = "; ".join(self.agent.notes.items) or "Nothing yet. Say remember that, and then the fact."
        elif m := re.match(r"^forget (?:that |about |what i said about )(.{2,})$", t):
            gone = self.agent.notes.forget(m.group(1))
            if gone:
                say = f"Forgotten: {'; '.join(gone)}."
            elif not t.startswith("forget that "):   # "forget that, open Safari" is a new request
                say = "I had nothing saved about that."
        if say is None:
            return False
        await self.broadcast({"type": "agent_done", "status": "answer", "speech": say})
        await self._say(say)
        return True

    async def _instant(self, request: str, env, tree, cli) -> bool:
        """Run an instant command (no model call). False = not one, use the agent."""
        from ..brain.agent import _write_trace
        from ..brain.fastpath import match
        a = match(request)
        if a is None:
            return False
        native = isinstance(env, NativeSession)
        if a["tool"] == "new_tab" and native:
            a = {"tool": "key", "element_id": None, "text": "Meta+T"}
        if not native and a["tool"] == "key" and a["text"] in ("Meta+]", "Meta+=", "Meta+-", "Meta+W", "Ctrl+Tab",
                                                              "Ctrl+Shift+Tab", "Meta+Shift+T", "Meta+M"):
            return False  # browser-level shortcuts don't reach the page over CDP
        if not self.agent:
            return False
        try:
            verdict = self.agent.guard.check(a, tree)
            if verdict.needs_confirmation or verdict.blocked:
                return False
            if a["tool"] == "quit_app":   # the agent refuses the wrong app, or asks
                self.agent._request = self.agent._request_words = request
                if self.agent._other_app(a, tree or await env.snapshot()):
                    return False
        except Exception as e:  # noqa: BLE001
            log.warning("instant command not checked (%s), using the agent", type(e).__name__)
            return False
        t0 = time.perf_counter()
        await self.broadcast({"type": "action_planned", "action": a, "step": 1, "target": None})
        try:
            r = await env.execute(a)
            ok = bool(getattr(r, "ok", False))
            detail = getattr(r, "detail", "")
        except Exception as e:  # noqa: BLE001
            ok, detail = False, str(e)
        ms = (time.perf_counter() - t0) * 1000
        _write_trace({"request": request, "t0": time.time(), "instant": True, "action": a,
                      "status": "done" if ok else "error", "detail": "" if len(detail) > 200 else detail, "total_ms": round(ms, 1), "steps": []})
        if not ok:
            log.info("instant command failed (%s), using the agent", a["tool"])
            return False
        self.memory.remember(request, "done", f'{a["tool"]} "{a.get("text") or ""}"'.replace(' ""', ""), "")
        await self.broadcast({"type": "agent_done", "status": "done", "speech": "", "instant_ms": round(ms, 1)})
        return True

    # ------------------------------------------------------------------ speech output

    async def _say(self, text: str) -> None:
        for piece in self.chunker.feed(text + " ") + self.chunker.flush():
            await self.say_q.put(piece)

    async def _stop_speaking(self) -> None:
        while not self.say_q.empty():
            self.say_q.get_nowait()
        self.chunker = ClauseChunker()
        if self.speaking_utt:
            await self.broadcast({"type": "audio_stop", "utterance": self.speaking_utt})
            self.speaking_utt = 0

    async def _speaker(self) -> None:
        """Send queued phrases to the daemon, which speaks them in order."""
        while True:
            text = await self.say_q.get()
            if self.daemon is None or not self.speech_enabled:
                continue
            self.utterance += 1
            self.speaking_utt = self.utterance
            await self.daemon.send({"type": "say", "utterance": self.utterance, "text": text})


async def cmd_engine(args) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    eng = Engine(args.model or DEFAULT_MODEL, speech=not args.no_speech, vision=not getattr(args, "no_vision", False))
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    serve = asyncio.ensure_future(eng.serve())

    async def watch_parent():
        # Started by the app: exit when the app goes away (we get re-parented).
        parent = int(os.environ.get("VOXDOM_PARENT_PID", "0"))
        if not parent:
            return
        while os.getppid() == parent:
            await asyncio.sleep(1)
        log.info("parent app exited; stopping")
        stop.set()

    watcher = asyncio.ensure_future(watch_parent())
    loading = asyncio.ensure_future(eng.load())
    stopping = asyncio.ensure_future(stop.wait())
    await asyncio.wait({loading, stopping}, return_when=asyncio.FIRST_COMPLETED)
    if stop.is_set():
        log.info("stopped during load")
        if SOCKET_PATH.exists():
            SOCKET_PATH.unlink()
        os._exit(0)  # model loading runs on a worker thread that can't be interrupted
    if e := loading.exception():
        log.error("couldn't load the model: %s: %s", type(e).__name__, e)
        if SOCKET_PATH.exists():
            SOCKET_PATH.unlink()
        os._exit(1)
    log.info("engine ready")
    await stop.wait()
    watcher.cancel()
    serve.cancel()
    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()
    return 0
