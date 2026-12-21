# Voice (Kokoro-82M, af_heart, speed 1.1) — 2026-12-19, M4 Pro

ms to synthesize each phrase (`phrases.txt`). "GPU busy" = `bench/stt/gpuload.py` running.

| Phrase (audio length) | Neural Engine, legacy chain — **now used** | GPU (MLX), idle — old | GPU (MLX), busy |
|---|---|---|---|
| Done. (1.2 s) | 40 | 44 | — |
| I've sent "Hello" to Omar. (2.0 s) | 65 / busy 64 | 69 | 169 |
| I've opened chess.com and started a one minute game. (3.6 s) | 109 / busy 111 | 108 | 286 |
| The volume is up to forty percent. (2.5 s) | 75 / busy 77 | 83 | 526 |
| Sorry, I didn't catch that. Could you say it again? (3.1 s) | 90 / busy 87 | 102 | 303 |
| Your next meeting is at three thirty… (5.0 s) | 142 / busy 146 | 149 | 357 |

- FluidAudio's newer "v3" chain stalled ~12 s the first time a longer sentence came up (it loads
  each size bucket on first use), so the legacy chain is used. Its files were deleted.
- On macOS 27 the legacy chain runs on the Neural Engine and CPU, no GPU (FluidAudio docs).
- Round trip check (daemon test `VoiceTests`): voice 96 ms, and the transcriber heard
  "I've turned the volume up to 40%."
- Listen: `wav/legacy_*.wav` (git-ignored, rebuilt by `neural-engine/.build/release/kb legacy phrases.txt wav`).

Raw: `out/` (ms, audio seconds, text).
