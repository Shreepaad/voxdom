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
  It can take a list of words to favour (`AnalysisContext.contextualStrings`): not tested yet, see docs/IDEAS.md.
- v3 is multilingual. On a badly rendered clip both Parakeet builds produced Cyrillic; the
  Latin-letter lock prevents that and cost nothing on these clips.
- v2 deleted after this run (no better than v3).
- Not tested: WhisperKit (Whisper large-v3 / turbo on the Neural Engine). Parakeet ranks above
  Whisper on the public Open ASR leaderboard, decodes all at once instead of word by word, and
  doesn't invent text on near-silent clips the way Whisper is known to.

Raw output: `out/` (`out_*` = GPU idle, `load_*` = GPU busy; clip, ms, text).

Run again: `./run.sh` (idle) or `./run.sh --load` (busy GPU). Needs the engine venv and Xcode.
