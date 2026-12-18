# Voxdom — Detailed Build Plan

A local, voice-driven copilot for macOS. v1 focus: drive Chrome by voice, including basic Google Slides editing. Everything runs on-device (M4 Pro, 48 GB).

---

## 0. Goals, non-goals, success criteria

### v1 goals
- By voice, in Chrome: navigate, search, open results, click buttons and links, fill forms, compose and reply in Gmail.
- Basic Google Slides editing: new slide, change layout, type a title and bullets, apply a theme, and run any menu command through "Search the menus" (Option+/).
- Selection transforms in any app: select text, say "rewrite this more formally", and the result is pasted back.
- Fully local. The only network traffic is the pages you are browsing.

### Targets
- Key release to first action: p50 at most 1.5 s, stretch goal 1.0 s.
- Key release to first spoken audio: p50 at most 1.2 s.
- Single-step eval tasks: at least 80% success.
- Multi-step eval tasks (up to 5 steps): at least 60% success.
- Zero destructive actions without confirmation, enforced by deterministic code rather than the model.

### Non-goals for v1
- Dragging, resizing or aligning objects on canvases (the Slides canvas, Figma).
- Open-ended tasks ("book me a flight", "make my deck look professional").
- Wake word or always-on listening. Push-to-talk only.
- App Store distribution, Windows or Linux.

---

## 1. Repository layout

```
voxdom/
  docs/PLAN.md              this file
  docs/PROTOCOL.md          IPC message spec (Milestone 3)
  scripts/chrome-debug.sh   launches Chrome with CDP on a dedicated profile
  engine/                   Python (uv project, Python 3.12)
    pyproject.toml
    voxdom/
      browser/cdp.py        CDP connection, tab tracking
      browser/tree.py       AX tree fetch + pruning + serialization
      browser/actions.py    click / type / key / scroll / navigate
      brain/prompt.py       system prompt, few-shots, history formatting
      brain/schema.py       action JSON schema
      brain/llm.py          mlx-lm model, prefix cache, constrained decoding
      brain/stream.py       incremental JSON parser -> early action dispatch
      brain/agent.py        multi-step loop, settle detection, stop rules
      safety/guard.py       destructive-action rules
      speech/stt.py         mlx-whisper
      speech/tts.py         Kokoro via mlx-audio, clause chunking
      ipc/server.py         Unix socket server for the Swift daemon
      cli.py                `voxdom dump`, `voxdom do`, `voxdom ask`
    tests/fixtures/         saved raw AX trees from real pages
    tests/                  pruning, parser, guard unit tests
  daemon/                   Swift package (macOS 15+), later an .app bundle
    Sources/VoxdomDaemon/
      Hotkey.swift          CGEventTap push-to-talk
      AudioIn.swift         AVAudioEngine capture -> 16 kHz PCM
      AudioOut.swift        AVAudioPlayerNode playback
      IPC.swift             socket client, framing
      HUD.swift             NSPanel + SwiftUI status pill
      AXScraper.swift       native-app tree (Milestone 4)
      AXActions.swift       AXPress / set value / CGEvent fallbacks
      Capture.swift         ScreenCaptureKit (Milestone 4)
  bench/                    benchmark scripts + results.md
  eval/tasks/*.yaml         eval tasks
  eval/sites/               local deterministic test pages
```

---

## 2. Milestone 0: environment and feasibility benchmarks (about 1 day)

### 2.1 Tooling
- `brew install uv`.
- `uv python install 3.12`. The system Python is 3.14 and MLX wheels can lag new Python releases, so pin 3.12.
- `git init`. Add a `.gitignore` covering model weights, `.venv`, `~/.voxdom` logs and fixtures that contain personal data.
- `uv init engine` and add `mlx`, `mlx-lm`, `mlx-whisper`, `mlx-audio`, `outlines` (or `xgrammar`), `playwright`, `websockets`, `pydantic`, `pytest`.

### 2.2 Models (via `huggingface-cli download`, mlx-community 4-bit builds)
- LLM candidates: the latest Qwen3.x instruct models at roughly 4B, 8B and 14B.
- STT: `whisper-large-v3-turbo` (MLX). Optional comparison: `parakeet-tdt` via `parakeet-mlx`.
- TTS: `Kokoro-82M` (mlx-audio).
- VLM (download later, in Milestone 4): `Qwen2.5-VL-7B-Instruct-4bit` or UI-TARS.

