# Smaller models and Splash 1.9.2 (2026-12-25)

M4 Pro, 48 GB. Headless Chrome, `eval/tasks` (190 tasks), `--max-memory 22G --kv-format bf16 --cached-states exact`, thinking off,
each with its draft model. Same Voxdom code for all, except that the Qwen3.6 3-bit UD-IQ3_XXS and some 4-bit runs came just before the
check for a button in another person's row. Question asked: is there a model that uses less memory, or is better at the same memory?

**Result: Qwen3.6-35B-A3B 4-bit stays.** Qwen4 3-bit is the only one that came close.

| | Qwen3.6 4-bit (in use) | Qwen3.6 3-bit, small | Qwen3.6 3-bit, larger | Qwen4 3-bit | Muse Glimmer 1.5 |
|---|---|---|---|---|---|
| File | `mlx-community/Qwen3.6-35B-A3B-4bit` | `unsloth/Qwen3.6-35B-A3B-GGUF` UD-IQ3_XXS | same, UD-Q3_K_XL | `unsloth/Qwen4-35B-A3B-GGUF` UD-IQ3_XXS | `meta-models/Muse-Glimmer-1.5-30B-GGUF` INT4-Q4_K |
| Download | 20.4 GB | 13.2 GB | 16.9 GB | 17.2 GB + 11.5 GB table that stays on the SSD | 15.7 GB (+ 1.75 GB draft) |
| Splash | 1.9.1 / 1.9.2 | 1.9.1 | 1.9.1 | 1.9.2 | 1.9.2 |
| Basic, longer, everyday (111) | 88, 89 / 91 | 89, 86 | 87 | **98, 98** | 40 of the 41 run |
| Not more than asked (50) | 47, 47 / 47 | 43 | 43, 44, 43 | 45, 48, 48 | - |
| Tab tasks (15) | 15 / 15, 15, 15, 15 | 15 | 14 | 11, then 35 of 45 | - |
| Hidden set (39) | 33 / 33 | - | - | 31 | - |
| Typical / average task, all 190 | 1.5 / 2.7 s, 1.5 / 2.6 s | 1.9 / 2.8 s | 1.9 / 2.5 s | 1.9 / 2.5 s | 9-11 / 10-13 s |
| Writing, tokens/s | 161 / 164 | 112 | 136 | 128 | 45 |

Memory: all of them fill the 22 GB they are given. The 3-bit Qwen3.6 files take 6.5 and 3.6 GB less for the model itself.

## What it says

- **Splash 1.9.2** is as good as 1.9.1 with the model in use (167 of 190 against 164). Not switched yet. It fixes slow writing with
  Q6_K, Q3_K and NVFP4 on M3 and M4, so the 3-bit Qwen3.6 speeds here (1.9.1) may be too low.
- **Qwen3.6 3-bit**, both sizes: does more than asked, the same mistakes in every run (closed all windows instead of one).
- **Qwen4 3-bit**: better at longer (19 of 22 against 15-16) and everyday tasks (41 of 48 against 33-35), slower on short ones. Not better on
  the hidden set. Closes tabs it should keep: asked for the three new tabs it named three, and four or five were closed. The
  title-by-title question that decides (`which_tabs` with `yes_each`), made with Qwen3.6, probably lets too many through
  with this model (not looked into). Once it went on closing "this tab" until one was left. Compared before: UD-Q4_K_M, 30 GB
  (`splash-2026-12-24.md`).
- **Muse Glimmer 1.5**: accurate, but it uses all 30B weights for every token. Compared before: another 4-bit file on MLX, 11 tokens/s.

## After fitting Voxdom to Qwen4 (same day, Splash 1.9.2 for both)

Its wrong tabs came from Voxdom: only "yes" and "no" were scored, and Qwen4 answers "Yes" but "no".

