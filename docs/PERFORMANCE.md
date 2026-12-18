# Where the time goes

Measured 2026-12-17 on an M4 Pro (48 GB), macOS 27.3, with the default models.
Re-run with `engine/.venv/bin/python bench/pipeline_bench.py` (`--skip speech,tts,browser,llm,vision` to skip stages),
`bench/stt_accuracy.py` (speech accuracy) and `voxdom eval` (30 tasks). Raw numbers are in `bench/out/`.

## The pipeline, one command

```
hold Right Option ─ you talk ─────────────── release
  │ Parakeet transcribes live every 0.3 s      │
  │ screen is read and pre-fed to the model    │
  │                                            ├─ final transcript (0 ms if reused, else ~60 ms)
  │                                            ├─ instant command?  → act now (no model)
  │                                            └─ model writes `click 7` → act → wait for the app → next step…
  │                                                  │   (during the wait the new screen is pre-fed to the model)
  │                                                  └─ say: line spoken by Kokoro while it works
```

## Each stage

| Stage | Time | Notes |
|---|---|---|
| **Speech** | | |
| Silence check (VAD) | ~0 ms | key pressed with no speech: nothing happens |
| Parakeet TDT 0.6B, 1.5–4.5 s clip | 49–78 ms | was 400–450 ms with Whisper; same accuracy |
| Final transcript after release | 0 ms / ~60 ms | 0 if the last live result is reused (only silence after it) |
| Kokoro speech, one sentence | 45–116 ms | 26–32× real time; plays while actions run |
| **Instant commands** (no model) | | |
| Match ("scroll down", "go back", "open Notes", "copy", …) | <1 ms | |
| **Reading the screen** | | |
| Browser page (CDP) | 2–14 ms | 59–1,228 tokens per page |
| Mac app (AX) | 5–90 ms | depends on the app |
| **Model (Qwen3.6-35B-A3B)** | | |
| First step, screen pre-read while you talk | 70–120 ms to first token | only the request (~15 tokens) is new |
| First step, not pre-read | ~300 ms median | ~900 tokens/s; GitHub (1,228 tokens) ~1.4 s |
| Later steps | **90 ms** median to first token (was 462) | the new screen is pre-fed while waiting for the app |
| Writing | ~11 ms per token (93 tok/s) | an action line is 3–10 tokens; a `why:` line ~15 |
| **Doing it** | | |
| Click / type / key | 2–5 ms | |
| Scroll | 1 ms (was ~180) | scrolls the area directly; wheel event only as a fallback |
| Find text anywhere on the page | 1–3 ms | jumps straight to an item instead of scrolling screen by screen |
| Navigate + page load | ~270 ms | local page; real sites take longer |
| Wait for the screen to settle | 40 / 100 / 250 ms | none (typing, scroll, find), light (clicks that stay on page), full |
| **Vision** (Qwen3.5-4B), rare | 2.2–2.6 s per look | only for pictures/canvas; loads on first use (4.7 s) |

## Test suite (30 tasks, 1–4 steps each)

| | Morning (JSON output) | Plain lines | Now |
|---|---|---|---|
| Tasks passed | 29/30 | 29/30 | **30/30** (twice in a row) |
| Median task | 3.2 s | 1.5 s | **1.3–1.5 s** |
| Later step: first token | — | 462 ms | **90 ms** |
| "message Frances Allen 9" (long list) | fail, 10 steps | fail, 10 steps | **pass, 3 steps** |

## What changed today, and why it helped

1. **Plain action lines instead of JSON.** `click 7` instead of a 50-token JSON object: actions are ready 3–5× sooner.
2. **Parakeet instead of Whisper.** Same accuracy on 50 spoken commands (WER 10.5% vs 10.1%; 37/50 vs 35/50 exactly
   right), 7× faster (57 vs 415 ms). Live transcription now refreshes every 0.3 s.
3. **Pre-reading the next screen.** After an action, the model would sit idle while waiting for the app (up to 250 ms),
   then spend ~270 ms reading the new screen. Now the screen is read 60 ms in and fed to the model during the wait.
   If the screen changes after that, the early read is simply not used (it must match token for token).
4. **Fixed a cache bug that scrambled the model's memory.** Copying the model's saved state didn't copy a list nested
   inside it, so each request overwrote the saved instructions in 30 of the model's 40 layers. Every command after the
   first ran on a slightly corrupted copy. Cached and fresh runs now give identical answers.
5. **Shorter screens.** Rows are printed once (`Ada Lovelace 1: [1] button "Call" · [2] button "Message"`) instead of
   repeating the row name on every button, and link fragments like `)` are dropped: −40% tokens on lists, −37% on the
   inbox, −11% on GitHub.
6. **`find`.** The model jumps to a named item anywhere on the page (or Mac window) instead of scrolling and counting.
7. **Instant scroll.** No 150 ms animation wait.

## How low can it go

- Instant commands: release → action in **~10 ms** (plus whatever the app itself does).
- Model steps: **~100 ms** is the floor. One token of the 35B model takes ~11 ms, and an action needs 3–10 tokens.
- The rest is the apps themselves: page loads and animations.

## Memory

| Part | RAM |
|---|---|
| Qwen3.6-35B-A3B (4-bit) | ~21 GB |
| Parakeet TDT 0.6B | ~1.2 GB |
| Kokoro | ~0.3 GB |
| Qwen3.5-4B vision (loaded on first look) | ~3 GB |

`VOXDOM_MODEL=mlx-community/Qwen3.5-4B-4bit` cuts the main model to ~4 GB (less accurate: 26/30 on an older version of the suite).

## Model choice

Kept **Qwen3.6-35B-A3B** without downloading more models to test. Reasons:

- It's a mixture-of-experts model: 35B parameters, but only ~3B are used per token. It runs as fast as the 4B model
  while being far more accurate.
- On published agent benchmarks it leads the closest alternative, Gemma 4 26B-A4B: TAU3 67.2 vs 59.0 (Qwen's model
  card); TAU2 81.2 vs 68.2 (Regolo). Gemma also uses ~4B active parameters, so it would be slower per token.
- Screenshot-based GUI agents (GUI-Owl-1.5, UI-Venus) are built for reading pixels. Voxdom reads the accessibility tree
  and the page as text, which is faster and more exact, so they would only help in the vision fallback.
- Speech: switched to Parakeet after testing it against Whisper (above).