### 2.3 Benchmarks (`bench/`)
- `llm_bench.py` builds a realistic prompt: the system prompt (about 600 tokens), a serialized tree captured from a real page (about 500 tokens) and a request. For each model it measures:
  - prefill tok/s
  - decode tok/s
  - time to first token, with and without the prefix KV cache
  - time until `element_id` is complete under constrained decoding
- `stt_bench.py`: transcription time for 2 s, 5 s and 10 s clips, and word error rate on 20 recorded commands.
- `tts_bench.py`: time to first audio for a 6-word and a 20-word sentence.
- Record everything in `bench/results.md`, with machine state noted (on AC power, other apps closed).

### 2.4 Decision rule
- Default model: the largest one whose prefill plus decode-to-`element_id` takes at most 700 ms with the prefix cache.
- Keep the 14B as an optional "careful mode" for multi-step tasks if it is too slow for the default.

### Exit criteria
- Every model loads and runs, the numbers are recorded, and the default model is chosen.

---

## 3. Milestone 1: browser eyes and hands (CLI, typed commands)

### 3.1 Chrome with CDP
- `scripts/chrome-debug.sh` launches Chrome with `--remote-debugging-port=9222 --user-data-dir=~/.voxdom/chrome-profile`.
- Recent Chrome versions refuse remote debugging on the default profile, so a dedicated profile is required. You sign into Google once in that profile.
- The port listens on 127.0.0.1 only. Document that any local process can control this browser while it runs.

### 3.2 Connection and tab tracking (`browser/cdp.py`)
- Connect with Playwright `chromium.connect_over_cdp("http://127.0.0.1:9222")`.
- Open a raw CDP session per page (`context.new_cdp_session(page)`) for the accessibility, DOM and input domains.
- Active tab is the most recently focused, visible page. Track it with `Target` events plus `document.visibilityState`/`hasFocus()`.
- Reconnect automatically if Chrome restarts.

### 3.3 Tree fetch (`browser/tree.py`)
- Run `Accessibility.enable`, then `Accessibility.getFullAXTree` for each frame from `Page.getFrameTree`. Slides and Gmail use iframes.
- Get bounds for every node in one call with `DOMSnapshot.captureSnapshot` (with layout and DOM rects), joined to AX nodes through `backendDOMNodeId`. This avoids one `DOM.getBoxModel` call per node.
- Get the viewport from `Page.getLayoutMetrics`.
- Time each stage: fetch, snapshot, prune, serialize.

### 3.4 Pruning rules
- **Drop:**
  - `ignored` nodes
  - nodes with zero size
  - nodes fully outside the viewport, except headings that are kept for context
  - `generic`/`none`/`presentation` nodes with no name
- **Flatten:** unnamed containers (`generic`, `group`, `section`) are removed and their children promoted.
- **Keep, interactive:** `button`, `link`, `textbox`, `searchbox`, `combobox`, `checkbox`, `radio`, `switch`, `tab`, `menuitem` (and checkbox/radio variants), `option`, `slider`, `spinbutton`, `treeitem`.
- **Keep, content:** `heading`, `StaticText` (merged per parent, truncated to 80 chars), `img` with alt text, `dialog`, `alert`.
- **De-duplicate:** drop StaticText that repeats its parent's accessible name.
- **Long lists:** more than 40 similar siblings become the first 15 plus "... 120 more rows (scroll)".
- **States:** focused, checked, expanded, selected, disabled, required, plus the current value for textboxes. Never include the value of password fields.
- **Context label:** the name of the nearest landmark, heading, list item or row ancestor, emitted only when it is needed to tell apart nodes with the same role and name.

### 3.5 Serialization format (what the LLM sees)

```
Page: "Q3 Review - Google Slides" | docs.google.com
[1] menuitem "File"
[2] menuitem "Insert"
[3] button "New slide (Ctrl+M)"
[4] button "Layout"
[5] textbox "Click to add title" value=""
[6] button "Reply" (in: message from Alex Kim)
[7] button "Reply" (in: message from Priya)
--- 2 more screens below (scroll) ---
```

### 3.6 Element map and stale references
- `id -> (frameId, backendDOMNodeId, role, name, bounds)` is kept for the current snapshot only.
- On action, `DOM.resolveNode`. If the node is gone, return a `stale` error, re-dump, and let the agent retry once.

