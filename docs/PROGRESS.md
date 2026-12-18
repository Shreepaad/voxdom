# Voxdom — Progress

High-level status of [PLAN.md](PLAN.md). Updated as work lands.

Legend: ✅ done · 🟡 partial / built but not fully verified · ⬜ not started

## Milestone 0 — Environment & benchmarks
- ✅ Tooling: uv, Python 3.12 venv, git repo, .gitignore
- ✅ Dependencies installed (mlx 0.32, mlx-lm, mlx-audio, parakeet-mlx, websockets; mlx-whisper, outlines and playwright later removed)
- ✅ Model downloads (Qwen3.5-4B/9B, Qwen3.6-35B-A3B, Parakeet TDT 0.6B v3 (replaced Whisper large-v3-turbo), Kokoro-82M; unused models deleted)
- ✅ LLM / STT / TTS benchmarks → [bench/results.md](../bench/results.md)
- ✅ Default model: Qwen3.6-35B-A3B-4bit (MoE, ~0.5–1.0 s to action, 21.5 GB)

## Milestone 1 — Browser eyes & hands
- ✅ Chrome launcher `scripts/chrome-debug.sh` (dedicated profile, CDP on localhost)
- ✅ CDP connection + active-tab tracking (raw websocket client, flat sessions)
- ✅ AX tree fetch + bounds (DOMSnapshot, DPR-corrected, iframes)
- ✅ Pruning + serialization (inline links, sections, context labels, scroll hints, password masking)
- ✅ Actions (click w/ hit-test + DOM fallback, type, key incl. mac editing commands, scroll, navigate, back, select, menu_search, tabs)
- ✅ CLI (`voxdom dump`, `voxdom do`, `voxdom fixture save`)
- ✅ Unit tests on fixtures (tree, guard, keys, stream parser, chunker)
- 🟡 Manual test matrix: Google search, GitHub, Wikipedia, local form/inbox/editor/iframe/controlled-input ✅ · Gmail & Google Slides need a Google sign-in in the debug profile (user step)

## Milestone 2 — Brain
- ✅ Engine server (`voxdom engine`), schema, prompt with few-shots (web + native)
- ✅ Prefix cache (cloned per request) + speculative screen prefill while the user talks. Output is plain action lines (`click 7`), not JSON; constrained decoding removed.
- ✅ Streaming parser / early dispatch
- ✅ Agent loop + settle detection (MutationObserver), loop/stuck detection, ask_user follow-ups
- ✅ Safety guard (risky labels, Enter-in-compose, password fields, URL schemes, risky menu commands)
- ✅ Tracing (`~/.voxdom/logs/traces-YYYYMMDD.jsonl`)
- ✅ Eval harness + 7 local sites + 30 tasks: **30/30 on the targeted reruns, 29/30 full run** (with `thought`)

## Milestone 3 — Voice loop & native shell
- ✅ Swift daemon (`scripts/install.sh` → ~/Applications/Voxdom.app, engine → ~/.voxdom/engine), menu-bar agent, engine supervisor, permissions submenu; push-to-talk verified live
- ✅ IPC protocol ([PROTOCOL.md](PROTOCOL.md)) + socket, both sides; engine side tested with a simulated daemon
- 🟡 Push-to-talk hotkey (CGEventTap, Right Option; Return/Esc captured during confirmation) · needs a live test
- 🟡 STT ✅ engine side (450 ms) · Swift mic capture written, needs a live test
- 🟡 TTS ✅ engine side, streamed to the daemon · Swift playback written, needs a live test
- 🟡 HUD pill + target highlight + confirmation (SwiftUI, non-activating panel) · needs a live test
- 🟡 Selection transforms (`replace_selection` tool; CDP in Chrome, AX + paste fallback natively) · native side needs a live test

## Milestone 4 — Native apps, vision, polish
- 🟡 Native AX scraper + actions + native menu search (`voxdom-ax` test CLI) · built, blocked on Accessibility permission for a live test
- ✅ Routing: debug Chrome (matched by PID) → CDP, any other app → native AX
- ✅ Vision fallback (`look` + `click_point`, Qwen3.5-4B via mlx-vlm; CDP screenshots in Chrome, ScreenCaptureKit natively) · browser path tested
- 🟡 AXObserver settle · written, needs a live test
- 🟡 Config (`~/.voxdom/config.json`), permission menu item · launch-at-login not done

## Log
- 2026-12-17: Repo initialized, environment set up, plan written.
- 2026-12-17 (later): Parakeet STT; next screen pre-fed to the model while the app settles (later steps 462 → 90 ms to first token); fixed prompt-cache copy that let generation overwrite the cached instructions; compact row format for lists; `find` action (browser + native); instant browser scroll; `VOXDOM_TRACE_SCREENS=1`. Eval 30/30 twice.
- 2026-12-17: Plain-line output format (3–5× fewer tokens), batch actions re-find their targets on a fresh screen, dropdown typing becomes select, say-only replies count as answers. Eval 29/30, median 1.5 s. Removed outlines, playwright, llm_bench. Added docs/PERFORMANCE.md and docs/GUIDE.md. Kept Qwen3.6-35B-A3B after a benchmark review (no new downloads).
- 2026-12-17: Native macOS layer moved ahead of the voice loop at the user's request.
- 2026-12-17: Agent loop, engine server, evals (29/30), vision, Swift daemon + AX layer built. Voice loop verified end to end with a simulated daemon (key release → first action ≈ 1.6–2.1 s, first audio ≈ +0.17 s).
- 2026-12-17: Milestone 0 done (benchmarks). Milestone 1 done except signed-in Google apps. Brain core (LLM, schema, prompt, stream parser, guard) built.

