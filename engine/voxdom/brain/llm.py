"""Local LLM on MLX with a cached static prefix and speculative screen prefill.

All MLX work must happen on one thread; `MLXWorker` owns that thread and
every model (LLM, vision) submits work to it.
"""
from __future__ import annotations

import concurrent.futures
import copy
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_MODEL = os.environ.get("VOXDOM_MODEL", "mlx-community/Qwen3.6-35B-A3B-4bit")


class MLXWorker:
    """Single thread that runs all GPU work, so models never race on Metal."""

    _instance: "MLXWorker | None" = None

    def __init__(self):
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx")

    @classmethod
    def get(cls) -> "MLXWorker":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def submit(self, fn, *args, **kw) -> concurrent.futures.Future:
        return self.pool.submit(fn, *args, **kw)


def clone_cache(cache: list) -> list:
    """Copy a prompt cache so generation does not modify the original.

    MLX arrays are never modified in place here, but cache objects hold them in
    containers that are (e.g. ArraysCache.state is a tuple holding a *list* whose
    items the model reassigns each step). Copy every container level; share the arrays.
    """
    def dup(x):
        if isinstance(x, list):
            return [dup(y) for y in x]
        if isinstance(x, tuple):
            return tuple(dup(y) for y in x)
        return x

    out = []
    for c in cache:
        n = copy.copy(c)
        n.state = dup(c.state)
        keys = getattr(n, "keys", None)
        if keys is not None and hasattr(keys, "shape"):
            # KV caches write new tokens into their buffer in place (a rotating cache
            # overwrites its oldest slots): give the copy its own buffer.
            end = min(getattr(n, "offset", keys.shape[2]), keys.shape[2])
            n.keys, n.values = keys[..., :end, :], n.values[..., :end, :]
        out.append(n)
    return out


@dataclass
class GenStats:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    first_token_ms: float = 0.0
    total_ms: float = 0.0
    gen_tokens: int = 0
    marks: dict = field(default_factory=dict)


def _stopped(stop) -> bool:
    """`stop`: an event, or a function that says so."""
    return stop is not None and bool(stop.is_set() if hasattr(stop, "is_set") else stop())