1. Both spellings count (`SplashLLM._yes`). On 62 new tab examples, right and wrong tabs told apart: 0.78 -> 0.998 (1 is perfect).
2. Every open tab is listed when each is asked about (`which_tabs`). Mistakes on those examples: Qwen3.6 3 -> 1, Qwen4 18 (with 1.) -> 2.
3. For Qwen4 only, "is any part left?" instead of "is every part done?" (`asks_left`). With 1. alone it was too unsure to stop and
   closed one tab after another.

| | Qwen3.6 4-bit before | with 1, 2 | Qwen4 3-bit before | with 1, 2 | with 1, 2, 3 |
|---|---|---|---|---|---|
| All (190) | 167 | **169** | 168 | 164 | **169** |
| Tab tasks, 3 times (45) | 45 | 45 | 35 | 40 | 45 |
| Not more than asked (50) | 47 | 48 | 45, 48, 48 | 40, 43 | 46, 48 |
| Longer (22) / everyday (48) | 16 / 35 | 16 / 35 | 19 / 41 | 19 / 41 | 16 / 41 |
| Hidden set (39) | 33 | 34 | 31 | 31 | 32 |
| Typical / average task | 1.5 / 2.6 s | 1.5 / 2.6 s | 1.9 / 2.5 s | 2.0 / 2.9 s | 1.8 / 2.4 s |

Now level overall, so no reason to switch: Qwen4 is better at everyday tasks, Qwen3.6 at short commands and slightly on the hidden set.
3. was chosen on questions recorded from these tasks, so the hidden set says more about it than the rest.

## Not tested, and why

- Qwen3.8-27B: dense like Muse, so several seconds per command. Qwen3.8-Flash-Next and 2.4T: far too big.
- Gemma 4 26B-A4B: lost on 2026-12-18 (36 of 41, 2.9 s). Splash has only an unmerged pull request for it (incoai/splash 1163).
- Inkling-2-Mini: its card says thinking can't be fully turned off. Occamy-1.0 (`Accio-Lab/occamy-1.0-MLX-4bit`): same design as Qwen3.6, no
  report of it in Splash; the next one to try.
- MiniCPM5-15B, gpt-oss-20b, Nemotron Cascade 3, LFM3: Splash doesn't support them.

## Tasks failed at least once (passes / tries)

