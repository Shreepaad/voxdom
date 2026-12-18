# Benchmark results

Machine: Apple M4 Pro, 48 GB unified memory, macOS 27. Date: 2026-12-17.
Raw data: `bench/out/*.json`. Re-run: `engine/.venv/bin/python bench/pipeline_bench.py` (all stages) and `voxdom eval`. Full breakdown: `docs/PERFORMANCE.md`.

## LLM (4-bit MLX; original model comparison, JSON output at the time)

Prompts are real pruned trees (inbox ≈ 170 dynamic tokens, form ≈ 200, Wikipedia ≈ 900, GitHub ≈ 1,300).
"Action ready" = time from request to the moment the streamed JSON contains a complete action.

| Model | Mem (peak) | Uncached prefill | Decode | Action ready (median) | Small page | GitHub page | 4/4 correct |
|---|---|---|---|---|---|---|---|
| Qwen3.5-4B | 4.2 GB | 860 tok/s | 82 tok/s | 1.0 s | 0.50 s | 2.0 s | ✅ |
| Qwen3.5-9B | 6.8 GB | 460 tok/s | 49 tok/s | 1.8 s | 0.90 s | 3.7 s | ✅ |
| **Qwen3.6-35B-A3B (MoE)** | 21.5 GB | 950 tok/s | 86 tok/s | **0.95 s** | **0.53 s** | 1.8 s | ✅ |

**Decision:** default model = `mlx-community/Qwen3.6-35B-A3B-4bit`. It is a mixture-of-experts model with
~3B active parameters per token, so it runs as fast as the 4B while being a much larger model. Qwen3.5-4B is
the low-memory fallback (`VOXDOM_MODEL=mlx-community/Qwen3.5-4B-4bit`).

Latency is dominated by tree size: prefill runs at ~950 tok/s, so every 100 tokens of page adds ~0.1 s.
Keeping trees small matters more than model choice.

## Speech

| Stage | Result |
|---|---|
| STT whisper-large-v3-turbo (replaced) | ~420 ms per command (constant: Whisper pads to 30 s windows) |
| TTS Kokoro-82M | 44 ms ("Done."), 74 ms (6 words), 123 ms (11 words) to full audio |

## End-to-end estimate (key release → first action)

STT 0.42 s + tree (prefetched while speaking) 0 s + LLM action-ready 0.5–1.0 s ≈ **0.9–1.4 s** on typical pages,
~2.2 s on very large pages (GitHub). First spoken audio ≈ action time + ~0.1 s.
Measured end-to-end numbers: see Milestone 3 section below once the voice loop runs.

## Eval suite (30 tasks on local sites, Qwen3.6-35B-A3B)

| Variant | single | multi | editor | safety | total | median task |
|---|---|---|---|---|---|---|
| with `thought` (default) | 10/10 | 9/10 | 5/5 | 5/5 | **29/30** | 3.2 s |
| without `thought` | 10/10 | 9/10 | 3/5 | 5/5 | 27/30 | 2.2 s |

The remaining failure (over-filling a form) was fixed by a prompt rule and passes on rerun.
Raw results: `bench/out/eval_35B_thought.json`, `bench/out/eval_35B_nothought.json`.

## Voice loop, measured (simulated daemon, `bench/voice_e2e.py`)

Key release → transcript 0.42–0.45 s → first action 1.6–2.1 s → first audio +0.17 s after the action.
Slower than the 1.5 s target mainly because of the `thought` tokens (~0.3 s) and a slower first
prefill right after transcription (~0.4–0.7 s, under investigation).

## Speculative screen prefill (Qwen3.5-4B, mechanism check)

While the key is held, the engine prefills system prompt + screen + selection into the KV cache;
on release only the "Request: …" line remains. Time to first token, same prompt:

| Screen | prompt tokens | prefilled during speech | first token before → after |
|---|---|---|---|
| inbox (local) | 2310 | 227 | 403 → 129 ms |
| GitHub repo | 3475 | 1392 | 1890 → 106 ms |
| Wikipedia | 2995 | 914 | 2613 → 112 ms |
| editor (local) | 2229 | 146 | 307 → 75 ms |

The token prefix matched in every case. The live engine records `speculative: true` per step in the traces.

## 2026-12-17: plain action lines instead of JSON (35B, screen pre-read)

| Case | JSON: action ready / done | Lines: action ready / done | Tokens |
|---|---|---|---|
| archive the GitHub email | 485 / 672 ms | 106 / 224 ms | 50 → 12 |
| open the issues tab | 586 / 755 ms | 177 / 274 ms | 55 → 13 |
| scroll down | 432 / 540 ms | 94 / 202 ms | 31 → 12 |
| sign up (3 fields) | 509 / 1282 ms | 156 / 470 ms | 100 → 35 |

Eval (30 tasks): 29/30 both ways; median task 3.2 s → 1.5 s. Only failure: longlist-scroll (hits the step limit).

## 2026-12-17: speech-to-text, Whisper vs Parakeet (`bench/stt_accuracy.py`)

50 clips: 25 commands × 6 macOS voices (US/UK/AU/IN), half with background noise at 10 dB SNR.

| Model | Word error rate | Exactly right | Median | p90 |
|---|---|---|---|---|
| whisper-large-v3-turbo | 10.1% | 35/50 | 415 ms | 444 ms |
| **parakeet-tdt-0.6b-v3** | 10.5% | 37/50 | **57 ms** | 71 ms |

Both miss the same hard cases ("cart" → "car", "Frances" → "Francis"); the model usually resolves those against the screen.

## 2026-12-17: pre-reading the next screen + cache fix

| | Before | After |
|---|---|---|
| Later step: new tokens to read | 245 | 20 |
| Later step: first token (median) | 462 ms | 90 ms |
| Eval | 29/30, median 1.5 s | 30/30 (×2), median 1.3–1.5 s |