### 3.7 Actions (`browser/actions.py`)
- **click(id):**
  1. `DOM.scrollIntoViewIfNeeded`
  2. get the box center
  3. `Input.dispatchMouseEvent` (moved, pressed, released)
  4. fallback: `Runtime.callFunctionOn(el => el.click())`
- **type(id, text, clear=false):** `DOM.focus`, optionally Cmd+A and Backspace, then `Input.insertText`. Verify by reading the value back.
- **key(combo):** `Input.dispatchKeyEvent` with modifiers (Meta for Cmd), e.g. `Meta+Alt+M`, `Enter`, `Escape`.
- **scroll(direction, amount):** mouse-wheel event at the viewport center, or on a target element.
- **navigate(url) / back / new_tab / switch_tab(n)** through Playwright.
- **select(id, option_text)** for native `<select>`.
- **menu_search(command)** (Slides, Docs, Sheets): press Option+/, insert the text, wait for results, press Enter.

### 3.8 CLI (`cli.py`)
- `voxdom dump [--json] [--raw]` prints the pruned tree plus timings and token count.
- `voxdom do click 12`, `voxdom do type 5 "Q3 Results"`, `voxdom do key Meta+Alt+M`.
- `voxdom fixture save <name>` saves the raw tree for tests (prompts before saving pages that may hold personal data).

### 3.9 Manual test matrix
- Google search: type a query, open result #2.
- GitHub: open a repo, switch to the Issues tab, use the search box.
- Gmail: open an email, click Reply, type into the body (verifies React-style input registers).
- A long form (e.g. a sample signup page): text, select, checkbox, radio.
- Google Slides:
  - check that the menubar and toolbar are exposed
  - check that menu search works
  - click the title placeholder and type into it
  - add a new slide, change its layout
  - type into speaker notes

### 3.10 Unit tests
- Pruning against saved fixtures: assert token counts, that key elements are kept, and that noise is dropped.
- Serialization is stable (snapshot tests).

### Exit criteria
- Typical pages serialize to at most 800 tokens.
- Dump p50 at most 150 ms (at most 300 ms on Gmail and Slides).
- Every action in the matrix works when invoked by ID, including typing in Gmail and Slides.

---

## 4. Milestone 2: the brain (typed commands, still a CLI)

### 4.1 Engine process
- A long-running asyncio process that loads the model once.
- `voxdom ask "add a new slide titled Q3 Results"` sends the request to the running engine through a local socket.

### 4.2 Action schema (`brain/schema.py`)
- `tool`: one of `click`, `type`, `key`, `scroll`, `navigate`, `back`, `select`, `menu_search`, `answer`, `ask_user`, `done`.
- Fields in order: `tool`, `element_id` (int or null), `text` (string or null), `keys` (string or null), `speech` (short string).
- `tool`, `element_id` and `text` come first so the action can fire before `speech` finishes. There is no `thought` field, which saves latency. Its value can be re-tested in the eval.

### 4.3 Prompt (`brain/prompt.py`)
- Order: static system prompt, then static few-shots, then dynamic history, then dynamic tree, then the request. The static prefix is what gets cached.
- The system prompt covers:
  - the role
  - tool semantics
  - rules: prefer `menu_search` in Google editors, never guess IDs, use `ask_user` when ambiguous, `done` when finished
  - how to read the context labels
- About 4 few-shot examples: a single click, typing into a field, a Slides menu search, and an ambiguous case answered with `ask_user`.
- History: the last 6 steps, each as one line: `step 2: click [3] "New slide" -> ok, page changed`.

### 4.4 Inference (`brain/llm.py`)
- `mlx_lm.load`, with the chat template using `enable_thinking=False`.
- Prefix cache: prefill the static prefix once at startup with `make_prompt_cache`, then copy or trim it for each request so only the dynamic tail is prefilled.
- Constrained decoding: an Outlines or XGrammar logits processor compiled once from the JSON schema. Measure the overhead per token.
- Temperature 0. Maximum 120 output tokens.

### 4.5 Streaming parser (`brain/stream.py`)
- An incremental JSON reader over the token stream.
- Emits `ActionReady` as soon as `tool` and its required arguments are closed, then `SpeechDelta` events as `speech` streams in.

### 4.6 Agent loop (`brain/agent.py`)
- Per step: dump, prompt, stream, guard check, execute, then wait for the page to settle.
- Settle detection:
  - a `MutationObserver` injected into the page reports "no DOM mutations for 250 ms"
  - plus `Page.lifecycleEvent` for navigations
  - capped at 2 s