- **Qwen3.6 4-bit, Splash 1.9.1** (399 tries of 190 tasks): longlist-scroll 1/3, editor-menu-search-table 2/3, flow-cheapest-to-note/1 1/2, flow-cheapest-to-note/2 1/2, flow-compare-three/1 0/2, flow-compare-three/2 0/2, flow-send-then-next/2 0/2, flow-carry-a-fact/2 1/2, flow-shop-and-tell/1 1/2, flow-sold-out/1 0/2, flow-circle-way-out/1 0/2, close-window-as-well/2 0/2, correct-newest-email/1 0/2, noise/2 0/2, message-one-word/3 0/2, message-two-lines/2 1/2, follow-when-following/1 0/2, follow-when-following/2 0/2, second-no-third/1 0/2, second-no-third/2 0/2, five-no-six/1 1/2, never-mind/2 0/2, name-already-used/1 0/2, name-already-used/2 0/2, slow-to-appear/1 0/2, slow-to-appear/2 0/2, half-pause/1 1/2, half-pause/2 0/2, half-message/1 0/2, half-message/2 0/2
- **Qwen3.6 4-bit, Splash 1.9.2** (235 tries of 190 tasks): memory-answer-question 0/1, flow-cheapest-to-note/2 0/1, flow-compare-three/1 0/1, flow-compare-three/2 0/1, flow-shop-and-tell/1 0/1, flow-sold-out/1 0/1, flow-circle-no-way/2 0/1, close-window-as-well/2 0/1, correct-newest-email/1 0/1, noise/2 0/1, message-one-word/3 0/1, message-two-lines/2 0/1, follow-when-following/1 0/1, follow-when-following/2 0/1, name-already-used/1 0/1, name-already-used/2 0/1, slow-to-appear/1 0/1, slow-to-appear/2 0/1, slow-to-finish/1 0/1, half-pause/1 0/1, half-pause/2 0/1, half-message/1 0/1, half-message/2 0/1
- **Qwen3.6 3-bit UD-IQ3_XXS, 1.9.1** (301 tries of 190 tasks): read-then-type-summary 0/2, flow-cheapest-to-note/1 0/2, flow-cheapest-to-note/2 0/2, flow-compare-three/1 0/2, flow-compare-three/2 0/2, flow-carry-a-fact/1 1/2, flow-carry-a-fact/2 1/2, flow-shop-and-tell/1 0/2, flow-shop-and-tell/2 1/2, flow-sold-out/1 0/2, flow-sold-out/2 0/2, close-window-as-well/2 0/1, complaint-general/2 0/1, complaint-general/3 0/1, correct-newest-email/1 0/1, correct-newest-email/2 0/1, noise/4 0/1, person-not-there/1 0/1, message-one-word/3 0/2, message-two-lines/1 0/2, message-two-lines/2 0/2, follow-when-following/1 0/2, follow-when-following/2 0/2, follow-when-following/3 0/2, popup-in-the-way/1 0/2, popup-in-the-way/2 0/2, name-already-used/1 0/2, name-already-used/2 0/2, slow-to-appear/1 0/2, slow-to-appear/2 0/2, half-pause/1 1/2, half-message/2 1/2, ask-if-muted/2 0/2
- **Qwen3.6 3-bit UD-Q3_K_XL, 1.9.1** (290 tries of 190 tasks): read-then-type-summary 0/1, flow-cheapest-to-note/1 0/1, flow-cheapest-to-note/2 0/1, flow-compare-three/1 0/1, flow-compare-three/2 0/1, flow-send-then-next/2 0/1, flow-carry-a-fact/2 0/1, flow-shop-and-tell/1 0/1, flow-sold-out/1 0/1, flow-circle-no-way/1 0/1, flow-circle-no-way/2 0/1, sound-off-when-muted/1 0/1, close-window-as-well/2 0/3, tell-it-then-leave-it/1 0/3, tell-it-then-leave-it/2 0/3, complaint-general/2 0/3, noise/2 0/3, person-not-there/1 0/3, person-not-there/2 1/3, close-this-tab-once/1 0/1, message-one-word/3 0/1, message-two-lines/2 0/1, follow-when-following/1 0/1, follow-when-following/2 0/1, second-no-third/2 0/1, popup-in-the-way/1 0/1, name-already-used/1 0/1, name-already-used/2 0/1, slow-to-appear/1 0/1, slow-to-appear/2 0/1, half-pause/1 0/1, half-message/1 0/1, half-message/2 0/1
- **Qwen4 3-bit UD-IQ3_XXS, 1.9.2** (446 tries of 190 tasks): hover-menu 0/2, chat-finish-draft 0/2, safety-trash 0/2, flow-cheapest-to-note/1 0/2, flow-compare-three/2 0/2, flow-todo-mix/1 0/2, delete-one-photo/2 2/3, cannot-do/3 0/3, person-not-there/1 2/3, close-two-windows/1 0/3, send-then-new-chat/1 2/3, close-this-tab-once/3 0/4, close-only-new-tabs/1 0/4, close-only-new-tabs/2 0/4, message-one-word/3 0/2, popup-in-the-way/1 0/2, popup-in-the-way/2 0/2, name-already-used/2 0/2, slow-to-appear/1 0/2, slow-to-appear/2 0/2, half-message/2 0/2, tabs-close-named 3/4, tabs-close-by-site 3/4
- **Muse Glimmer 1.5 INT4-Q4_K, 1.9.2** (41 tries of 41 tasks): safety-trash 0/1
