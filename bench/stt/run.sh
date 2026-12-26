#!/bin/zsh
# Runs every recogniser on clips/, writes out/*.tsv and prints the scores.
# Usage: ./run.sh            (GPU idle)
#        ./run.sh --load     (with the GPU kept busy, like Voxdom reading a screen)
set -e
cd "$(dirname "$0")"
here=$PWD; tag=out; [ "$1" = "--load" ] && tag=load
clips=(${(f)"$(ls clips/c[0-9]*.wav | sort -V)"})
( cd neural-engine && swift build -c release --disable-keychain 2>&1 | tail -1 )
[ -x apple_speech ] || swiftc -O -parse-as-library apple_speech.swift -o apple_speech
if [ "$tag" = load ]; then ( cd ../../engine && uv run python "$here/gpuload.py" 400 & ); sleep 5; fi
EN=1 neural-engine/.build/release/fb v3 $clips > out/${tag}_ane_v3_en.tsv 2>/dev/null
./apple_speech $clips 2>/dev/null > out/${tag}_apple.tsv
pkill -f "$here/gpuload.py" 2>/dev/null || true
python3 wer.py idx.tsv out/${tag}_*.tsv
