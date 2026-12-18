"""Speech-to-text accuracy (word error rate) and time on spoken commands.

Used to pick Parakeet over Whisper large-v3-turbo (2026-12-17, 50 clips):
  whisper-large-v3-turbo  WER 10.1%  exact 35/50  median 415 ms
  parakeet-tdt-0.6b-v3    WER 10.5%  exact 37/50  median 57 ms

Clips come from macOS `say` in several voices and accents, clean and with background noise.
Synthetic speech is easier than a real microphone, so treat the error rates as a relative comparison.

    engine/.venv/bin/python bench/stt_compare.py
"""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from voxdom.speech.stt import STT  # noqa: E402

PHRASES = [
    "scroll down", "go back", "open Notes", "open System Settings", "switch to Slack",
    "archive the GitHub email", "reply to Priya saying Thursday works for me",
    "open the issues tab", "click the second result", "add a new slide titled Roadmap",
    "sign me up as Grace Hopper, grace at example dot com", "set the country to Germany",
    "message Frances Allen", "export this note as a PDF", "make this more formal",
    "search YouTube for lo-fi beats", "what's the cart total", "turn on email notifications",
    "insert a table", "go to github.com", "list the files here", "undo that",
    "reply to Alex saying the numbers are attached and send it", "bold the selected text",
    "apply promo code SAVE10",
]
VOICES = ["Samantha", "Daniel", "Karen", "Rishi", "Reed (English (US))", "Flo (English (UK))"]


def say(text: str, voice: str) -> np.ndarray:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run(["say", "-v", voice, "-o", f.name, "--data-format=LEI16@16000", text], check=True)
        a, _ = sf.read(f.name, dtype="float32")
    return np.concatenate([np.zeros(4800, np.float32), a, np.zeros(8000, np.float32)])


def noisy(a: np.ndarray, snr_db: float, rng) -> np.ndarray:
    """Add pink-ish background noise at the given signal-to-noise ratio."""
    white = rng.standard_normal(a.size).astype(np.float32)
    pink = np.convolve(white, np.ones(8) / 8, mode="same")
    sig = np.sqrt(np.mean(a[np.abs(a) > 0.01] ** 2))
    pink *= sig / (10 ** (snr_db / 20)) / (np.sqrt(np.mean(pink ** 2)) + 1e-9)
    return np.clip(a + pink, -1, 1)


def norm(t: str) -> list[str]:
    t = t.lower().replace("@", " at ").replace(".com", " dot com").replace("&", " and ")
    t = t.replace("lo-fi", "lofi").replace("lo fi", "lofi").replace("what's", "what is")
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return t.split()


def wer(ref: str, hyp: str) -> tuple[int, int]:
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)], len(r)


def main():
    rng = np.random.default_rng(0)
    clips = []
    for i, p in enumerate(PHRASES):
        v = VOICES[i % len(VOICES)]
        a = say(p, v)
        clips.append((p, v, "clean", a))
        clips.append((p, VOICES[(i + 3) % len(VOICES)], "noise 10 dB", noisy(say(p, VOICES[(i + 3) % len(VOICES)]), 10, rng)))
    print(f"{len(clips)} clips, {len(VOICES)} voices\n")

    stt = STT()
    t = time.perf_counter(); stt.warm(); load = time.perf_counter() - t

    out = {"rows": []}
    for name, eng in ((stt.model_id.split("/")[-1], stt),):
        errs = words = 0
        exact = 0
        times = []
        misses = []
        for ref, voice, cond, a in clips:
            t = time.perf_counter()
            hyp = eng.transcribe(a)
            times.append((time.perf_counter() - t) * 1000)
            e, n = wer(ref, hyp)
            errs += e; words += n; exact += e == 0
            if e:
                misses.append(f"    [{cond}, {voice}] {ref!r} -> {hyp!r}")
        row = {"model": name, "load_s": round(load, 1), "wer": round(100 * errs / words, 1),
               "exact": exact, "clips": len(clips), "median_ms": round(statistics.median(times)),
               "p90_ms": round(sorted(times)[int(0.9 * len(times))])}
        out["rows"].append(row)
        print(f"{name:24s} WER {row['wer']:4.1f}%  exact {exact}/{len(clips)}  "
              f"median {row['median_ms']} ms  p90 {row['p90_ms']} ms  (load+warm {load:.1f} s)")
        print("\n".join(misses[:20]))
        print()
    dest = Path(__file__).parent / "out" / "stt_accuracy.json"
    dest.write_text(json.dumps(out, indent=1))
    print("wrote", dest)


if __name__ == "__main__":
    main()
