"""The same LLM interface as llm.py, with Splash (github.com/incoai/splash) running the model.

scripts/get-splash.sh downloads it. Splash is a separate program that Voxdom starts and stops. It
listens on a socket file only this user can open, and keeps nothing on disk.

Splash keeps the state of the model at the end of every prompt it was sent, so what llm.py does
with saved states is done here by sending the start of a prompt on its own first."""
from __future__ import annotations

import http.client
import json
import logging
import math
import os
import select
import socket
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .llm import DEFAULT_MODEL, LLM, GenStats, _stopped

log = logging.getLogger("voxdom.splash")
HOME = Path(os.environ.get("VOXDOM_HOME", Path.home() / ".voxdom"))
DIR = Path(os.environ.get("VOXDOM_SPLASH", Path.home() / ".voxdom" / "splash"))
VERSION = "1.9.1"
START_S, ANSWER_S = 180, 120
STATE_EVERY = 32   # tokens
# Reading up to a point on its own costs as much as 60 tokens, so nearer than this to the one before it isn't worth it.
# Splash also drops a state when the one 32 tokens after it is used: a short page's first line lost the instructions.
APART = 96
OPTIONS = ["--language-only", "--offline", "--no-webui", "--idle-release", "off", "--max-context", "64K",
           # It fills whatever it gets with earlier screens. The weights are 18; with 22 it read 12% more again than
           # with 28 and was as fast (111 tasks).
           "--max-memory", "22G",
           "--max-cache-disk", "0",   # what was on your screen never goes to the disk
           # Exact numbers for what was read. With the default (8 bits) some answers changed: it typed
           # an email before the compose window was open.
           "--kv-format", "bf16", "--cached-states", "exact"]


