# Voxdom

A local voice copilot for macOS. Hold Right Option, say what you want, and it acts in the app in front of you. It works in native Mac apps through the Accessibility API and in Chrome through the DevTools Protocol. Everything runs on-device: [Splash](https://github.com/incoai/splash) runs the main model, MLX the vision model.

> **Experimental. It controls your computer.** Voxdom clicks, types, sends messages and closes things in your real apps and accounts, and it sometimes gets things wrong. It asks before actions it recognises as risky, but don't rely on that to catch everything. Watch what it does, press **Esc** to stop it, and use it at your own risk.

- Plan: [docs/PLAN.md](docs/PLAN.md) · Progress: [docs/PROGRESS.md](docs/PROGRESS.md) · Protocol: [docs/PROTOCOL.md](docs/PROTOCOL.md)
- Benchmarks and evals: [bench/results.md](bench/results.md)

## Layout

| Path | What |
|---|---|
| `engine/` | Python (uv, 3.12): models, agent loop, browser layer, socket server |
| `daemon/` | Swift: menu-bar app (`voxdomd`), Accessibility layer, push-to-talk, audio, HUD; `voxdom-ax` test CLI |
| `eval/` | Local test sites and eval tasks |
| `bench/` | Benchmark scripts and results |
| `scripts/` | `install.sh` (build + install), `chrome-debug.sh` |

## Quick start

```bash
cd engine && uv sync          # dev environment (first run downloads ~25 GB of models)
cd .. && ./scripts/install.sh # build + install, then opens Voxdom
```

Where things go:

| Path | What |
|---|---|
| `~/Applications/Voxdom.app` | the installed menu-bar app (open it from Spotlight) |
| `~/.voxdom/engine/` | the installed Python engine (its own venv) |
| `~/.voxdom/config.json` | how the app starts the engine |
| `~/.voxdom/logs/` | `engine.log`, request traces |
| `~/.voxdom/state/daemon.json` | the app's current permission status |
| `daemon/.build/`, `engine/.venv/` | build output and dev environment (gitignored) |

After changing code: `scripts/install.sh engine` (Python), `scripts/install.sh app` (Swift), or no argument for both. The app restarts on its own.
The app is signed with your Apple Development certificate (Xcode › Settings › Accounts), so permissions survive reinstalls.

On first launch, grant Voxdom these in **System Settings → Privacy & Security**:
- **System & App Protection Override** (called Accessibility before macOS 27): reads and operates apps, and enables the Right Option key. On macOS 27.0–27.2 it's called Device Control and Data Access.
- **Microphone**
- **Screen Recording**: optional, only for the vision fallback in native apps

The Voxdom menu-bar icon → **Permissions** shows what is currently granted.

**Use:** hold **Right Option**, speak, release. **Esc** stops. When it asks to confirm a risky action (Send, Delete, Buy, or a terminal command that changes things), press **Return** or say "yes"; press **Esc** or say "no". Saying something else ("no, send it to Omar instead") cancels it and does that. Hold **Shift + Right Option** to dictate: what you say is written at the cursor. "Remember that …" keeps something for next time.

### Browser mode (faster and richer for web pages)

```bash
./scripts/chrome-debug.sh        # a separate Chrome with its own profile and the DevTools port on localhost
```

When that Chrome is in front, Voxdom reads pages over CDP. Any other app, including your normal Chrome, goes through the Accessibility API.

## Developer commands

```bash
cd engine
uv run voxdom dump                          # pruned tree of the active debug-Chrome tab
uv run voxdom do click 12                   # act on an element from the last dump
uv run voxdom ask --local "reply to Priya"  # run the agent in-process (typed)
uv run voxdom engine                        # run the engine server
uv run voxdom ask "open the issues tab"     # send to a running engine
uv run voxdom ask --app Notes "new note"    # native app (needs the daemon running)
uv run voxdom eval                          # the local eval tasks (needs debug Chrome + test server below)
python -m http.server 8765 -d ../eval/sites # test sites for the eval
uv run pytest -q

cd ../daemon && swift build
.build/debug/voxdom-ax check                # permission status
.build/debug/voxdom-ax dump --app Finder    # native tree
.build/debug/voxdom-ax do --app Notes menu_search "New Note"
```

Environment variables:
- `VOXDOM_MODEL` (default `mlx-community/Qwen3.6-35B-A3B-4bit`, ~24 GB; another model also needs its own Splash draft model)

## Privacy

- **Models:** run locally. The engine runs with `HF_HUB_OFFLINE=1`.
- **Logs:** request traces (what you asked, the actions, timings) are stored in `~/.voxdom/logs`; page text and answers about it are not saved. Password field values are never read or logged.
- **Browser extension:** the browser connects it to Voxdom through a private socket in your home folder. It runs only the commands Voxdom uses.
- **Debug Chrome:** its DevTools port listens on 127.0.0.1 only, but any local process can control that browser while it runs.

## License

Voxdom is licensed under the [MIT License](LICENSE).
Externally downloaded models, runtimes, and dependencies (such as Splash, Qwen, and FluidAudio) remain under their own licenses.
