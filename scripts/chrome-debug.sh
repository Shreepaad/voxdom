#!/usr/bin/env bash
# Launch Chrome with the DevTools Protocol enabled on a dedicated profile.
# Chrome refuses remote debugging on the default profile, and a separate
# profile also keeps the debug port away from your everyday browsing.
#
# WARNING: while this Chrome is running, any local process can control it
# through 127.0.0.1:${PORT}. Quit it when you are not using Voxdom.
set -euo pipefail

PORT="${VOXDOM_CDP_PORT:-9222}"
PROFILE="${VOXDOM_CHROME_PROFILE:-$HOME/.voxdom/chrome-profile}"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# --headless: for evals. No window, so tests never take your keyboard or mouse. Clicks and
# typing go through DevTools input events either way. Uses its own profile, and a normal
# user agent (some sites block "HeadlessChrome"). Compare scores only between runs made
# the same way.
EXTRA=()
if [ "${1:-}" = "--headless" ]; then
  shift
  PROFILE="${VOXDOM_CHROME_PROFILE:-$HOME/.voxdom/chrome-eval}"
  ver=$("$CHROME" --version | awk '{print $3}')
  EXTRA=(--headless=new --window-size=1280,900
         "--user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${ver%%.*}.0.0.0 Safari/537.36")
fi

if curl -s "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
  echo "Chrome debug endpoint already up on port ${PORT}"
  exit 0
fi

mkdir -p "$PROFILE"
"$CHROME" \
  --remote-debugging-port="$PORT" \
  --remote-debugging-address=127.0.0.1 \
  --user-data-dir="$PROFILE" \
  --no-first-run \
  --no-default-browser-check \
  --disable-backgrounding-occluded-windows \
  ${EXTRA[@]+"${EXTRA[@]}"} \
  "$@" >/dev/null 2>&1 &

for _ in $(seq 1 50); do
  if curl -s "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
    echo "Chrome debug endpoint up on port ${PORT} (profile: ${PROFILE})"
    exit 0
  fi
  sleep 0.1
done
echo "Chrome did not open the debug port" >&2
exit 1
