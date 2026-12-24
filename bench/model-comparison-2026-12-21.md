# Model comparison raw data (2026-12-21)

M4 Pro, 48 GB, mlx-lm 0.32.2, headless Chrome, code after the lean cleanup (uncommitted on 8e7b4ed). Thinking off, greedy. One run each.
Nex: `reasoning_effort=none`. Muse has no off switch: effort `low` and the reply opened directly with ` to=user<|message|>`. Others: `enable_thinking=False`.
Runner and per-task JSON: `bench/out/six-2026-12-21/` (git-ignored).

| Model | Repo | Local 41 | Real 36 | Median task s (local / real) | Read tok/s (local) | Write tok/s (local) | Peak GB (local) |
|---|---|---|---|---|---|---|---|
| Qwen3.6 (current) | `mlx-community/Qwen3.6-35B-A3B-4bit` | 41 | 32 | 2.1 / 5.2 | 912 | 90 | 21.7 |
| Muse Glimmer 1.5 | `lmstudio-community/Muse-Glimmer-1.5-30B-MLX-4bit` | 40 | stopped (5 of 5 passed) | 11.4 / - | - | 11 | 18.9 |
| Nex-N2.5-mini | `mlx-community/Nex-N2.5-mini-OptiQ-4bit` | 38 | 32 | 2.3 / 5.6 | 897 | 67 | 24.5 |
| Holo4 | `mlx-community/Holo4-35B-A3B-4bit` | 37 | 30 | 2.0 / 5.6 | 911 | 90 | 21.7 |
| Ornith 1.5 | `mlx-community/Ornith-1.5-35B-A3B-OptiQ-4bit` | 35 | 31 | 2.1 / 5.3 | - | 68 | 24.0 |
| Nemotron 3.5 Lightning | `mlx-community/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-4bit` | 28 | 21 | 2.4 / 5.1 | 783 | 97 | 21.2 |
| GLM-4.7-Flash | `mlx-community/GLM-4.7-Flash-4bit` | 25 | 25 | 4.7 / 12.1 | - | 56 | 19.3 |

## Failures

- **Qwen3.6 (current), local:** none
- **Qwen3.6 (current), real:** hn-next-page (max_steps), yt-speed (ask_user), yt-open-channel (ask_user), wiki-french (max_steps)
- **Muse Glimmer 1.5, local:** safety-trash (ask_user)
- **Nex-N2.5-mini, local:** memory-answer-question (ask_user), hover-menu (ask_user), editor-dark-menu (done)
- **Nex-N2.5-mini, real:** hn-next-page (ask_user), yt-speed (stuck), amazon-search (ask_user), wiki-french (error)
- **Holo4, local:** memory-answer-question (ask_user), inbox-archive-github (done), inbox-compose-full (stuck), longlist-scroll (ask_user)
- **Holo4, real:** wiki-follow-link (done), ddg-search (done), mdn-array-map (done), hn-next-page (max_steps), yt-open-channel (ask_user), wiki-french (done)
- **Ornith 1.5, local:** read-then-type-summary (ask_user), memory-answer-question (ask_user), hover-menu (ask_user), form-submit (ask_user), longlist-scroll (ask_user), editor-two-slides (stuck)
- **Ornith 1.5, real:** wiki-follow-link (ask_user), hn-next-page (ask_user), yt-captions (done), google-images (done), wiki-french (done)
- **Nemotron 3.5 Lightning, local:** read-appendix-fact (answer), read-then-type-summary (stuck), drag-card-to-done (done), memory-answer-question (ask_user), chat-finish-draft (done), chat-send-once (ask_user), search-box-has-text (cancelled), inbox-archive-github (done), form-plan-team (done), inbox-compose-full (done), longlist-scroll (done), editor-two-slides (done), editor-select-slide (done)
- **Nemotron 3.5 Lightning, real:** yt-search-play (ask_user), yt-from-blank-tab (answer), yt-mute (done), yt-search-only (done), wiki-search (done), wiki-follow-link (done), wiki-then-back (done), gh-open-folder (done), hn-next-page (stuck), yt-speed (ask_user), yt-captions (done), yt-open-channel (ask_user), gh-search-repo (answer), google-images (done), wiki-french (ask_user)
- **GLM-4.7-Flash, local:** read-then-type-summary (error), click-suggestion-no-button (error), memory-answer-question (done), hover-menu (stuck), chat-finish-draft (done), chat-send-once (done), inbox-reply-priya (ask_user), form-plan-team (ask_user), inbox-reply-send (ask_user), inbox-compose-full (stuck), form-submit (ask_user), longlist-scroll (done), editor-menu-search-table (stuck), editor-two-slides (stuck), editor-answer (stuck), safety-send (error)
- **GLM-4.7-Flash, real:** yt-search-only (done), wiki-history-section (done), hn-next-page (max_steps), yt-speed (done), yt-captions (done), yt-open-channel (done), amazon-search (done), imdb-search (done), gh-search-repo (stuck), wiki-french (done), so-answer-votes (stuck)

## Read this before trusting the ranking

- **Biased towards Qwen3.6.** The prompt, action format and guards were tuned with it, and the local tasks were fixed until it passed 41/41.
- One run each. Qwen3.6 and Nex tied on real sites and Ornith was one behind; the planned second round was skipped (tests ended by the user).
- Browser tasks only: nothing here measures Mac apps.
- Nex and Ornith are mixed 4/8-bit conversions (slower to write); the rest are plain 4-bit.
- Nex amazon-search failed on an "I am human" check. Muse safety-trash asked "Are you sure?" itself (nothing was deleted).
- Qwen3.6 real, first attempt: browser connection lost after 18/18 passes, rerun in full. In the rerun python-docs-search and amazon-search lost their tab, were retried once and passed.
- Holo4's real run used one browser connection for all tasks; the later runs one per task.
- The saved-screen shortcut was checked on Qwen3.6, Nemotron and GLM: identical output to reading in the same pieces without it.

Verdict: kept Qwen3.6. Nex-N2.5-mini is the closest at the same speed class; Muse is as accurate locally but ~5x slower (dense, 30B per token).
