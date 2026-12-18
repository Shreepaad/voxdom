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

## 2026-12-18: where a step's time goes (eval run with per-step timing)

45 tasks (41 eval tasks, some with 2 commands), 127 s in all:

| Part | Share |
|---|---|
| model (prefill + decode) | 65% |
| waiting for the page to settle after actions | 9% |
| actions themselves, screen reads | 4% |
| one runaway reasoning line ("insert a table", 1,100 tokens) | 12% |
| other | 10% |

Decode runs at 87 tokens/s (the hardware limit for this model); replies are short (median 24 tokens).

Time to first token depends on how much new screen text the model must read:

| new tokens | eval: steps / median | real use: steps / median / share of all wait |
|---|---|---|
| under 100 | 17 / 90 ms | 293 / 209 ms / 19% |
| 100–400 | 76 / 335 ms | 30 / 444 ms / 4% |
| 400–1,000 | 13 / 588 ms | 53 / 973 ms / 12% |
| 1,000–2,500 | 5 / 1.6 s | 56 / 2.6 s / 30% |
| over 2,500 | 0 | 40 / 4.4 s / 35% |

- In real use, the 20% of steps that re-read over 1,000 tokens (big Brave pages after a scroll, click or typing) cause 65% of the wait.
- Checked and rejected: KV checkpoints to resume from the longest unchanged start of the screen. On real pages (Wikipedia, GitHub, Hacker News) consecutive screens share under 5% of their beginning (scrolling changes the first lines and element numbers restart), so there would be almost nothing to reuse.
- Fixed: runaway reasoning lines (1 step in 30; 4–14 s each) are cut at 320 characters, and the model writes its action right away. Eval total 126 s → 117 s.
- Added: per-step `act_wait_ms`, `settle_ms`, `prep_ms`, and `screen_parts` (tokens per top-level screen section, role words only, no content) in traces, to find what makes Brave screens large.
- System-dialog scan: about 2 ms per screen read.

## 2026-12-18: earlier screen + changes (engine/voxdom/brain/screenview.py)

When under 20% of a big screen's lines changed (at least 2,000 characters; not after scrolling or a new page), the model is shown the earlier screen again (still in its memory, via a saved state right after the screen block) plus a short change list. Element numbers stay stable (matched by name), and actions are translated back to the real ids.

Real Wikipedia pages in the test Chrome, the step after typing into the search box:

| | new tokens to read | time to first token |
|---|---|---|
| whole screen (before) | 845–1,172 | 1.2–1.6 s |
| earlier screen + changes | 190–250 | 0.31–0.38 s |

Accuracy: eval 41/41 with the mode forced on for every step (64 of 120 steps used it) and 41/41 with default settings. On the small eval pages it changes nothing: they are under the size threshold and cheap to read whole.

## 2026-12-18: model check

