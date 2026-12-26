# Voxdom IPC protocol

The Python engine listens on a Unix domain socket at `~/.voxdom/voxdom.sock`
(mode 0600, inside the user's home, not world-writable `/tmp`). Clients are the
Swift daemon (`voxdomd`) and the `voxdom` CLI. The browser extension has a socket of its own,
`~/.voxdom/browser/browser.sock`: see [extension/README.md](../extension/README.md).

## Framing

Every message is one frame:

```
+--------+----------------------+-------------------+
| type:1 | length:4 (big-endian)| payload: length B |
+--------+----------------------+-------------------+
```

| type | name | direction | payload |
|---|---|---|---|
| `0x01` | JSON | both | UTF-8 JSON object with a `"type"` field |

## Handshake

First frame from a client: `{"type":"hello","role":"daemon"|"cli","version":1}`.
The engine answers `{"type":"hello_ok","model":"...","speech":true}` once the model is loaded (~10 s after it accepts the connection).

## Daemon → engine

| message | meaning |
|---|---|
| `ptt_down {context}` | push-to-talk pressed. `context = {app, bundle, pid, chrome_debug: bool}` |
| `ptt_up {text, stt_ms, reused_live, audio_s, mic_start_ms, heard?}` | key released: run what was said (the daemon transcribes). `heard = {text, changes: [[as heard, name], ...]}`, only if names were put right: the text before that and what was changed, in order. The engine asks before a message goes to such a name. Never logged |
| `dictation {text}` | said with Shift + the talk key: write it at the cursor. Answered with the event `dictated {ok, text, detail}` |
| `text_command {text, context}` | a typed command: run it like a spoken one |
| `inspector {on}` | the Inspector window is open: send the `inspect_*` events |
| `cancel` | stop speaking and cancel the running task |
| `confirm {ok}` | answer to a `confirm_request` (key press in the HUD) |
| `confirm_shown {shown}` | false: a question is held back while the user dictates (its time limit waits); true: it is on screen now |
| `reply {id, ...}` | answer to an engine `request` (below) |

## Engine → daemon requests (native accessibility)

The engine drives native apps through the daemon. Requests carry an `id`; the
daemon answers with `{"type":"reply","id":..., ...}`.

| request | reply |
|---|---|
| `frontmost` | `{context}`: the app in front, as in `ptt_down` |
| `task_app {pid?}` | `{pid, front}`: the app the command is in, and the app in front. A command stays in its app; only its own action moves it |
| `ax_snapshot {pid?, skip_url?, skip_title?}` | `skip_*`: leave out the page the extension reads. `{apps:[running apps], lines:[...], elements:{id:{id,role,name,value,states,context,bounds,sensitive}}, app, window, url}`. `url`: the web page on screen, or "" |
| `ax_action {action}` | `{ok, detail}`. Tools: click, double_click, type, type_submit, key, scroll, select, menu_search, back, open_app, navigate, close_tabs (`ids`: closed one by one, stops at the first that stays open). `open_app` also returns `launched`: the opened app's pid. `type` or `select` on a slider or stepper sets its value. An element that changed or went since the last `ax_snapshot` is looked for again; if it isn't there, nothing is done and `detail` starts with "nothing done:". `find` also scrolls lists that only hold the rows in sight, which can take 10 s |
| `action_begins` | `{ok}`: an action starts outside the daemon (through the extension) |
| `action_over` | `{}`: its result was read; an app coming forward after this is the user's doing |
| `ax_settle {timeout_ms}` | `{ok}` once the focused app's UI is quiet (AXObserver) |
| `ax_shortcuts {pid?}` | `{shortcuts:["Send Meta+Shift+D", ...]}`: every menu command with keys, so the safety check knows what a key press does |
| `ax_selection` | `{text}` selected text in the focused element |
| `ax_replace_selection {text}` | `{ok, detail}` |
| `capture_window {max_width}` | `{png_base64, frame:[x,y,w,h]}` (ScreenCaptureKit) |
| `insert_text {text}` | `{ok, detail}`: writes at the cursor of the app in front; refuses password fields |
| `activate_app {name}` | `{ok}` |

## Engine → clients events

All JSON, broadcast to the daemon and to the CLI that started the request:

- `state {state}`: `idle | listening | reading | thinking | looking | acting | settling | confirm`
- `transcript {text, ms, reused_live}`: final; `text` is "" when nothing was said. `reused_live` = the last live transcript covered everything, so no extra pass was needed
- `action_planned {action, step, target}`: `target` is the element's name, for display · `action_result {ok, detail}`
- `highlight {rect:[x,y,w,h], label}`: screen points, top-left origin
- `confirm_request {reason, rect}` (sent again if the answer wasn't clear) · `confirm_result {ok}` (always follows, also when stopped)
- `speech_delta {text}` · `speech_end`
- `say {utterance, text}`: speak this phrase (the daemon synthesizes it) · `audio_stop {utterance}`
- `names {names}`: names on screen, of apps and of sites, sent when the key goes down so they are heard right. Only to the daemon, never logged
- `inspect_step`, `inspect_text`, `inspect_result`, `inspect_settle`: what the model saw, wrote and got back. Only while the Inspector is open; never saved
- `agent_done {status, speech}` · `error {message}`

## CLI → engine

- `ask {request, target?: "auto"|"browser"|"native", app?: "Notes", auto_confirm?}`
- `confirm {ok}`, `cancel`
