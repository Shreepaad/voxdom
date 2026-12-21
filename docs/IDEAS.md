# Ideas to test later

## Favoured words for speech recognition (the user wants to test this)
Apple's SpeechAnalyzer takes a list of words to favour (`AnalysisContext.contextualStrings`).
Voxdom could fill it at key-down with words it already knows: contact names, app names, the
labels on screen, recent sites. That targets exactly the misses seen in real use ("onechess.com",
"on ISO", "Geethub").
- Apple's recogniser was less accurate than Parakeet without the list (bench/stt/RESULTS.md:
  8.9% vs 4.9% word errors), so the list would have to win that back.
- Parakeet has a similar option: FluidAudio's CTC "vocabulary boosting" (custom terms). Worth
  testing side by side, since Parakeet is the one in use.
- Test: add names/sites to bench/stt/lines.txt, rerun both with and without the list.

Partly covered since 2026-12-21: heard words that aren't English are matched by sound to names on
screen and the model is told (`brain/soundalike.py`). That fixes the choice, not the transcript.

## Keep the screen text live (tabled 2026-12-19)
Instead of asking the app for every element each step, keep the last tree in memory and re-read
only the parts the app reports changed (AXObserver notifications, already used for
`app reported:`). Catch: Chrome/Electron report changes unreliably, so full reads stay as a
backup. Tabled because reads are typically under 50 ms (median 38 ms in real use).

## Rejected: read the screen into the model before the key is pressed (2026-12-19)
Step 1 is already read while the user talks (median 21 tokens left at key-up, first word 0.42 s).
The slow reads are after-action steps (median 405, p90 2,215 new tokens), whose screen doesn't
exist in advance. Constant reading would burn 1-3 s of full GPU per app switch, mostly unused.