- Qwen4-35B-A3B (Dec 3–4, 2026) is the successor to the current model, in the same size class (about 3B parameters used per token), so it should be similarly fast. It is not runnable yet: mlx-lm 0.32.2 (the newest release) lacks the `qwen4_moe` architecture (open PR #2140). Its 4-bit MLX build is 32 GB (vs about 20 GB now), which is tight on 48 GB.
- Reading speed is set mainly by the number of parameters used per token. Models in the 3B-active class all read at roughly 800–1,000 tokens/s on an M4 Pro. Much faster reading means about 1B-active models, which are noticeably less capable.

## 2026-12-18: small dense model vs current model, same 41 tasks

| Model | Parameters used per token | Passed | Reading speed | Writing speed |
|---|---|---|---|---|
| Qwen3.6-35B-A3B (current) | about 3B (of 35B) | 41/41 | about 720 tok/s | 86 tok/s |
| Qwen3.5-4B (dense) | 4B (of 4B) | 34/41 | about 710 tok/s | 77 tok/s |

Speed is set by the parameters used per token, not the total: the 35B mixture-of-experts reads as fast as a 4B. The 4B failed through judgment (5 unnecessary questions to the user, "I don't see the GitHub email" when it was on screen, 2 stuck), not formatting. The other 31B parameters cost memory (about 20 GB), not time.

## 2026-12-18: alternative models, same 41 tasks, same machine (M4 Pro 48 GB)

All 4-bit MLX, all "mixture of experts" with about 2–4B parameters used per token, thinking off.

| Model | Passed | Median task | Steps per command | Reading speed (big pages) | Writing speed | Memory |
|---|---|---|---|---|---|---|
| **Qwen3.6-35B-A3B (current)** | **41/41** | **1.9 s** | **2.5** | 890–990 tok/s | 85–90 tok/s | 22 GB |
| Gemma 4 26B-A4B (Google) | 36/41 | 2.9 s | 2.6 | 710–770 tok/s | 54 tok/s | 17 GB |
| Nemotron 3 Nano 30B-A3B (NVIDIA) | 33/41 | 3.0 s | 3.8 | 730–770 tok/s | 90 tok/s | 22 GB |
| LFM2.5-24B-A2B (Liquid AI) | 23/41 | 3.8 s | 3.1 | 1,060–1,190 tok/s | 105 tok/s | 15 GB |
| (earlier) Qwen3.5-4B dense | 34/41 | 2.0 s | 2.6 | about 710 tok/s | 77 tok/s | 4 GB |

- Gemma 4: correct but slower everywhere. It uses about 4B parameters per token, and its writing is about 40% slower.
- Nemotron 3 Nano: indecisive. It took 50% more steps, often flipped between near-tied choices (e.g. an email row vs its Archive button), and claimed success on failures.
- LFM2.5 reads about 20% faster but is built to think first. With thinking off its output breaks (invented tags, loops; 23/41). With thinking on it writes 130–400 tokens of deliberation per step (+2–5 s).
- Caveat: the prompt was developed with Qwen. Others might gain a few tasks with tuning, but not enough to close these gaps.

Engine changes made for the test, kept: llm.py closes a reasoning block a template always opens, and clone_cache gives every KV cache type (incl. rotating) its own buffer. Saved-state answers matched from-scratch answers for every model except near-ties (same arithmetic, verified).

## 2026-12-18: real websites (eval/real/*.yaml, 36 tasks, debug Chrome)

Run: `voxdom eval --tasks '../eval/real/*.yaml'` (needs internet; read-only tasks: search, open, play, mute, read).
YouTube, Wikipedia, GitHub, Google, DuckDuckGo, MDN, arXiv, Python docs, Hacker News, Amazon, eBay, IMDb, Apple, BBC, PyPI, npm, Stack Overflow.

| | passed | median task |
|---|---|---|
| first run (20 tasks) | 15/20 | 6.0 s |
| after fixes (20 tasks) | 18/20 | 5.1 s |
| all 36 tasks | 31/36 | 5.2 s |

Bugs found only on real sites, fixed in code:
- `type_submit` was an unknown tool in the Chrome path (every site search failed first).
- Page header dropped the query string (`?p=2`, `?q=`): page 2 looked like page 1.
- Link clicks on pages that switch in place (GitHub) read the old page; now waits up to 1 s for the address, and opens the link's address if the click was dropped (BBC while the page starts up).
- `find` preferred any mention of a word over the heading/link with it.
- YouTube: "Pause (k)" read as "paused" (6 toggles); now the real media state is on screen (`Media: video playing, muted`) and media buttons say what they do.
- Model numbers vs internal numbers in action results ("clicked [14]" for its [47]).
- Reasoning that continues on line 2 (1000+ tokens, 14 s) is cut like line 1.
Still failing (judgment): Wikipedia language switch, "next page" after it already worked (HN), a link that isn't in view (Wikipedia "fungi").

Real Brave usage (54 steps): half the screens had no web page because the read happened while the page was loading (settle ends in the network gap). Now: re-read until the page appears (up to 3 s).