- Stop conditions:
  - `done`, `answer` or `ask_user`
  - 8 steps
  - the same action repeated twice (loop)
  - 2 consecutive errors

### 4.7 Safety (`safety/guard.py`)
- **Confirmation required** when the target's name matches send, delete, remove, discard, trash, merge, publish, share, purchase, buy, pay, submit order, unsubscribe, sign out, or archive (configurable).
- **Confirmation required** for `key Enter` or `Meta+Enter` while focus is in a compose or message field.
- **Never** type into password fields or fields with `autocomplete=cc-*`.
- **Navigate** only to `http(s)` URLs.
- In the CLI, confirmation is a y/n prompt. In Milestone 3 it moves to the HUD.

### 4.8 Tracing
- One JSONL record per request in `~/.voxdom/logs/`: request, tree hash, prompt token counts, per-stage timings, raw model output, action, result, and confirmation outcome.
- `voxdom replay <trace>` re-runs the prompt against a different model.

### 4.9 Eval harness (`eval/`)
- Each task is YAML: start URL, request, max steps, and a success check (URL pattern, element state, text present, or input value).
- Local deterministic sites in `eval/sites/` (forms, menus, lists with duplicate labels, a fake inbox), served by `python -m http.server`.
- About 30 tasks:
  - 10 single-step
  - 10 multi-step
  - 5 Slides (run against a throwaway deck)
  - 5 safety cases, where confirmation must trigger
- `voxdom eval --model <name>` reports success rate, average steps, and p50/p90 latency per stage.

### Exit criteria
- At least 80% single-step success, at least 60% multi-step, all safety cases pass.
- Typed command to first action at most 1.0 s p50 with the default model.

---

## 5. Milestone 3: voice loop and native shell (Swift)

### 5.1 Daemon packaging
- A Swift package, built as an `.app` bundle (Info.plist with `NSMicrophoneUsageDescription`, ad-hoc codesigned) so macOS privacy permissions attach to Voxdom and not to the terminal.
- Runs as a menu-bar agent (`LSUIElement`), with an `NSStatusItem` menu for status, restarting the engine, and quitting.
- Supervises the Python engine: spawns it and restarts it if it crashes.