- 2026-12-17: Live transcription while the key is held (reused as the final transcript when you stopped talking before releasing). Silence/noise gate + prompt-echo filter: an empty press no longer produces "click, scroll…" commands. New HUD (glass pill, per-phase animations, live words, readable steps, keycap hints, animated highlight). Install layout: ~/Applications/Voxdom.app + ~/.voxdom/engine via scripts/install.sh.

## Needs the user (can't be done from Claude's shell)
- Grant **Accessibility**, **Microphone**, and (for vision in native apps) **Screen Recording** to Voxdom.app, then run it. Live tests of the native layer, push-to-talk, HUD and audio follow from there.
- Sign into Google in the debug Chrome profile to test Gmail and Google Slides.

## Deviations from plan
- Native macOS support was moved forward (built together with Milestone 2) instead of waiting for Milestone 4.
- Reasoning (`why:` line): optional on obvious first steps, forced on later steps (without it the model loses count on repeated actions).
- Vision model: Qwen3.5-4B (natively multimodal, already downloaded) instead of Qwen2.5-VL/UI-TARS.
- Voice requests for messages without dictated content now open the message and ask what to write (ask_user), and the next utterance is treated as the answer.
- CDP via a small custom websocket client instead of Playwright (lower latency, full session control). Playwright is still installed but unused.
- Speech-to-text: switched to Parakeet (57 ms vs 415 ms, same accuracy; see bench/results.md).
- `misaki[en]` extra replaced by explicit deps (its spacy-curated-transformers plugin breaks with torch 2.16).
- Model candidates updated to current releases: Qwen3.5-4B, Qwen3.5-9B, Qwen3.6-35B-A3B (MoE, 3B active) instead of Qwen3 4B/8B/14B.

## 2026-12-17 — fixes from 155 real commands in the traces

- Conversation memory: the last 6 commands (15 min), with what was done, said, answered, and what `look` saw, go in the prompt as "Earlier in this conversation". Replaces the 90 s ask_user-only follow-up.
- New actions, done in code:
  - `click "text"` clicks items that have no id (search suggestions; daemon `click_text`, CDP `click_text`).
  - `quit_app` uses NSRunningApplication.terminate; also an instant command ("quit OBS").
  - `search SITE "words"` and `create "google doc"` build the URLs in `brain/sites.py`.
  - The aliases `reload`, `quit`, `press`… are mapped to real tools.
- Native browser apps (Brave): `switch_tab ID` clicks the tab and `switch_tab N` is Cmd+N; `new_tab` is Cmd+T or opens the URL.
- Repeats are refused instead of ending in "stuck": an action that did nothing on this exact screen, or that failed twice, gets a "refused" result, and the model picks something else.
- Typed text may span lines (essays); the output cap went from 400 to 1200 tokens.
- If the model ends right after `look` without speaking, the look answer is spoken.
- Electron apps (VS Code, Spotify): the first snapshot is retried after 0.6 s if it came back nearly empty.
- Tests: 76, including `tests/test_agent_loop.py` (agent loop replays of real failures with a scripted model).
- Later the same day:
  - Mic: the tap and engine are prepared ahead of time, so the mic itself stays off. The mic starts before anything else on key-down, and the pill says "Starting mic…" until audio arrives. `mic_start_ms` is recorded in the traces.
  - New actions: `read` (full page/PDF/document text; AX text walk or CDP innerText), `drag`, `right_click`.
  - The latest read text stays in the prompt after it scrolls out of the 8-step history. The step limit is now 12.
  - Send confirmations name the recipient and the message ("send "hello" to Omar Reyes in Messages").
  - Tests: 80.
- 2026-12-18: testing pass.
  - New test pages (article, suggestions, drag board, right-click files) and `eval/tasks/capabilities.yaml` (7 tasks). The harness now chains commands with memory (`requests:`), checks spoken answers (`expect_speech:`), and closes leftover tabs between tasks.
  - Bugs found and fixed:
    - `read` JS escaping broke CDP reads.
    - A long `read` cut off before the needed part; now paged with `read more`.
    - Answers and questions written on the action line (`answer: …`) were not spoken or remembered.
    - Invalid element ids now get a hint to click by text.
  - New in the agent:
    - Each step's result says what changed on screen ("gone: …", "new: …", "no visible change", ignoring focus).
    - Repeating an action that already succeeded is not re-run; the model is told it already happened.
  - Tried "why: Done so far:" as the later-step prefix. It over-counted repeated actions (6 slides for "add two"), so it was reverted.
  - Eval: 36/37 twice (all 30 original tasks pass). Remaining failure: "message Grace" with 12 Graces picks one instead of asking which.
