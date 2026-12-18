"""STT accuracy/latency on synthetic commands (macOS `say`), TTS time-to-audio.

usage: uv run --project engine python bench/speech_bench.py
"""
import json
import re
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import soundfile as sf

COMMANDS = [
    "Reply to Priya and tell her Thursday works",
    "Open the issues tab",
    "Add a new slide titled Q3 results",
    "Search for weather in Boston",
    "Archive the GitHub email",
    "Scroll down",
    "Make this more professional",
    "Check the newsletter box",
    "Go back",
    "Open my GitHub notifications",
    "Insert a table with three columns",
    "What is this page about",
]


def wer(ref: str, hyp: str) -> float:
    r = re.findall(r"[a-z0-9]+", ref.lower())
    h = re.findall(r"[a-z0-9]+", hyp.lower())
    d = [[0] * (len(h) + 1) for _ in range(len(r) + 1)]
    for i in range(len(r) + 1):
        d[i][0] = i
    for j in range(len(h) + 1):
        d[0][j] = j
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (r[i - 1] != h[j - 1]))
    return d[-1][-1] / max(1, len(r))


def main():
    from voxdom.speech.stt import STT
    from voxdom.speech.tts import TTS
    out = {}
    stt = STT()
    out["stt_warm_s"] = round(stt.warm(), 2)
    rows = []
    with tempfile.TemporaryDirectory() as td:
        for i, cmd in enumerate(COMMANDS):
            f = Path(td) / f"{i}.wav"
            subprocess.run(["say", "-o", str(f), "--data-format=LEF32@16000", cmd], check=True)
            audio, _ = sf.read(f, dtype="float32")
            t = time.perf_counter()
            hyp = stt.transcribe(audio)
            ms = (time.perf_counter() - t) * 1000
            rows.append({"ref": cmd, "hyp": hyp, "audio_s": round(len(audio) / 16000, 2), "ms": round(ms),
                         "wer": round(wer(cmd, hyp), 3)})
    out["stt"] = rows
    out["stt_median_ms"] = statistics.median(r["ms"] for r in rows)
    out["stt_mean_wer"] = round(statistics.mean(r["wer"] for r in rows), 3)

    tts = TTS()
    out["tts_warm_s"] = round(tts.warm(), 2)
    trows = []
    for s in ["Done.", "Opening a reply to Priya.", "I added a new slide titled Q3 results with three bullets."]:
        t = time.perf_counter()
        a = tts.synth(s)
        trows.append({"text": s, "ms": round((time.perf_counter() - t) * 1000), "audio_s": round(len(a) / tts.sample_rate, 2)})
    out["tts"] = trows
    p = Path(__file__).parent / "out" / "speech.json"
    p.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k not in ("stt",)}, indent=1))
    for r in rows:
        print(f'  {r["ms"]:4d} ms  wer={r["wer"]:.2f}  {r["hyp"]}')


if __name__ == "__main__":
    main()