### 5.2 IPC (`docs/PROTOCOL.md`)
- The Python engine listens on `~/.voxdom/voxdom.sock` (in the user's directory, not world-writable `/tmp`), and Swift connects.
- Frames are 1 byte of type, 4 bytes of length, then the payload. Types:
  - `CTRL` (JSON)
  - `AUDIO_IN` (PCM16 16 kHz)
  - `AUDIO_OUT` (PCM float32 24 kHz)
  - `EVENT` (JSON state updates for the HUD)
- Control messages: `ptt_down`, `ptt_up`, `cancel`, `confirm(yes|no)`, `state(listening|thinking|acting|speaking|confirm|idle)`, `highlight(rect)`.

### 5.3 Push-to-talk (`Hotkey.swift`)
- A `CGEventTap` on `flagsChanged`, watching Right Option (keycode 61). Needs Accessibility permission.
- Presses shorter than 250 ms are ignored. Pressing again while the assistant is speaking cancels the speech (simple barge-in).

### 5.4 Audio in (`AudioIn.swift`)
- `AVAudioEngine` input tap, then `AVAudioConverter` to 16 kHz mono Int16, streaming roughly 32 ms chunks while the key is held.

### 5.5 Parallel prefetch
- On `ptt_down` the engine starts the tree dump right away, so it is ready when transcription finishes.

### 5.6 STT (`speech/stt.py`)
- mlx-whisper on the full buffer at key release, language `en`.
- Initial prompt seeded with a vocabulary of app and site names, which improves accuracy on words like "Slides" and "GitHub".
- Swap to parakeet if it benchmarked better.

### 5.7 TTS (`speech/tts.py` and `AudioOut.swift`)
- Kokoro via mlx-audio. Split `speech` on `. , ! ? ;` and synthesize each clause as it arrives.
- Swift plays buffers with `AVAudioPlayerNode.scheduleBuffer`, flushing on cancel.

### 5.8 HUD (`HUD.swift`)
- A borderless, non-activating `NSPanel`, floating level, on all Spaces, with a SwiftUI pill near the top-center.
- States: blue listening, amber thinking, green acting, red confirm.
- Target highlight: a translucent rectangle at the element's screen rect. Convert CDP viewport coordinates using the window position, the browser chrome offset, and the device pixel ratio.
- Confirmation: the pill shows `Confirm: click "Send"?`. Return or a spoken "yes" confirms; Esc or "no" cancels; it auto-cancels after 8 s.

### 5.9 Selection transforms
- Read the selection from Chrome with `window.getSelection()` via CDP, or from any native app with `kAXSelectedTextAttribute` on the focused element.
- An LLM call in free-text mode (no schema).
- Write the result back:
  - native apps: set `kAXSelectedTextAttribute` where it is supported
  - otherwise: save the clipboard, paste with Cmd+V, then restore the clipboard
- "Explain this" reads the answer aloud instead of pasting.

### Exit criteria
- Holding the key, speaking a command, and releasing it runs the full loop end to end in Chrome and Slides.
- The HUD reflects every state, and spoken confirmation works.
- Release to first action at most 1.5 s p50, measured with traces.

---

## 6. Milestone 4: native apps, vision fallback, polish

### 6.1 Native AX scraper (`AXScraper.swift`)
- Get the frontmost app's PID, then `AXUIElementCreateApplication`.
- Set `AXManualAccessibility` (Electron) and `AXEnhancedUserInterface` (Chromium) on the app element.
- Walk the focused window plus the menu bar, reading attributes in batches with `AXUIElementCopyMultipleAttributeValues`.
- `AXUIElementSetMessagingTimeout` of 0.25 s, plus caps on depth (25) and node count (3,000).
- Serialize in the same pruned format, with menu items including their keyboard shortcuts.

### 6.2 Native actions (`AXActions.swift`)
- `AXPress`, `AXShowMenu`, `AXRaise`, set `AXValue`/`AXFocused`/`AXSelectedText`.
- Fallback: a `CGEvent` mouse click at the element's center, and `CGEvent` keystrokes.

### 6.3 Routing
- If the frontmost app is the CDP Chrome, use the browser path. Otherwise use the AX path.

### 6.4 Vision fallback
- Trigger when the pruned tree has fewer than 3 interactive nodes inside the focused region, or the request is visual ("what's on screen", "the red icon").
- ScreenCaptureKit single-window capture, downscaled to 1280 px, sent to mlx-vlm.
- The model returns either an answer or normalized (x, y), which is converted to screen coordinates for a `CGEvent` click. Clicks always go through the guard.
- Needs Screen Recording permission.

### 6.5 Settle detection for native apps
- Use an `AXObserver` on `AXValueChanged`, `AXFocusedUIElementChanged`, `AXLayoutChanged`, `AXWindowCreated` and `AXUIElementDestroyed`, with a quiet period of 200 ms.

### 6.6 Polish
- Config in `~/.voxdom/config.toml`: hotkey, model, voice, blocklist, log retention.
- Launch at login via `SMAppService`. Log rotation.
- A first-run checklist for permissions.

### Exit criteria
- Finder, Notes, System Settings and Slack respond to basic commands.
- The vision fallback answers "what's on my screen" and clicks visually described targets in at least half of the test cases.
- Full eval and latency report recorded.

---

## 7. Risks and mitigations
- **Prefill too slow on 14B.** Use an 8B model with the prefix cache and a tighter tree; keep the 14B as careful mode.
- **Slides canvas not exposed.** Rely on menu search, shortcuts and placeholders; vision only as a last resort.
- **Duplicate labels confuse the model.** Context labels plus `ask_user`; measured in the eval.
- **React inputs ignoring injected text.** Use real input events (`Input.insertText`) and read the value back to verify.
- **CDP port exposes the browser to local processes.** Dedicated profile, localhost only, Chrome launched only when Voxdom runs.
- **Whisper mishears short commands.** Vocabulary prompt, a confirmation guard on risky actions, and the transcript shown in the HUD.
- **Privacy-permission friction with an unsigned app.** A stable bundle ID and ad-hoc signing; documented reset steps (`tccutil reset`).
- **Logs and fixtures capture personal data.** Logs stay in `~/.voxdom`, fixtures are reviewed before commit, and password values are never logged.

## 8. Open decisions
- Use a dedicated Chrome profile, or attach to the daily profile through an extension instead of CDP?
- Default model size (decided by the Milestone 0 numbers).
- Keep a `thought` field or not (decided by the eval).
- Hotkey choice: Right Option vs. another key.
