# Voxdom IPC protocol

The Python engine listens on a Unix domain socket at `~/.voxdom/voxdom.sock`
(mode 0600, inside the user's home, not world-writable `/tmp`). Clients are the
Swift daemon (`voxdomd`) and the `voxdom` CLI.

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
| `0x02` | AUDIO_IN | client → engine | PCM16 little-endian, 16 kHz, mono |
| `0x03` | AUDIO_OUT | engine → daemon | 4-byte utterance id (BE) + float32 LE, 24 kHz, mono |

## Handshake

First frame from a client: `{"type":"hello","role":"daemon"|"cli","version":1}`.
The engine answers `{"type":"hello_ok","model":"...","speech":true}`.

## Daemon → engine

| message | meaning |
|---|---|
| `ptt_down {context}` | push-to-talk pressed. `context = {app, bundle, pid, chrome_debug: bool}` |
| AUDIO_IN frames | mic audio while the key is held |
| `ptt_up` | key released: transcribe and run |
| `cancel` | stop speaking and cancel the running task |
| `confirm {ok}` | answer to a `confirm_request` (key press in the HUD) |
| `reply {id, ...}` | answer to an engine `request` (below) |

## Engine → daemon requests (native accessibility)

The engine drives native apps through the daemon. Requests carry an `id`; the
daemon answers with `{"type":"reply","id":..., ...}`.

| request | reply |
|---|---|
| `task_app {pid?}` | `{pid, front}`: the app the command is in, and the app in front. A command stays in its app; only its own action moves it |
| `ax_snapshot {pid?, skip_url?, skip_title?}` | `skip_*`: leave out the page the extension reads. `{apps:[running apps], lines:[...], elements:{id:{id,role,name,value,states,context,bounds,sensitive}}, app, window}` |
| `ax_action {action}` | `{ok, detail}`. Tools: click, double_click, type, type_submit, key, scroll, select, menu_search, back, open_app, navigate |
| `action_begins` | `{ok}`: an action starts outside the daemon (through the extension) |
| `action_over` | `{}`: its result was read; an app coming forward after this is the user's doing |
| `ax_settle {timeout_ms}` | `{ok}` once the focused app's UI is quiet (AXObserver) |
| `ax_selection` | `{text}` selected text in the focused element |
| `ax_replace_selection {text}` | `{ok, detail}` |
| `capture_window {max_width}` | `{png_base64, frame:[x,y,w,h], scale}` (ScreenCaptureKit) |
| `activate_app {name}` | `{ok}` |

## Engine → clients events

All JSON, broadcast to the daemon and to the CLI that started the request:

- `state {state}`: `idle | listening | transcribing | thinking | acting | settling | speaking | confirm`
- `partial_transcript {text}`: live, every ~0.5 s while the key is held (silence never produces one)
- `transcript {text, ms, reused_live}`: final; `text` is "" when nothing was said. `reused_live` = the last live transcript covered everything, so no extra pass was needed
- `action_planned {action, step, target}`: `target` is the element's name, for display · `action_result {ok, detail}`
- `highlight {rect:[x,y,w,h], label}`: screen points, top-left origin
- `confirm_request {reason, rect}` · `confirm_result {ok}`
- `speech_delta {text}` · `speech_end`
- `audio_start {utterance}` / AUDIO_OUT frames / `audio_end {utterance}`
- `agent_done {status, speech}` · `error {message}`

## CLI → engine

- `ask {request, target?: "auto"|"browser"|"native", app?: "Notes", auto_confirm?}`
- `confirm {ok}`, `cancel`