class LLM:
    def __init__(self, model_id: str = DEFAULT_MODEL):
        import mlx_lm
        self.model_id = model_id
        self.model, self.tokenizer = mlx_lm.load(model_id)
        self._prefix_tokens: list[int] = []
        self._prefix_cache = None
        self._spec_tokens: list[int] = []
        self._spec_cache = None
        # Model state saved right after a screen block, so a later step that shows the same
        # screen (plus a short list of changes) only reads what comes after it.
        self._ckpts: list[tuple[list[int], list]] = []
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- templating

    def no_marks(self, text: str) -> str:
        """Without the model's own marks (where a turn ends, who speaks): on a page they are only letters."""
        if "_marks" not in self.__dict__:
            names = sorted(getattr(self.tokenizer, "get_added_vocab", dict)(), key=len, reverse=True)
            self._marks = re.compile("|".join(map(re.escape, names))) if names else None
        return self._marks.sub(lambda m: m[0][0] + " " + m[0][1:], text) if self._marks else text

    def render(self, messages: list[dict]) -> str:
        messages = [dict(m, content=self.no_marks(m["content"])) for m in messages]
        kw = dict(tokenize=False, add_generation_prompt=True)
        try:
            text = self.tokenizer.apply_chat_template(messages, enable_thinking=False, **kw)
        except TypeError:
            text = self.tokenizer.apply_chat_template(messages, **kw)
        if text.rstrip().endswith("<think>"):
            # Templates that always open a reasoning block: close it, so the answer starts now.
            text = text.rstrip() + "\n</think>\n\n"
        return text

    def encode(self, text: str) -> list[int]:
        return self.tokenizer.encode(text, add_special_tokens=False)

    # ---------------------------------------------------------------- prefix cache

    def _prefix_text(self, prefix_messages: list[dict]) -> str:
        # Render the prefix as it appears inside a full conversation (templates
        # treat the final assistant turn specially), then cut before the next user turn.
        sentinel = "\u2063VOXDOM_SENTINEL\u2063"
        full = self.render(prefix_messages + [{"role": "user", "content": sentinel}])
        head = full[: full.index(sentinel)]
        cut = head.rfind("<|im_end|>")
        return head[: cut + len("<|im_end|>\n")] if cut >= 0 else head

    def warm_prefix(self, prefix_messages: list[dict]) -> int:
        """Prefill the static prefix once. Returns its token count."""
        import mlx.core as mx
        from mlx_lm.models.cache import make_prompt_cache
        toks = self.encode(self._prefix_text(prefix_messages))
        cache = make_prompt_cache(self.model)
        step = 512
        for i in range(0, len(toks), step):
            self.model(mx.array(toks[i:i + step])[None], cache=cache)
            mx.eval([c.state for c in cache])
        self._prefix_tokens = toks
        self._prefix_cache = cache
        return len(toks)

    SENTINEL = "\u2063VOXDOM_REQUEST\u2063"

    def prefill_screen(self, messages: list[dict], checkpoint_before: str | None = None, stop=None) -> int:
        """Speculative prefill while the user is still talking (or while the app settles).

        `messages` is the real prompt with the request replaced by SENTINEL. Everything
        up to the line holding the request (system prompt, screen, selection) is
        prefilled now; when the request arrives only its few tokens remain.
        Returns the number of tokens added (0 if it couldn't be used). `stop`: an event that ends it
        early, when nobody needs it any more; what was read until then is kept.
        """
        full = self.render(messages)
        head = full[: full.rindex(self.SENTINEL)]
        nl = head.rfind("\n")
        if nl < 0:
            return 0
        text = head[: nl + 1]
        toks = self.encode(text)
        pre = self._prefix_tokens
        with self._lock:
            if self._prefix_cache is None or toks[: len(pre)] != pre or len(toks) <= len(pre):
                return 0
            if toks == self._spec_tokens or _stopped(stop):
                return 0  # same screen as last time: already cached
            start_toks, start_cache = self._start(toks)
            cache = clone_cache(start_cache)
            pos = self._to_checkpoint(cache, toks, len(start_toks), text, checkpoint_before, stop)
            pos = self._advance(cache, toks, pos, len(toks), stop)
            if pos > len(start_toks):
                self._spec_tokens, self._spec_cache = toks[:pos], cache
            return pos - len(start_toks)

    # ---------------------------------------------------------------- saved states

    MAX_CKPTS = 5   # two per step now: after the screen's top and after the whole screen

    def _start(self, toks: list[int]):
        """The longest saved state whose tokens are the start of `toks`."""
        best_t, best_c = None, None
        for t, c in [(self._prefix_tokens, self._prefix_cache), (self._spec_tokens, self._spec_cache)] + self._ckpts:
            if c is None or not t or len(t) >= len(toks) or (best_t is not None and len(t) <= len(best_t)):
                continue
            if toks[: len(t)] == t:
                best_t, best_c = t, c
        return best_t, best_c

    def _advance(self, cache, toks: list[int], start: int, end: int, stop=None) -> int:
        """Read tokens start..end into the cache. Returns how far it got: `end`, unless stopped."""
        import mlx.core as mx
        step = 512
        for i in range(start, end, step):
            if _stopped(stop):
                return i
            self.model(mx.array(toks[i:min(i + step, end)])[None], cache=cache)
            mx.eval([c.state for c in cache])
        return max(start, end)

    def _to_checkpoint(self, cache, toks: list[int], pos: int, text: str, marker, stop=None) -> int:
        """Read up to each checkpoint and save the state there. `marker` is the text just after
        the point (the line after the screen), or a function giving the points' offsets in
        `text` (also the end of the screen's unchanging top: app, menus, shortcuts).
        Returns the new position (unchanged if there is no usable point)."""
        if not marker:
            return pos
        points = marker(text) if callable(marker) else [text.rfind(marker)]
        for i in sorted(p for p in points if p and p > 0):
            pos = self._save_at(cache, toks, pos, text, i, stop)
        return pos

    def _save_at(self, cache, toks: list[int], pos: int, text: str, i: int, stop=None) -> int:
        head = self.encode(text[:i])
        n = len(head)
        if not (pos < n < len(toks)) or toks[:n] != head:
            return pos  # tokens don't split cleanly there
        pos = self._advance(cache, toks, pos, n, stop)
        if pos < n:
            return pos
        if not any(t == head for t, _ in self._ckpts):
            self._ckpts.insert(0, (head, clone_cache(cache)))
            del self._ckpts[self.MAX_CKPTS:]
        return n

    # ---------------------------------------------------------------- generation

    MAX_DOUBTS = 60
    DOUBT_BELOW = 0.8   # a chosen token less likely than this counts as a doubt

    def _doubt(self, r) -> dict | None:
        """The chosen token's probability and the runner-ups, if the model wasn't sure (inspector only)."""
        import mlx.core as mx
        lp = r.logprobs
        p = float(mx.exp(lp[r.token]).item())
        if p >= self.DOUBT_BELOW:
            return None
        top = mx.argpartition(-lp, kth=4)[:4]
        alts = sorted(((float(mx.exp(lp[i]).item()), int(i)) for i in top.tolist() if int(i) != r.token),
                      reverse=True)[:3]
        dec = lambda i: self.tokenizer.decode([i])
        return {"text": dec(r.token), "p": round(p, 3),
                "alts": [{"text": dec(i), "p": round(q, 3)} for q, i in alts if q >= 0.01]}

    def _starts_with(self, words: tuple[str, ...]):
        """A logits processor that only lets the first generated token begin one of `words`."""
        if not words:
            return None
        import mlx.core as mx
        cache = self.__dict__.setdefault("_first_ids", {})
        if words not in cache:
            ids = {self.tokenizer.encode(w, add_special_tokens=False)[0] for w in words}
            cache[words] = mx.array(sorted(ids))
        ids = cache[words]
        calls = [0]

        def first_only(_tokens, logits):
            calls[0] += 1
            if calls[0] > 1:
                return logits
            allowed = mx.full(logits.shape, -mx.inf, dtype=logits.dtype)
            allowed[..., ids] = 0
            return logits + allowed
        return [first_only]

    def yes(self, messages: list[dict], checkpoint_before=None) -> float:
        """How likely the answer to a yes/no question is yes, for a prompt that was just read
        (~0.2 s: one token)."""
        out, st = self.stream(messages, max_tokens=1, first_words=("yes", "no"), checkpoint_before=checkpoint_before)
        p = st.marks.get("first_p", 1.0)
        return p if out.strip().lower() == "yes" else 1 - p

    def choose(self, messages: list[dict], options: tuple[str, ...]) -> tuple[str, float]:
        """Which of the options (one token each) it answers with, and how likely that is."""
        out, st = self.stream(messages, max_tokens=1, first_words=options)
        return out.strip(), st.marks.get("first_p", 1.0)

    def yes_each(self, messages: list[dict], items: list[str], slot: str = "{item}") -> list[bool]:
        """The same yes/no question about each item (written where `slot` is in the last message).
        What comes before the item is read once. Each is asked on its own: answered in one long
        list, earlier answers swayed later ones, and asked to list the ones that fit by number,
        the model knew which they were but wrote down wrong numbers."""
        import mlx.core as mx
        from mlx_lm.models.cache import make_prompt_cache

        yes, no = self.encode("yes")[0], self.encode("no")[0]
        before, after = self.render(messages).split(slot)
        out: list[bool] = []
        with self._lock:
            shared = make_prompt_cache(self.model)
            self.model(mx.array([self.encode(before)]), cache=shared)
            mx.eval([c.state for c in shared])
            for item in items:
                logits = self.model(mx.array([self.encode(self.no_marks(" ".join(item.split())) + after)]), cache=clone_cache(shared))[0, -1]
                out.append((logits[yes] > logits[no]).item())
        return out

    def stream(self, messages: list[dict], max_tokens: int = 200,
               on_text: Callable[[str], None] | None = None,
               stop: Callable[[], bool] | None = None, prefix: str = "",
               checkpoint_before: str | None = None, doubts: bool = False,
               first_words: tuple[str, ...] = ()) -> tuple[str, GenStats]:
        """Generate synchronously (call from the MLX thread). `on_text` gets each new piece.
        `prefix` is text the answer must start with (part of the prompt, not returned).
        `first_words`: the answer must start with one of these (its first token is restricted)."""
        from mlx_lm import stream_generate
        from mlx_lm.models.cache import make_prompt_cache
        from mlx_lm.sample_utils import make_sampler

        with self._lock:
            st = GenStats()
            t0 = time.perf_counter()
            text = self.render(messages) + prefix
            toks = self.encode(text)
            st.prompt_tokens = len(toks)
            start_toks, start_cache = self._start(toks)
            if start_cache is not None:
                cache = clone_cache(start_cache)
                pos = st.cached_tokens = len(start_toks)
                if start_toks is self._spec_tokens:
                    st.marks["speculative"] = True
                elif start_toks is not self._prefix_tokens:
                    st.marks["checkpoint"] = True
                pos = self._to_checkpoint(cache, toks, pos, text, checkpoint_before, stop)
            else:
                cache = make_prompt_cache(self.model)
                pos = 0
            if _stopped(stop):
                st.marks["stopped_early"] = True
                return "", st
            suffix = toks[pos:]
            out = []
            first = True
            last = None
            n_chars = 0
            unsure: list[dict] = []
            for r in stream_generate(self.model, self.tokenizer, prompt=suffix, max_tokens=max_tokens,
                                     sampler=make_sampler(temp=0.0),
                                     logits_processors=self._starts_with(first_words),
                                     prompt_cache=cache):
                if first:
                    st.first_token_ms = (time.perf_counter() - t0) * 1000
                    if first_words:
                        import mlx.core as mx
                        st.marks["first_p"] = float(mx.exp(r.logprobs[r.token]).item())
                    first = False
                if doubts and r.logprobs is not None and len(unsure) < self.MAX_DOUBTS:
                    d = self._doubt(r)
                    if d is not None:
                        d["at"] = n_chars
                        unsure.append(d)
                if r.text:
                    out.append(r.text)
                    n_chars += len(r.text)
                    if on_text:
                        on_text(r.text)
                last = r
                if stop is not None and stop():
                    st.marks["stopped_early"] = True
                    break
            st.total_ms = (time.perf_counter() - t0) * 1000
            if doubts:
                st.marks["doubts"] = unsure
            if last is not None:
                st.gen_tokens = last.generation_tokens
            return "".join(out), st
