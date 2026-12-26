#!/usr/bin/env bash
# Build and install Voxdom.
#
#   repo (this folder)          source only
#   daemon/.build/              Swift build output (gitignored)
#   ~/Applications/Voxdom.app   the installed menu-bar app
#   ~/.voxdom/engine/           the installed Python engine (its own venv, non-editable)
#   ~/.voxdom/config.json       tells the app how to start the engine
#   ~/.voxdom/logs, state/      logs, traces, last tree
#   ~/.voxdom/browser/          the socket the browser extension is connected to
#   ~/Library/Application Support/<browser>/NativeMessagingHosts/dev.voxdom.browser.json
#                               tells each browser how to start the program that connects it
#
# Nothing the app runs lives in ~/Documents, so macOS doesn't need to grant folder access.
# The app is signed with your Apple Development certificate when there is one, so
# its permissions survive reinstalls.
#
# usage: scripts/install.sh            build + install both, restart Voxdom if running
#        scripts/install.sh engine     reinstall just the engine (after Python changes)
#        scripts/install.sh app        rebuild just the app (after Swift changes)
#        scripts/install.sh --fresh    also forget every macOS permission Voxdom had, so it asks again
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FRESH=false
ARGS=()
for a in "$@"; do [ "$a" = "--fresh" ] && FRESH=true || ARGS+=("$a"); done
WHAT="${ARGS[0]:-all}"
HOME_DIR="$HOME/.voxdom"
ENGINE_ENV="$HOME_DIR/engine"
APP_DEST="$HOME/Applications/Voxdom.app"
BUNDLE_ID="dev.voxdom.daemon"

install_engine() {
  echo "==> Splash (runs the model)"
  "$ROOT/scripts/get-splash.sh"
  echo "==> engine → $ENGINE_ENV"
  UV_PROJECT_ENVIRONMENT="$ENGINE_ENV" uv sync --project "$ROOT/engine" --frozen --no-dev --no-editable --reinstall-package voxdom --quiet
  mkdir -p "$HOME_DIR/logs" "$HOME_DIR/state"
  # Point the app at the installed engine, keeping any other settings.
  python3 - "$HOME_DIR/config.json" "$ENGINE_ENV/bin/voxdom" <<'PY'
import json, os, sys
path, exe = sys.argv[1], sys.argv[2]
cfg = json.load(open(path)) if os.path.exists(path) else {}
cfg["engine_command"] = [exe, "engine"]
cfg.setdefault("autostart_engine", True)
json.dump(cfg, open(path, "w"), indent=2)
PY
  # Lets the browser extension reach the engine: one small file in each browser's own folder.
  "$ENGINE_ENV/bin/python" -I -m voxdom.browser.host install
}

install_app() {
  echo "==> app → $APP_DEST"
  cd "$ROOT/daemon"
  # --disable-keychain: packages are public; never ask for your GitHub login
  swift build -c release --disable-keychain --product voxdomd
  local bin stage identity
  bin="$(swift build -c release --disable-keychain --show-bin-path)"
  stage="$ROOT/daemon/.build/Voxdom.app"
  rm -rf "$stage"
  mkdir -p "$stage/Contents/MacOS" "$stage/Contents/Resources"
  cp "$bin/voxdomd" "$stage/Contents/MacOS/voxdomd"
  cp "$ROOT/daemon/Resources/Info.plist" "$stage/Contents/Info.plist"
  identity=$(security find-identity -v -p codesigning | awk -F'"' '/Apple Development|Developer ID Application/ {print $2; exit}')
  if [ -n "$identity" ]; then
    codesign --force --sign "$identity" --identifier "$BUNDLE_ID" "$stage"
  else
    echo "note: no Apple Development certificate (Xcode › Settings › Accounts); signing ad-hoc,"
    echo "      so macOS permissions will need re-granting after each reinstall"
    codesign --force --sign - --identifier "$BUNDLE_ID" "$stage"
  fi
  mkdir -p "$HOME/Applications"
  rm -rf "$APP_DEST"
  cp -R "$stage" "$APP_DEST"
}

running() { pgrep -f "Voxdom.app/Contents/MacOS/voxdomd" >/dev/null; }

was_running=false
running && was_running=true

case "$WHAT" in
  engine) install_engine ;;
  app)    install_app ;;
  all)    install_engine; install_app ;;
  *) echo "usage: $0 [all|engine|app]"; exit 2 ;;
esac

if $was_running; then
  echo "==> restarting Voxdom"
  pkill -TERM -f "Voxdom.app/Contents/MacOS/voxdomd" || true   # the app stops its engine too
  for _ in $(seq 1 20); do running || break; sleep 0.5; done
fi
if $FRESH; then
  echo "==> clearing Voxdom's macOS permissions (it will ask again)"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP_DEST" 2>/dev/null || true
  tccutil reset All "$BUNDLE_ID" || true
fi
if $was_running || [ "$WHAT" != "engine" ]; then
  open "$APP_DEST"
fi
echo "done. Logs: $HOME_DIR/logs/engine.log"
echo "Browser pages: install the extension once per browser (brave://extensions or chrome://extensions,"
echo "  Developer mode on, Load unpacked: $(cd "$(dirname "$0")/.." && pwd)/extension)"
echo "  Already installed? After an update, press the reload button on its card there."
