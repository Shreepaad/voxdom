#!/usr/bin/env bash
# Download Splash, an optional and faster way to run Voxdom's model (about 1.4 GB with its draft
# model), to ~/.voxdom/splash. Nothing is installed: delete that folder to remove it.
# Then set "llm": "splash" in ~/.voxdom/config.json and restart Voxdom.
set -euo pipefail
VERSION=1.9.1   # also in engine/voxdom/brain/splash.py; splash_addon.py uses names inside it
SHA=67166819ab453bf2ffa222d77ff50bfbe1e08e7b7c54a100a3606fe1c158df94
DRAFT=https://huggingface.co/incoai/Qwen3.6-35B-A3B-DFlash2/resolve/51ef7b6923ad6c14cb1bb41c37a9041446496ab6
DRAFT_SHA=d1f16c0ff85afbe6166fabfae998af3ec16fa11da87da4391b5e0e0a7c796a4d
DIR="${VOXDOM_SPLASH:-$HOME/.voxdom/splash}"
NAME="splash-$VERSION-arm64-macos26"

fetch() {   # url, file, sha256
  curl -fL --progress-bar "$1" -o "$2.part"
  echo "$3  $2.part" | shasum -a 256 -c - >/dev/null || { rm -f "$2.part"; echo "wrong checksum: $1" >&2; exit 1; }
  mv "$2.part" "$2"
}

mkdir -p "$DIR/draft"
cd "$DIR"
if [ ! -d "$NAME" ]; then
  fetch "https://github.com/incoai/splash/releases/download/$VERSION/$NAME.tar.gz" "$NAME.tar.gz" "$SHA"
  tar xzf "$NAME.tar.gz"
  rm "$NAME.tar.gz"
fi
[ -f draft/config.json ] || curl -fsSL "$DRAFT/config.json" -o draft/config.json
[ -f draft/model.safetensors ] || fetch "$DRAFT/model.safetensors" draft/model.safetensors "$DRAFT_SHA"
echo "Splash $VERSION is in $DIR"
