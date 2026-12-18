"""Time every stage of the Voxdom pipeline in isolation.

Needs: debug Chrome on :9222 and the test sites on :8765 (see README), and enough
free memory for the model (quit Voxdom first when using the 35B).

usage: uv run --project engine python bench/pipeline_bench.py [--model ID] [--skip vision,tts,...]
Writes bench/out/pipeline_<model>.json and prints a table.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")

import numpy as np
import soundfile as sf

from voxdom.brain import prompt
from voxdom.brain.fastpath import match
from voxdom.brain.llm import DEFAULT_MODEL, LLM, MLXWorker, clone_cache
from voxdom.brain.stream import StreamParser
from voxdom.browser import tree as T
from voxdom.browser.session import BrowserSession
from voxdom.speech.stt import STT, has_speech

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "engine/tests/fixtures"
SITES = "http://127.0.0.1:8765"
results: dict = {}


def timeit(fn, n=5):
    xs = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t) * 1000)
    return statistics.median(xs)


def say(text: str) -> np.ndarray:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run(["say", "-o", f.name, "--data-format=LEI16@16000", text], check=True)
        a, _ = sf.read(f.name, dtype="float32")
    return np.concatenate([np.zeros(3200, np.float32), a, np.zeros(6400, np.float32)])


def row(stage: str, ms: float, note: str = ""):
    results.setdefault("rows", []).append({"stage": stage, "ms": round(ms, 1), "note": note})
    print(f"  {stage:52s} {ms:8.1f} ms  {note}")


# ----------------------------------------------------------------------------- stages

def bench_instant():
    print("instant commands")
    row("match a command (regex)", timeit(lambda: match("Can you scroll down a bit?"), 200))
    row("reject a non-command", timeit(lambda: match("reply to Priya saying Thursday works"), 200))


def bench_speech(skip):
    print("speech in")
    stt = STT()
    row("load + warm Parakeet TDT 0.6B", stt.warm() * 1000, "once, at startup")
    silence = np.zeros(32000, np.float32)
    row("silence check (2 s of audio)", timeit(lambda: has_speech(silence), 50), "skips the speech model entirely")
    row("transcribe 2 s of silence", timeit(lambda: stt.transcribe(silence), 5))
    for text in ["scroll down", "reply to Priya", "reply to Priya saying Thursday works for me and ask about the budget"]:
        a = say(text)
        out = {}
        ms = timeit(lambda: out.update(t=stt.transcribe(a)), 3)
        row(f"transcribe {len(a) / 16000:.1f} s clip", ms, repr(out["t"]))
    if "tts" in skip:
        return
    print("speech out")
    from voxdom.speech.tts import TTS
    tts = TTS()
    row("load + warm Kokoro", tts.warm() * 1000, "once, at startup")
    for text in ["Done.", "Opening your inbox.", "Replied to Priya and asked about the budget for next quarter."]:
        out = {}
        ms = timeit(lambda: out.update(a=tts.synth(text)), 3)
        dur = len(out["a"]) / 24000
        row(f"synthesize {len(text)} chars", ms, f"{dur:.1f} s of audio ({dur * 1000 / ms:.0f}x realtime)")


async def bench_browser():
    print("browser (CDP)")
    s = await BrowserSession.connect()
    for page in ["inbox.html", "form.html", "editor.html", "longlist.html", "frames.html"]:
        await s.execute({"tool": "navigate", "text": f"{SITES}/{page}"})
        await s.settle("full")
        xs, ys, toks = [], [], 0
        for _ in range(5):
            t = time.perf_counter()
            tree = await s.snapshot()
            xs.append((time.perf_counter() - t) * 1000)
            ys.append(tree.timings.get("prune_ms", 0))
            toks = len(tree.text()) // 4
        row(f"read screen: {page}", statistics.median(xs), f"~{toks} tokens, pruning {statistics.median(ys):.1f} ms")
    await s.execute({"tool": "navigate", "text": f"{SITES}/form.html"})
    await s.settle("full")
    tree = await s.snapshot()
    first = next(e for e in tree.elements.values() if e.role == "textbox")
    box = next((e for e in tree.elements.values() if e.role == "checkbox"), None)
    acts = [("type 12 chars", {"tool": "type", "element_id": first.id, "text": "Ada Lovelace"}),
            ("press a key", {"tool": "key", "text": "Tab"}),
            ("scroll", {"tool": "scroll", "text": "down"})]
    if box:
        acts.insert(1, ("click a checkbox", {"tool": "click", "element_id": box.id}))
    for name, a in acts:
        t = time.perf_counter()
        r = await s.execute(a)
        row(f"act: {name}", (time.perf_counter() - t) * 1000, "" if r.ok else f"FAILED {r.detail}")
    for kind in ("none", "light", "full"):
        t = time.perf_counter()
        await s.settle(kind)
        row(f"wait for page, level '{kind}' (quiet page)", (time.perf_counter() - t) * 1000)
    await s.execute({"tool": "navigate", "text": f"{SITES}/editor.html"})
    await s.settle("full")
    t = time.perf_counter()
    await s.execute({"tool": "navigate", "text": f"{SITES}/inbox.html"})
    await s.settle("full")
    row("navigate to a new page + wait", (time.perf_counter() - t) * 1000)


def bench_llm(model_id: str):
    print(f"language model ({model_id})")
    t = time.perf_counter()
    llm = LLM(model_id)
    row("load model weights", (time.perf_counter() - t) * 1000, "once, at startup")
    t = time.perf_counter()
    n = llm.warm_prefix(prompt.system_messages())
    row("prefill instructions + examples (cached)", (time.perf_counter() - t) * 1000, f"{n} tokens, once")
    llm.stream(prompt.build("warm", "Page: x", []), max_tokens=30)

    import mlx.core as mx
    toks = llm.encode("the quick brown fox jumps over the lazy dog " * 300)
    for n in (64, 256, 1024):
        def pf():
            c = clone_cache(llm._prefix_cache)
            llm.model(mx.array(toks[:n])[None], cache=c)
            mx.eval([x.state for x in c])
        ms = timeit(pf, 3)
        row(f"model reads {n} new tokens", ms, f"{n / ms * 1000:.0f} tok/s")

    screens = [("site_inbox", "archive the GitHub email", []),
               ("github_repo", "open the issues tab", []),
               ("wikipedia", "scroll down", []),
               ("site_form", "sign me up as Grace Hopper, grace@example.com", []),
               ("site_inbox", "reply to Priya saying Thursday works",
                [{"action": {"tool": "click", "element_id": 5}, "target": "Reply", "result": "ok"}])]
    summary = []
    for name, req, hist in screens:
        screen = T.build(T.load_raw(str(FIX / f"{name}.json.gz"))).text()
        msgs = prompt.build(req, screen, hist)
        silent = bool(hist)
        out = {}
        for mode in ("no prefill", "prefill"):
            llm._spec_tokens, llm._spec_cache = [], None
            if mode == "prefill" and not hist:
                t = time.perf_counter()
                llm.prefill_screen(prompt.build(llm.SENTINEL, screen, hist))
                spec_ms = (time.perf_counter() - t) * 1000
            p = StreamParser()
            marks = {}
            t0 = time.perf_counter()

            def on_text(piece):
                for kind, _ in p.feed(piece):
                    if kind == "action":
                        marks.setdefault("action", (time.perf_counter() - t0) * 1000)

            stop = lambda: p.complete or (silent and p.speech_started)
            text, st = llm.stream(msgs, max_tokens=200, on_text=on_text, stop=stop)
            out[mode] = {"first_token": st.first_token_ms, "action": marks.get("action", st.total_ms),
                         "total": st.total_ms, "tokens": st.gen_tokens, "prompt": st.prompt_tokens,
                         "uncached": st.prompt_tokens - st.cached_tokens, "raw": text[:160]}
        b, a = out["no prefill"], out["prefill"]
        label = f"{name}: \"{req}\"" + (" (step 2)" if hist else "")
        print(f"  {label}")
        print(f"      screen read after release: first token {b['first_token']:5.0f} ms · action ready {b['action']:5.0f} ms · "
              f"done {b['total']:5.0f} ms · {b['tokens']} tok · {b['uncached']} tokens to read")
        print(f"      screen read while talking: first token {a['first_token']:5.0f} ms · action ready {a['action']:5.0f} ms · "
              f"done {a['total']:5.0f} ms · {a['tokens']} tok · {a['uncached']} tokens to read")
        print(f"      → {a['raw']}")
        summary.append({"case": label, **{f"{m}_{k}": round(v, 1) if isinstance(v, float) else v
                                          for m in out for k, v in out[m].items() if k != "raw"}})
    results["llm_cases"] = summary

    msgs = [{"role": "user", "content": "Write a 120-word paragraph about the sea."}]
    _, st = llm.stream(msgs, max_tokens=120, use_prefix=False)
    row("model writes 120 tokens", st.total_ms - st.first_token_ms,
        f"{st.gen_tokens / max(1e-3, (st.total_ms - st.first_token_ms) / 1000):.0f} tok/s")
    return llm


async def bench_vision():
    print("vision (Qwen3.5-4B via mlx-vlm)")
    from voxdom.vision.vlm import Vision
    s = await BrowserSession.connect()
    await s.execute({"tool": "navigate", "text": f"{SITES}/shop.html"})
    await s.settle("full")
    v = Vision(MLXWorker.get())
    t = time.perf_counter()
    await asyncio.wrap_future(MLXWorker.get().submit(v._load))
    row("load vision model", (time.perf_counter() - t) * 1000, "first use only")
    for q in ["What is the cart total?", "Where is the Place order button?"]:
        t = time.perf_counter()
        ans = await v.look(q, s)
        row(f"look: {q}", (time.perf_counter() - t) * 1000, str(ans)[:60])


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--skip", default="", help="comma list: speech,tts,browser,llm,vision")
    args = ap.parse_args()
    skip = set(filter(None, args.skip.split(",")))
    results["model"] = args.model
    bench_instant()
    if "speech" not in skip:
        bench_speech(skip)
    if "browser" not in skip:
        await bench_browser()
    if "llm" not in skip:
        bench_llm(args.model)
    if "vision" not in skip:
        await bench_vision()
    out = ROOT / "bench/out" / f"pipeline_{args.model.split('/')[-1]}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    asyncio.run(main())