- 2026-12-18 (later): capabilities and usability.
  - New actions: `hover` and `right_click`, by element number or by label; `copy` (clipboard).
  - Instant commands: close/next/previous/reopen tab, refresh, minimize, close window.
  - Commands answered without the model: "what can you do", "repeat that", "start over".
  - The screen read now includes dialogs from macOS background processes (location, permission and password prompts), with elements marked `system-dialog`. The guard asks before granting; declining needs no OK.
  - Ambiguous names ("message Grace" with 12 Graces): the first action is held back with the list of matches, so the model asks which one.
  - The invalid-ID hint now uses the same action and the bare label (`hover "Profile"`).
  - Menu bar: "Type a Command…" (sent to the engine as `text_command`) and "Launch at Login" (SMAppService).
  - New eval task: hover-menu. Eval 38/38; the same build earlier ran 37/38 twice before the hover fixes. Tests: 97 Python and 5 Swift.
- 2026-12-18 (fields and double typing), from the real logs ("text Omar Hello" sent three times, another message sent twice to Claude, "transcription modelgithub.com").
  - Typing now looks at the field first, in the browser (CDP) and in native apps (AX):
    - text already there is not typed again;
    - a one-line field (search box, address bar) gets its old text replaced;
    - a message box keeps its draft and the caret moves to the end of it (it used to land at the start of rich-text boxes);
    - after Enter, the result says whether the box emptied ("sent") or still holds the text;
    - `type ID ""` empties a field.
  - Browser clearing never worked: Cmd+A and Enter sent over CDP were dropped whenever Chrome was not the active app. Keyboard actions now turn on focus emulation for the page while they run.
  - Sending the same text twice in one command is refused unless the request says again/twice. The old repeat-typing rule now ignores empty "clear" types. Repeated re-send attempts end as "That's sent." instead of "stuck".
  - The screen text shows up to 300 characters of a field (start and end) instead of 60; long native text areas show their last 200 characters instead of 50.
  - Unit tests no longer write traces into ~/.voxdom/logs (tests/conftest.py).
  - chrome-debug.sh adds --disable-backgrounding-occluded-windows: a covered window ignored clicks.
  - New eval page chat.html with tasks chat-finish-draft, chat-send-once and search-box-has-text. Eval 40/41; the failure was the model-judgment Grace task, which passed in other runs. Tests: 102.
- 2026-12-18 (performance pass). See bench/results.md.
  - Runaway reasoning lines are cut at 320 characters (up to 14 s each before).
  - Fixed: browser screens went blank after scrolling past one window height on pages whose <body> is window-sized (Wikipedia); the body was culled as off screen. Regression fixture: wikipedia_scrolled.
  - When the model only wants to redo an action that already succeeded, the command ends with "I did that, but I don't see a change on screen" instead of "stuck".
  - The ambiguity note says when more matches may be off screen, so the question doesn't offer only the visible ones.
  - Traces gain act_wait_ms, settle_ms, prep_ms, reasoning_cut and screen_parts (sizes only).
  - Dead-code scan (vulture plus Swift reference counts): nothing unused besides a few stats fields.
  - Eval 41/41, median task 1.8 s. Tests: 106 Python, 6 Swift.
- 2026-12-18 (changes-only screens). New brain/screenview.py: on big screens with small changes, the model sees the earlier screen (kept in its memory through a saved state after the screen block in llm.py) plus a change list. Element numbers stay stable. Re-reading after typing on a big page went from 1.2–1.6 s to 0.35 s. Eval 41/41 (default and forced on). Tests: 111. Qwen4-35B-A3B checked: not supported by mlx-lm yet (PR #2140), 32 GB.
- 2026-12-18 (model comparison). 41 tasks on Gemma 4 26B-A4B (36/41, 2.9 s), Nemotron 3 Nano 30B-A3B (33/41, 3.0 s), LFM2.5-24B-A2B (23/41, 3.8 s) vs Qwen3.6-35B-A3B (41/41, 1.9 s). Keeping Qwen3.6. Downloaded models deleted. llm.py: closes forced reasoning blocks; clone_cache handles rotating caches.
- 2026-12-18 (real sites, repeats, inspector). Real-website suite eval/real/ (36 tasks, 31 pass); `voxdom eval --via-engine APP` sends tasks through a running Voxdom (accessibility path). Fixes from real usage and real sites: wait for pages still loading (Brave half-blank screens), repeat guards (a click that worked, the same thing a third time, back, scrolling back and forth, toggles by position), menu_search whole words + whole-menu listing, type_submit in Chrome, URL query in header, link-click wait/fallback, find prefers headings/links, media state line, line-2 rambling cut. Inspector window (menu: Show Inspector, ⌘I) shows the prompt, live output, unsure tokens with runner-ups, action results and timings (live only). HUD restyled. Tests: 120 Python, 12 Swift; eval 41/41.
