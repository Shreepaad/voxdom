"""End-to-end voice-loop latency without the Swift daemon.

Pretends to be the daemon: sends ptt_down, streams a spoken command (macOS
`say`) as 16 kHz PCM in real time, sends ptt_up, and records when the
transcript, first action and first audio arrive.

usage: uv run --project engine python bench/voice_e2e.py "reply to Priya"  (engine must be running)
"""
import asyncio
import json
import subprocess
import sys
import tempfile
import time

import numpy as np
import soundfile as sf

from voxdom.ipc.framing import AUDIO_IN, AUDIO_OUT, JSON, SOCKET_PATH, Conn, encode


async def main(command: str) -> None:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run(["say", "-o", f.name, "--data-format=LEI16@16000", command], check=True)
        pcm, _ = sf.read(f.name, dtype="int16")
    pcm = np.concatenate([np.zeros(3200, dtype=np.int16), pcm, np.zeros(4800, dtype=np.int16)])

    r, w = await asyncio.open_unix_connection(str(SOCKET_PATH), limit=64 * 1024 * 1024)
    conn = Conn(r, w)
    await conn.send({"type": "hello", "role": "daemon", "version": 1})
    await conn.recv()
    marks: dict[str, float] = {}
    events: list[str] = []
    done = asyncio.Event()

    async def reader():
        while True:
            ft, payload = await conn.recv()
            now = time.perf_counter()
            if ft == AUDIO_OUT:
                marks.setdefault("first_audio", now)
                continue
            m = json.loads(payload)
            t = m["type"]
            if t == "request":
                # No accessibility here: tell the engine we can't serve native requests.
                await conn.send({"type": "reply", "id": m["id"], "error": "test daemon"})
            elif t == "transcript":
                marks["transcript"] = now
                events.append(f'transcript: {m["text"]} ({m.get("ms")} ms STT)')
            elif t == "action_planned":
                marks.setdefault("first_action_planned", now)
                events.append(f'action: {json.dumps(m["action"])}')
            elif t == "action_result":
                marks.setdefault("first_action_done", now)
            elif t == "agent_done":
                marks["agent_done"] = now
                events.append(f'done: {m["status"]} {m.get("speech", "")}')
            elif t == "audio_end":
                marks["last_audio_end"] = now
            elif t == "state" and m["state"] == "idle" and "agent_done" in marks:
                done.set()

    task = asyncio.ensure_future(reader())
    await conn.send({"type": "ptt_down", "context": {"chrome_debug": True}})
    chunk = 512  # 32 ms
    for i in range(0, len(pcm), chunk):
        conn.writer.write(encode(AUDIO_IN, pcm[i:i + chunk].astype("<i2").tobytes()))
        await asyncio.sleep(0.032)
    t_release = time.perf_counter()
    await conn.send({"type": "ptt_up"})
    try:
        await asyncio.wait_for(done.wait(), 60)
    except asyncio.TimeoutError:
        pass
    await asyncio.sleep(0.5)
    task.cancel()
    for e in events:
        print("  " + e)
    for k in ("transcript", "first_action_planned", "first_action_done", "first_audio", "agent_done"):
        if k in marks:
            print(f"  {k:22s} +{(marks[k] - t_release) * 1000:6.0f} ms after key release")


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "archive the GitHub email"))
