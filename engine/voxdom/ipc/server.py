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
import time

import numpy as np

from ..brain.agent import Agent
from ..brain.llm import DEFAULT_MODEL, LLM, MLXWorker
from ..brain.memory import Memory
from ..browser.cdp import CDPError
from ..browser.extension import ExtensionHub
from ..browser.session import BrowserSession
from ..native.session import DaemonLink, NativeSession
from ..speech.tts import ClauseChunker
from .framing import AUDIO_IN, JSON, SOCKET_PATH, Conn

log = logging.getLogger("voxdom.engine")

YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|do it|go ahead|confirm|send it|correct)\b", re.I)
NO = re.compile(r"\b(no|nope|cancel|stop|don't|do not|wait)\b", re.I)


LIVE_INTERVAL = 0.3  # live transcription is ~60 ms, so refresh often


def _only_silence_after(pcm: np.ndarray, start: int) -> bool:
    """True if nothing but silence was recorded after sample `start` (so a live transcript is final)."""
    tail = pcm[start:]
    if tail.size < 1600:  # < 0.1 s of new audio
        return True
    speech = pcm[:start]
    rms = lambda x: float(np.sqrt(np.mean(np.square(x)))) if x.size else 0.0
    # Loudest 50 ms window in the tail, compared with the speech level.
    win = 800
    frames = tail[: tail.size // win * win].reshape(-1, win) if tail.size >= win else tail.reshape(1, -1)
    peak = float(np.sqrt(np.mean(np.square(frames), axis=1)).max())
    return peak < max(0.012, 0.2 * rms(speech))



class Engine:
    def __init__(self, model_id: str, speech: bool = True, vision: bool = True):
        self.model_id = model_id
        self.speech_enabled = speech
        self.vision_enabled = vision
        self.worker = MLXWorker.get()
        self.llm: LLM | None = None
        self.agent: Agent | None = None
        self.stt = None
        self.tts = None
        self.vision = None
        self.daemon: Conn | None = None
        self.link: DaemonLink | None = None
        self.clients: set[Conn] = set()
        self.browser: BrowserSession | None = None
        self.extensions = ExtensionHub()   # the browser extension, in your everyday browser
        self.task: asyncio.Task | None = None
        self.confirm_fut: asyncio.Future | None = None
        # push-to-talk state
        self.audio = bytearray()
        self.live_task: asyncio.Task | None = None
        self.spec_task: asyncio.Future | None = None
        self.partial: tuple[int, str] | None = None  # (bytes transcribed, text)
        self.prefetch: asyncio.Task | None = None
        # speech output
        self.utterance = 0
        self.say_q: asyncio.Queue = asyncio.Queue()
        self.chunker = ClauseChunker()
        self.speaking_utt = 0
        self.ready = asyncio.Event()
        # Follow-up: when the agent asked a question, the next utterance answers it.
        self.memory = Memory()          # recent commands: what was asked, done and said

    # ------------------------------------------------------------------ startup

    async def load(self) -> None:
        t0 = time.perf_counter()
        self.llm = await self._mlx(LLM, self.model_id)
        self.agent = Agent(self.llm, worker=self.worker)
        await self.agent.warm()
        log.info("LLM %s ready in %.1fs", self.model_id, time.perf_counter() - t0)
        if self.speech_enabled:
            if os.environ.get("VOXDOM_STT_ENGINE") == "mlx":
                # Old path: Parakeet on the GPU here. By default the daemon transcribes on the
                # Neural Engine and sends the text, so the GPU is left to the model.
                from ..speech.stt import STT
                self.stt = STT()
                await self._mlx(self.stt.warm)
            if os.environ.get("VOXDOM_TTS_ENGINE") == "mlx":
                # Old path: Kokoro on the GPU here. By default the daemon speaks on the Neural
                # Engine: the engine sends it each phrase as text.
                from ..speech.tts import TTS
                self.tts = await self._mlx(TTS)
                await self._mlx(self.tts.warm)
            log.info("speech ready")
        if self.vision_enabled:
            from ..vision.vlm import Vision
            self.vision = Vision(self.worker)  # loads lazily on first use
        self.ready.set()

    def _mlx(self, fn, *a, **kw):
        return asyncio.wrap_future(self.worker.submit(fn, *a, **kw))

    # ------------------------------------------------------------------ connections

    async def serve(self) -> None:
        SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
        if SOCKET_PATH.exists():
            SOCKET_PATH.unlink()
        server = await asyncio.start_unix_server(self._handle, path=str(SOCKET_PATH))
        os.chmod(SOCKET_PATH, 0o600)
        try:
            await self.extensions.start()
        except OSError as e:
            log.warning("browser extension port unavailable: %s", e)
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
                if ftype == AUDIO_IN:
                    self.audio.extend(payload)
                elif ftype == JSON:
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
        if t == "reply" and self.link:
            self.link.on_reply(msg)
        elif t == "ptt_down":
            await self._ptt_down(msg.get("context") or {})
        elif t == "ptt_up":
            asyncio.ensure_future(self._ptt_up(msg.get("mic_start_ms"), msg))
        elif t == "text_command":
            await self._text_command(msg.get("text") or "", msg.get("context") or {})
        elif t == "cancel":
            await self._cancel()
        elif t == "confirm":
            self._resolve_confirm(bool(msg.get("ok")))
        elif t == "inspector":
            self.agent.inspect = bool(msg.get("on"))
        elif t == "ask":
            if self.task and not self.task.done():
                await conn.send({"type": "error", "message": "busy"})
                return
            self.task = asyncio.ensure_future(self._ask(conn, msg))

    async def broadcast(self, event: dict, cli: Conn | None = None) -> None:
        targets = [c for c in [self.daemon, *self.clients] if c is not None]
        await asyncio.gather(*(c.send(event) for c in targets), return_exceptions=True)

    # ------------------------------------------------------------------ environments

    async def _browser(self) -> BrowserSession | None:
        if self.browser is not None:
            try:
                await self.browser.refresh_page()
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
        self.audio = bytearray()
        self.partial = None
        if self.live_task:
            self.live_task.cancel()
        if self.stt is not None:
            self.live_task = asyncio.ensure_future(self._live_transcribe())
        await self._stop_speaking()
        if self.confirm_fut is None and self.task and not self.task.done():
            # Barge-in: a new request replaces the running one.
            await self._cancel()
        await self.broadcast({"type": "state", "state": "listening"})
        if self.confirm_fut is None:
            self.prefetch = asyncio.ensure_future(self._prefetch(context))

    async def _text_command(self, text: str, context: dict) -> None:
        """A typed command (menu bar › Type a Command…): same path as a spoken one."""
        text = text.strip()
        if not text:
            return
        await self._stop_speaking()
        await self.broadcast({"type": "transcript", "text": text, "ms": 0, "reused_live": False, "typed": True})
        if self.confirm_fut is not None:
            self._resolve_confirm(bool(YES.search(text)) and not NO.search(text))
            return
        if self.task and not self.task.done():
            await self._cancel()
        self.prefetch = asyncio.ensure_future(self._prefetch(context))
        self.task = asyncio.ensure_future(self._run(text, self.prefetch, None, auto_confirm=False))

    async def _live_transcribe(self) -> None:
        """While the key is held, re-transcribe the audio so far and stream it to the HUD."""
        from ..speech.stt import pcm16_to_float
        last = 0
        try:
            while True:
                await asyncio.sleep(LIVE_INTERVAL)
                n = len(self.audio)
                if n < 16000 * 2 * 0.6 or n - last < 16000 * 2 * 0.25:
                    continue  # need 0.6 s of audio, and 0.25 s more than last time
                last = n
                text = await self._mlx(self.stt.transcribe, pcm16_to_float(bytes(self.audio[:n])))
                self.partial = (n, text)
                if text:
                    await self.broadcast({"type": "partial_transcript", "text": text})
        except asyncio.CancelledError:
            pass

    async def _prefetch(self, context: dict):
        env = await self._env(context)
        tree = await env.snapshot()
        selection = ""
        try:
            selection = await asyncio.wait_for(env.read_selection(), 1.0)
        except Exception:  # noqa: BLE001
            pass
        if self.llm is not None:
            # While the user is still talking, read the screen into the model's cache.
            from ..brain import prompt
            msgs = prompt.build(self.llm.SENTINEL, tree.text(), [], selection or None, memory=self._memory_text())
            self.spec_task = asyncio.ensure_future(self._mlx(self.llm.prefill_screen, msgs, checkpoint_before=prompt.checkpoints))
        return env, tree, selection

    async def _ptt_up(self, mic_start_ms: float | None = None, msg: dict | None = None) -> None:
        audio = bytes(self.audio)
        self.audio = bytearray()
        if msg and "text" in msg:
            # Transcribed by the daemon on the Neural Engine.
            if self.live_task:
                self.live_task.cancel()
                self.live_task = None
            await self._heard(msg.get("text") or "", float(msg.get("stt_ms") or 0), bool(msg.get("reused_live")),
                              mic_start_ms, float(msg.get("audio_s") or 0))
            return
        if self.stt is None:
            await self.broadcast({"type": "error", "message": "speech is disabled"})
            return
        await self.broadcast({"type": "state", "state": "transcribing"})
        from ..speech.stt import pcm16_to_float
        t0 = time.perf_counter()
        if self.live_task:
            # A live pass already queued on the MLX thread would delay the final one anyway:
            # let it finish, then see if it covered everything.
            live, self.live_task = self.live_task, None
            live.cancel()
            await asyncio.gather(live, return_exceptions=True)
        pcm = pcm16_to_float(audio)
        reused = False
        if self.partial and _only_silence_after(pcm, self.partial[0] // 2):
            text, reused = self.partial[1], True
        else:
            # Ahead of the screen read-ahead started at key-down (it can take seconds).
            text = await asyncio.wrap_future(self.worker.submit_urgent(self.stt.transcribe, pcm))
        stt_ms = (time.perf_counter() - t0) * 1000
        await self._heard(text, stt_ms, reused, mic_start_ms, round(len(pcm) / 16000, 2))

    async def _heard(self, text: str, stt_ms: float, reused: bool, mic_start_ms, audio_s: float) -> None:
        """A finished transcript: answer a pending confirmation, or run it as a command."""
        await self.broadcast({"type": "transcript", "text": text, "ms": round(stt_ms), "reused_live": reused})
        if self.confirm_fut is not None:
            ok = bool(YES.search(text)) and not NO.search(text)
            self._resolve_confirm(ok)
            return
        if not text:
            await self.broadcast({"type": "state", "state": "idle"})
            return
        self.speech_meta = {"mic_start_ms": mic_start_ms, "stt_ms": round(stt_ms), "audio_s": audio_s}
        self.task = asyncio.ensure_future(self._run(text, self.prefetch, None, auto_confirm=False))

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
                   auto_confirm: bool, context: dict | None = None, target: str = "auto") -> None:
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
            await self.broadcast({"type": "error", "message": str(e)})
            await self._say(f"Sorry, {e}." if len(str(e)) < 80 else "Sorry, I can't see the screen.")
            await self.broadcast({"type": "state", "state": "idle"})
            return

        spoke = {"any": False}
        memory = self._memory_text()
        last = self.memory.last
        answering = last is not None and last["status"] == "ask_user" and time.time() - last["t"] < 90
        if not answering and await self._conversational(request):
            return
        if not answering and await self._instant(request, env, tree, cli):
            return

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
            self.confirm_fut = loop.create_future()
            await self.broadcast({"type": "state", "state": "confirm"})
            await self._say(f"Should I {reason}?")
            try:
                return await asyncio.wait_for(self.confirm_fut, 20.0)
            except asyncio.TimeoutError:
                return False
            finally:
                self.confirm_fut = None

        async def look(question: str, env_) -> str:
            if self.vision is None:
                raise RuntimeError("vision disabled")
            return await self.vision.look(question, env_)

        try:
            result = await self.agent.run(request, env, emit=emit, confirm=confirm, look=look,
                                          first_tree=tree, selection=selection or None, memory=memory,
                                          meta=self.__dict__.pop("speech_meta", None))
            self._remember(request, result.status, result.did, result.speech)
            failed = result.status in ("error", "stuck", "cancelled", "max_steps")
            if result.speech and (failed or not spoke["any"]):
                await self._say(result.speech)
        except asyncio.CancelledError:
            self._remember(request, "cancelled", self.agent.last_did, "")
            await self.broadcast({"type": "agent_done", "status": "cancelled", "speech": ""})
        except Exception as e:  # noqa: BLE001
            log.exception("agent failed")
            await self.broadcast({"type": "error", "message": str(e)})
        finally:
            await self.broadcast({"type": "state", "state": "idle"})

    # ------------------------------------------------------------------ conversation memory

    def _remember(self, request: str, status: str, did: str, said: str) -> None:
        self.memory.remember(request, status, did, said)

    def _memory_text(self) -> str | None:
        return self.memory.text()

    async def _cancel(self) -> None:
        if self.agent:
            self.agent.cancel()
        if self.task and not self.task.done():
            self.task.cancel()
            # Let it finish unwinding so it is in the memory before the next command reads it.
            await asyncio.wait({self.task}, timeout=1.0)
        self._resolve_confirm(False)
        await self._stop_speaking()

    def _resolve_confirm(self, ok: bool) -> None:
        if self.confirm_fut is not None and not self.confirm_fut.done():
            self.confirm_fut.set_result(ok)

    HELP = ("I can open apps and websites, search sites like YouTube or Spotify, click, type and fill in forms, "
            "read and summarize pages, answer questions about the screen, send messages after you confirm, "
            "rewrite selected text, and remember what we just did, so you can say things like send that to Omar.")

    async def _conversational(self, request: str) -> bool:
        """Requests about the conversation itself, answered without the model."""
        from ..brain.fastpath import normalize
        t = normalize(request)
        say = None
        if re.match(r"^(help|what can you do|what are you able to do|what can i (say|ask you)|what do you do)$", t):
            say = self.HELP
        elif re.match(r"^(repeat that|say that again|what did you (just )?say|come again|repeat)$", t):
            last = next((m for m in reversed(self.memory.items) if (m["said"] or "").strip()), None)
            say = last["said"] if last else "I haven't said anything yet."
        elif re.match(r"^(start over|forget (that|everything|it all|it)|new conversation|clear (the )?(context|memory))$", t):
            self.memory = Memory()
            say = "Okay, starting fresh."
        if say is None:
            return False
        await self.broadcast({"type": "agent_done", "status": "answer", "speech": say})
        await self._say(say)
        await self.broadcast({"type": "state", "state": "idle"})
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
        if not self.agent or self.agent.guard.check(a, tree).needs_confirmation:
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
                      "status": "done" if ok else "error", "detail": detail, "total_ms": round(ms, 1), "steps": []})
        if not ok:
            log.info("instant command failed (%s), using the agent", detail)
            return False
        self._remember(request, "done", f'{a["tool"]} "{a.get("text") or ""}"'.replace(' ""', ""), "")
        await self.broadcast({"type": "agent_done", "status": "done", "speech": "", "instant_ms": round(ms, 1)})
        await self.broadcast({"type": "state", "state": "idle"})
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
        """Synthesize queued phrases and stream audio to the daemon."""
        while True:
            text = await self.say_q.get()
            if self.daemon is None or not self.speech_enabled:
                continue
            if self.tts is None:
                # The daemon synthesizes (Neural Engine) and plays it, in order.
                self.utterance += 1
                self.speaking_utt = self.utterance
                await self.daemon.send({"type": "say", "utterance": self.utterance, "text": text})
                continue
            try:
                audio: np.ndarray = await self._mlx(self.tts.synth, text)
            except Exception:  # noqa: BLE001
                log.exception("tts failed")
                continue
            if audio.size == 0 or self.daemon is None:
                continue
            self.utterance += 1
            self.speaking_utt = self.utterance
            await self.daemon.send({"type": "audio_start", "utterance": self.utterance, "text": text,
                                    "sample_rate": self.tts.sample_rate})
            data = audio.astype("<f4").tobytes()
            step = self.tts.sample_rate * 4 // 2  # 0.5 s per frame
            for i in range(0, len(data), step):
                await self.daemon.send_audio(self.utterance, data[i:i + step])
            await self.daemon.send({"type": "audio_end", "utterance": self.utterance})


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
    log.info("engine ready")
    await stop.wait()
    watcher.cancel()
    serve.cancel()
    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()
    return 0
