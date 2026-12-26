# Speech-to-text comparison (2026-12-19, M4 Pro 48 GB)

Why: the final transcript sometimes took 3.6–5.9 s in real use. Parakeet ran on the GPU in the
engine and waited in line behind the screen read-ahead that starts when the key is pressed.

Clips: 12 commands like real ones (`lines.txt`) × 3 macOS voices = 36 clips (`clips/`, rebuilt by
`make_clips.sh`, index in `idx.tsv`). Synthetic voices are easier than a real mic: absolute error
rates will be higher in use, the ranking should hold.

"Final" = ms from the end of audio to the final text. "GPU busy" = with `gpuload.py` keeping the
GPU as busy as reading a screen does (in a separate process; inside Voxdom the GPU path also queues).

| Recogniser | WER | Exactly right | Final, GPU idle | Final, GPU busy |
|---|---|---|---|---|
| Parakeet TDT 0.6B v3, GPU (MLX) — old path | 3.7% | 27/36 | 69 ms | 301 ms |
| **Parakeet TDT 0.6B v3, Neural Engine (FluidAudio 0.18.7) — now used** | 4.9% | **29/36** | **37 ms** | **38 ms** |
| …same, locked to Latin letters (`language: .english`) | 4.9% | 29/36 | 37 ms | — |
| Apple SpeechAnalyzer (SpeechTranscriber, `.transcription`) | 8.9% | 21/36 | 77 ms | 50 ms* |
| Parakeet TDT 0.6B v2 (English-only), GPU | 4.3% | 27/36 | 66 ms | — |

\* the GPU load ended partway through Apple's run.

Notes
- Apple: GitHub → "Geethub"/"JitHub", 1.5 → "one. 5", one clip came out as nonsense.
  It can take a list of words to favour (`AnalysisContext.contextualStrings`): see below.
- v3 is multilingual. On a badly rendered clip both Parakeet builds produced Cyrillic; the
  Latin-letter lock prevents that and cost nothing on these clips.
- v2 deleted after this run (no better than v3).
- Not tested: WhisperKit (Whisper large-v3 / turbo on the Neural Engine). Parakeet ranks above
  Whisper on the public Open ASR leaderboard, decodes all at once instead of word by word, and
  doesn't invent text on near-silent clips the way Whisper is known to.

Raw output: `out/` (`out_*` = GPU idle, `load_*` = GPU busy; clip, ms, text).

Run again: `./run.sh` (idle) or `./run.sh --load` (busy GPU). Needs the engine venv and Xcode.

# Favoured words (2026-12-25)

Can the recogniser be told the names Voxdom already knows (on screen, apps, sites)? `names.tsv`: 41 names said in 40
sentences, 14 sentences with a name that is *not* in the list while a similar one is, and 40 ordinary sentences, with
words in the list that sound like something in them ("page": Paige). Each by 4 of 12 synthetic voices: 376 clips. Every
clip has its own list of 10, 50 or 200 words, filled up from `words.txt`. `check.tsv` has 35 other sentences (140 clips),
run only after the rules were settled.

"Made worse": clips with more word errors than the same recogniser had without the list. "Final" is the median (95th
percentile) with 50 words; other programs were using the Mac.

| | Names right, no list | 10 words | 50 | 200 | Ordinary made worse (of 160), 50 words | Similar name made worse (of 56) | Final |
|---|---|---|---|---|---|---|---|
| Parakeet v3, favoured while decoding (`setCustomVocabulary`) | 37% | 55% | 50% | 47% | 15 | 10 | 47 (53) ms |
| Parakeet v3, checked by Parakeet CTC 110M (FluidAudio's boosting) | 37% | 87% | 79% | 75% | 60 | 29 | 51 (86) ms |
| **…same, but words spelled right are never replaced: now used** | 37% | **65%** | **63%** | **61%** | **0** | **2** | 48 (61) ms, without it 36 (41) |
| Apple SpeechTranscriber | 32% | 32% | 32% | 32% | 0 | 0 | 40 (54) ms |
| Apple DictationTranscriber | 27% | 57% | 57% | 54% | 1 | 6 | 66 (348) ms* |

On `check.tsv` the one now used went from 14% to 52 / 44 / 44% of names with 10 / 50 / 200 words, and made none of the 56
ordinary and 20 similar-name clips worse. Unfiltered: 67% with 50 words, 18 and 5 made worse.

\* Apple's clips were fed without waiting, so its times aren't comparable with the table above.

Notes
- Word errors without a list, ordinary sentences: Parakeet 1.2%, Apple 6.9% and 6.8%.
- SpeechTranscriber gave the same scores with every list: it seems to ignore it. DictationTranscriber uses it.
- Weaker favouring while decoding (1.5 or 3 instead of 4.5) did less harm, but then hardly helped (36-41%).
- The rule: a change is made only if macOS's spelling checker doesn't know a word it replaces, or the letters are the same
  ("Code Forces"). It knows common names, so "Hannah" isn't turned into "Anna". Ordinary single words ("Mail") aren't listened for.
- The two similar names made worse were both "Trello", heard right, with only "Tello" in the list.
- Setting up the list takes 8 / 21 / 71 ms for 10 / 50 / 200 words, while the user talks.
- The second model is 98 MB on disk. The test program's own memory stayed under 50 MB with and without it; what the
  Neural Engine uses isn't in that number.
- FluidAudio 0.18.7 (used) and 0.18.8 gave the same scores.
- `brain/soundalike.py` is still needed. Names either written right or matched by it, 50 words: 120 of 164 with it alone,
  103 with the list alone, 128 with both (`check.tsv`: 46, 28 and 49 of 64).

- A name put right may still be someone else's, so a message to it waits for "Did you mean ...?". Counted on the same clips with 50
  words, without and with the list: 21 and 32 of the 160 clips with a name are asked about, 11 and 11 of the 56 with a similar name,
  none of the 160 ordinary ones. The 11 more are all messages to a name that was first written wrong ("Bjorn Helversen").
  `check.tsv`: 15 and 15 of 64, 10 and 10 of 20, none of 56.

Run again: `python3 names.py clips`, `python3 names.py jobs 50`, then `neural-engine/.build/release/fb v3 --jobs out/names50.tsv app`
(or `ctc`, `bias`, `none`) `> out/x.tsv`, or `[PRESET=dictation] FAST=1 ./apple_speech --jobs out/names50.tsv list`, and
`python3 names.py score out/none.tsv out/x.tsv`. `SET=check` for the other sentences.