class _Conn(http.client.HTTPConnection):
    def __init__(self, path: Path):
        super().__init__("localhost", timeout=ANSWER_S)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class _Cancelled(Exception):
    pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class SplashLLM(LLM):
    MAX_HEADS = 12
    used = Counter()    # since it started, see _count
    _counting = threading.Lock()
    _start: list[int] = []   # what every step starts with
    _choice: list[int] = []  # and every question that choose() was given a `start` for
    _lost_opening = 0   # times in a row that keep_prefix found it gone

    def __init__(self, model_id: str = DEFAULT_MODEL):
        from mlx_lm.utils import _download, load_tokenizer
        self.model_id = model_id
        # Of 78 finished requests Qwen4 was sure (0.75) of 36 when asked "is every part done?", and of 69 when asked
        # "is any part left?" (2 of 49 unfinished ones too). Qwen3.6 is better with the first: 68 and none, against 48.
        self.asks_left = "qwen4" in model_id.lower()
        self.files = Path(_download(model_id))
        self.tokenizer = load_tokenizer(self.files)
        self.socket = DIR / f"{os.getpid()}.sock"
        self.proc: subprocess.Popen | None = None
        self._heads: list[list[int]] = []   # starts of prompts Splash was sent on their own, newest first
        self._lock = threading.Lock()
        self._start_server()

    # ---------------------------------------------------------------- the program

    def _start_server(self) -> None:
        app = DIR / f"splash-{VERSION}-arm64-macos26"
        python, draft = app / "python" / "bin" / "python3", DIR / "draft"
        if not python.exists() or not (draft / "model.safetensors").exists():
            raise FileNotFoundError("Splash isn't downloaded: run scripts/get-splash.sh")
        for old in DIR.glob("*.sock*"):   # left by a Voxdom that was killed
            if not _alive(int(old.name.split(".")[0])):
                old.unlink(missing_ok=True)
        (DIR / "home").mkdir(exist_ok=True)
        (HOME / "logs").mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, HOME=str(DIR / "home"), HF_HUB_OFFLINE="1", PYTHONPATH=str(app))
        cmd = [str(python), "-s", "-P", str(Path(__file__).with_name("splash_addon.py")), "serve",
               "--model", "voxdom/model", "--model-dir", str(self.files), "--draft-model", str(draft),
               # The port only names its lock file: with a socket file nothing listens on it.
               "--host", f"unix:{self.socket}", "--port", str(20000 + os.getpid() % 40000), *OPTIONS]
        # Its log has counts and times, never what was asked or answered.
        with open(HOME / "logs" / "splash.log", "w") as out:
            self.proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        self._heads.clear()
        end = time.monotonic() + START_S
        while time.monotonic() < end and self.proc.poll() is None:
            try:
                c = _Conn(self.socket)
                c.request("GET", "/ready")
                if c.getresponse().status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.25)
        self.close()
        raise RuntimeError("Splash didn't start (see logs/splash.log)")

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def _post(self, path: str, body: dict, stop=None):
        """The connection and the answer once it starts. Closing the connection cancels the request."""
        for again in (True, False):
            c = _Conn(self.socket)
            try:
                c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
                while not select.select([c.sock], [], [], 0.02)[0]:
                    if _stopped(stop):
                        c.close()
                        raise _Cancelled
                r = c.getresponse()
            except (OSError, http.client.HTTPException):
                c.close()
                if not again or self.proc.poll() is None:
                    raise
                log.warning("Splash stopped by itself; starting it again")
                self._start_server()
                continue
            if r.status != 200:
                message = r.read(500)
                c.close()
                raise RuntimeError(f"Splash refused a request ({r.status}): {message!r}")
            return c, r

    def _count(self, kind: str, read: int, written: int = 0) -> None:
        """What the model was used for: seconds depend on what else the Mac is doing, these don't."""
        with self._counting:
            self.used = self.used + Counter({kind: 1, "read": read, "whole": read > 3000, "written": written})

    def _score(self, toks: list[int], options: list[int], stop=None) -> tuple[list[float], int]:
        """How likely each option is as the next token, compared to the others. Also (tokens reused)."""
        c, r = self._post("/voxdom/score", {"prompt": toks, "options": options}, stop)
        d = json.loads(r.read())
        c.close()
        self._count("scores", len(toks) - d["cached_tokens"])
        top = max(d["logits"])
        e = [math.exp(x - top) for x in d["logits"]]
        return [x / sum(e) for x in e], d["cached_tokens"]

    # ---------------------------------------------------------------- reading ahead

    def _read(self, toks: list[int], stop=None) -> int:
        """Have Splash read the start of a prompt and keep the state there. Returns the tokens read."""
        if toks in self._heads:
            return 0
        _, cached = self._score(toks, [0, 1], stop)
        self._heads.insert(0, toks)
        del self._heads[self.MAX_HEADS:]
        return len(toks) - cached

    def _read_points(self, text: str, toks: list[int], marker, stop=None) -> int:
        points = (marker(text) if callable(marker) else [text.rfind(marker)]) if marker else []
        n, at = 0, self._read_up_to(toks)
        for i in sorted(p for p in points if p and p > 0):
            head = self.encode(text[:i])
            if at + APART <= len(head) < len(toks) and toks[: len(head)] == head:   # tokens split cleanly there
                n, at = n + self._read(head, stop), len(head)
        return n

    def _read_up_to(self, toks: list[int]) -> int:
        """How much of this prompt was read already."""
        return max((len(h) for h in (self._start, *self._heads) if toks[: len(h)] == h), default=0)

    def _opening(self, prefix_messages: list[dict]) -> list[int]:
        """What every step starts with. Up to the screen, not only the instructions: Splash keeps states every 32
        tokens and drops one when a later one is used instead. When the few words after the instructions crossed
        such a point, the state for the instructions alone was always gone (3 s to read, after every command)."""
        text = self.render(prefix_messages + [{"role": "user", "content": "Screen:\n" + self.SENTINEL}])
        return self.encode(text[: text.rindex(self.SENTINEL)])

    def warm_prefix(self, prefix_messages: list[dict]) -> int:
        toks = self._start = self._opening(prefix_messages)
        self._read(toks)
        return len(toks)

    def keep_prefix(self, prefix_messages: list[dict]) -> None:
        """Between commands. Splash drops the states used longest ago, and later steps start from later ones:
        after some 370 requests the instructions were gone, and the next command read them again for 3 s."""
        if self._lost_opening > 1:
            return   # it doesn't help: only costs time
        toks = self._opening(prefix_messages)
        with self._lock:
            _, cached = self._score(toks, [0, 1])
        self._lost_opening = self._lost_opening + 1 if cached < len(toks) / 2 else 0

    def prefill_screen(self, messages: list[dict], checkpoint_before=None, stop=None) -> int:
        full = self.render(messages)
        text = full[: full[: full.rindex(self.SENTINEL)].rfind("\n") + 1]
        if not text or _stopped(stop):
            return 0
        toks = self.encode(text)
        with self._lock:
            try:
                n = self._read_points(text, toks, checkpoint_before, stop)
                return n + (self._read(toks, stop) if len(toks) >= self._read_up_to(toks) + APART else 0)
            except _Cancelled:
                return 0

    # ---------------------------------------------------------------- generation

    def _yes(self, toks: list[int]) -> float:
        """How likely a yes is, spelled either way. Qwen4 answers "Yes" but "no": of "yes" and "no" alone, "no" nearly
        always won, and where it didn't, that said nothing (it closed the wrong tabs)."""
        ps, _ = self._score(toks, [self.encode(w)[0] for w in ("yes", "Yes", "no", "No")])
        return ps[0] + ps[1]

    def yes(self, messages: list[dict], checkpoint_before=None) -> float:
        text = self.render(messages)
        toks = self.encode(text)
        with self._lock:
            self._read_points(text, toks, checkpoint_before)
            return self._yes(toks)

    def choose(self, messages: list[dict], options: tuple[str, ...], start: str = "") -> tuple[str, float]:
        """See LLM.choose. `start`: what the question always begins with, read only the first time."""
        text = self.render(messages)
        toks, ids = self.encode(text), [self.encode(o)[0] for o in options]
        with self._lock:
            head = self.encode(text[: text.index(start) + len(start)]) if start else []
            if head and head != self._choice and toks[: len(head)] == head:
                self._score(head, ids)
                self._choice = head
            ps, cached = self._score(toks, ids)
            if cached < len(head) - STATE_EVERY:   # Splash dropped it
                self._choice = []
        return options[ps.index(max(ps))], max(ps)

    def yes_each(self, messages: list[dict], items: list[str], slot: str = "{item}") -> list[bool]:
        before, after = self.render(messages).split(slot)
        start = self.encode(before)
        with self._lock:
            self._read(start)
            # It works on up to four at once: 8 take 550 ms, one by one 730.
            with ThreadPoolExecutor(4) as pool:
                return [p > 0.5 for p in pool.map(self._yes, (start + self.encode(" ".join(i.split()) + after) for i in items))]

    def stream(self, messages: list[dict], max_tokens: int = 200, on_text=None, stop=None, prefix: str = "",
               checkpoint_before=None, doubts: bool = False,
               first_words: tuple[str, ...] = ()) -> tuple[str, GenStats]:
        """See LLM.stream. `doubts` stays empty: Splash doesn't say how sure it was of each word."""
        with self._lock:
            st, t0, out = GenStats(), time.perf_counter(), []

            def add(piece: str):
                if not out:
                    st.first_token_ms = (time.perf_counter() - t0) * 1000
                    piece = piece.removeprefix(" ")   # as mlx-lm does
                out.append(piece)
                if on_text:
                    on_text(piece)

            text = self.render(messages) + prefix
            toks = self.encode(text)
            st.prompt_tokens = len(toks)
            conn, reused = None, 0
            try:
                new = self._read_points(text, toks, checkpoint_before, stop)
                # Splash says how much it reused only at the very end, which a step stopped early never
                # reaches (it was logged as 0): at least up to the last point read above.
                at = self._read_up_to(toks)
                st.cached_tokens, reused = max(0, at - new), at - at % STATE_EVERY
                if first_words:
                    ids = sorted({self.encode(w)[0] for w in first_words})
                    ps, cached = self._score(toks, ids, stop)
                    st.marks["first_p"] = max(ps)
                    first = ids[ps.index(max(ps))]
                    st.cached_tokens, st.gen_tokens = cached - new, 1
                    toks, max_tokens = toks + [first], max_tokens - 1
                    add(self.tokenizer.decode([first]))
                if max_tokens > 0:
                    conn, r = self._post("/v1/completions", {
                        "model": "voxdom/model", "prompt": toks, "max_tokens": max_tokens, "temperature": 0,
                        "stream": True, "stream_options": {"include_usage": True}}, stop)
                    for line in r:
                        if not line.startswith(b"data: {"):
                            continue
                        d = json.loads(line[6:])
                        if d.get("error"):
                            raise RuntimeError(f"Splash: {d['error']}")
                        if d.get("usage"):
                            st.gen_tokens += d["usage"]["completion_tokens"]
                            reused = (d["usage"].get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                            if not first_words:
                                st.cached_tokens = max(0, reused - new)
                        for ch in d.get("choices") or []:
                            if ch.get("text"):
                                add(ch["text"])
                        if _stopped(stop):
                            raise _Cancelled
            except _Cancelled:
                st.marks["stopped_early"] = True
                if not st.gen_tokens:
                    st.gen_tokens = len(self.encode("".join(out)))
            finally:
                if conn is not None:
                    conn.close()
                    self._count("answers", len(toks) - reused, st.gen_tokens)
            st.total_ms = (time.perf_counter() - t0) * 1000
            return "".join(out), st
