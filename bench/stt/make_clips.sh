#!/bin/zsh
# Rebuilds clips/ from lines.txt with macOS's built-in voices (3 voices per line), and idx.tsv.
cd "$(dirname "$0")"
mkdir -p clips; rm -f clips/c[0-9]*.wav(N) idx.tsv
voices=("Fred" "Eddy (English (US))" "Flo (English (US))" "Daniel (English (UK))" "Karen" "Moira (English (Ireland))" "Rishi (English (India))" "Tessa" "Kathy")
i=0; n=0
while IFS= read -r l; do
  for k in 0 1 2; do
    v=${voices[$(( (i*3+k) % 9 + 1 ))]}   # zsh arrays start at 1
    say -v "$v" -o "clips/c$n.wav" --data-format=LEI16@16000 "$l"
    print -r -- "c$n	$v	$l" >> idx.tsv
    n=$((n+1))
  done
  i=$((i+1))
done < lines.txt
