"""Local LLM on MLX with a cached static prefix and speculative screen prefill.

All MLX work must happen on one thread; `MLXWorker` owns that thread and
every model (LLM, STT, TTS) submits work to it.
"""
from __future__ import annotations

import concurrent.futures
import copy
import os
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
        if keys is not None and getattr(n, "offset", 0) < keys.shape[2]:
            # KVCache writes new tokens into its spare buffer space in place: give the copy
            # its own buffer instead of sharing the original's.
            n.keys, n.values = keys[..., : n.offset, :], n.values[..., : n.offset, :]
        out.append(n)
    return out


@dataclass
class GenStats:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    prefill_ms: float = 0.0
    first_token_ms: float = 0.0
    total_ms: float = 0.0
    gen_tokens: int = 0
    decode_tps: float = 0.0
    marks: dict = field(default_factory=dict)


class LLM:
    def __init__(self, model_id: str = DEFAULT_MODEL):
        import mlx_lm
        self.model_id = model_id
        t0 = time.perf_counter()
        self.model, self.tokenizer = mlx_lm.load(model_id)
        self.load_s = time.perf_counter() - t0
        self._prefix_tokens: list[int] = []
        self._prefix_cache = None
        self._spec_tokens: list[int] = []
        self._spec_cache = None
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- templating

    def render(self, messages: list[dict], add_generation_prompt: bool = True) -> str:
        kw = dict(tokenize=False, add_generation_prompt=add_generation_prompt)
        try:
            return self.tokenizer.apply_chat_template(messages, enable_thinking=False, **kw)
        except TypeError:
            return self.tokenizer.apply_chat_template(messages, **kw)

    def encode(self, text: str) -> list[int]:
        return self.tokenizer.encode(text, add_special_tokens=False)

    # ---------------------------------------------------------------- prefix cache

    def warm_prefix(self, prefix_messages: list[dict]) -> int:
        """Prefill the static prefix once. Returns its token count."""
        import mlx.core as mx
        from mlx_lm.models.cache import make_prompt_cache
        # Render the prefix as it appears inside a full conversation (templates
        # treat the final assistant turn specially), then cut before the next user turn.
        sentinel = "\u2063VOXDOM_SENTINEL\u2063"
        full = self.render(prefix_messages + [{"role": "user", "content": sentinel}])
        head = full[: full.index(sentinel)]
        cut = head.rfind("<|im_end|>")
        text = head[: cut + len("<|im_end|>\n")] if cut >= 0 else head
        toks = self.encode(text)
        cache = make_prompt_cache(self.model)
        step = 512
        for i in range(0, len(toks), step):
            self.model(mx.array(toks[i:i + step])[None], cache=cache)
            mx.eval([c.state for c in cache])
        self._prefix_tokens = toks
        self._prefix_cache = cache
        return len(toks)

    SENTINEL = "\u2063VOXDOM_REQUEST\u2063"

    def prefill_screen(self, messages: list[dict]) -> int:
        """Speculative prefill while the user is still talking.

        `messages` is the real prompt with the request replaced by SENTINEL. Everything
        up to the line holding the request (system prompt, screen, selection) is
        prefilled now; when the request arrives only its few tokens remain.
        Returns the number of tokens added (0 if it couldn't be used).
        """
        import mlx.core as mx
        full = self.render(messages)
        head = full[: full.index(self.SENTINEL)]
        nl = head.rfind("\n")
        if nl < 0:
            return 0
        toks = self.encode(head[: nl + 1])
        pre = self._prefix_tokens
        with self._lock:
            if self._prefix_cache is None or toks[: len(pre)] != pre or len(toks) <= len(pre):
                return 0
            if toks == self._spec_tokens:
                return 0  # same screen as last time: already cached
            cache = clone_cache(self._prefix_cache)
            rest = toks[len(pre):]
            step = 512
            for i in range(0, len(rest), step):
                self.model(mx.array(rest[i:i + step])[None], cache=cache)
                mx.eval([c.state for c in cache])
            self._spec_tokens, self._spec_cache = toks, cache
            return len(rest)

    # ---------------------------------------------------------------- generation

    def stream(self, messages: list[dict], max_tokens: int = 200,
               temperature: float = 0.0, use_prefix: bool = True,
               on_text: Callable[[str], None] | None = None,
               stop: Callable[[], bool] | None = None, prefix: str = "") -> tuple[str, GenStats]:
        """Generate synchronously (call from the MLX thread). `on_text` gets each new piece.
        `prefix` is text the answer must start with (part of the prompt, not returned)."""
        from mlx_lm import stream_generate
        from mlx_lm.models.cache import make_prompt_cache
        from mlx_lm.sample_utils import make_sampler

        with self._lock:
            st = GenStats()
            t0 = time.perf_counter()
            toks = self.encode(self.render(messages) + prefix)
            st.prompt_tokens = len(toks)
            pre = self._prefix_tokens
            spec = self._spec_tokens
            if use_prefix and self._spec_cache is not None and len(toks) > len(spec) and toks[:len(spec)] == spec:
                cache = clone_cache(self._spec_cache)
                suffix = toks[len(spec):]
                st.cached_tokens = len(spec)
                st.marks["speculative"] = True
            elif use_prefix and self._prefix_cache is not None and len(toks) > len(pre) and toks[:len(pre)] == pre:
                cache = clone_cache(self._prefix_cache)
                suffix = toks[len(pre):]
                st.cached_tokens = len(pre)
            else:
                cache = make_prompt_cache(self.model)
                suffix = toks
            out = []
            first = True
            last = None
            for r in stream_generate(self.model, self.tokenizer, prompt=suffix, max_tokens=max_tokens,
                                     sampler=make_sampler(temp=temperature),
                                     prompt_cache=cache):
                if first:
                    st.first_token_ms = (time.perf_counter() - t0) * 1000
                    st.prefill_ms = st.first_token_ms
                    first = False
                if r.text:
                    out.append(r.text)
                    if on_text:
                        on_text(r.text)
                last = r
                if stop is not None and stop():
                    st.marks["stopped_early"] = True
                    break
            st.total_ms = (time.perf_counter() - t0) * 1000
            if last is not None:
                st.gen_tokens = last.generation_tokens
                st.decode_tps = last.generation_tps
            return "".join(out), st
