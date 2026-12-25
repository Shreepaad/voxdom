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

## Set the cutoffs again for another model (2026-12-25)
Voxdom asks the model how sure it is and acts on the number: `ENOUGH`, `NOT_AGAIN`, `SURELY_NOT`,
`NOT_MEANT` and `WAS_MEANT` in `brain/agent.py`. They were set with Qwen3.6-35B-A3B 4-bit. Another model, or
another compression of the same one, can judge as well and still give other numbers, and then does too much
or stops too early.
- Seen: both 3-bit versions got 43-44 of 50 on "not doing more than asked", the 4-bit one 47-48. How much of
  that is the cutoffs isn't known.
- Seen: Qwen4 3-bit named three tabs to close and four or five were closed, probably by the yes/no question for each title
  (tab tasks 35 of 45, against 45 of 45). Otherwise it did better than the model in use on longer tasks.
- Test: log those numbers over the restraint and flows tasks for both models, see where finished and
  unfinished steps separate, set the cutoffs there, and run both again. Check on tasks they weren't set with.
- Worth it for a model that is good at everything but restraint, or if 3-bit's 3.6-6.5 GB are needed.

## Keep the screen text live (tabled 2026-12-19)
Instead of asking the app for every element each step, keep the last tree in memory and re-read
only the parts the app reports changed (AXObserver notifications, already used for
`app reported:`). Catch: Chrome/Electron report changes unreliably, so full reads stay as a
backup. Tabled because reads are typically under 50 ms (median 38 ms in real use).

## Rejected: read the screen into the model before the key is pressed (2026-12-19)
Step 1 is already read while the user talks (median 21 tokens left at key-up, first word 0.42 s).
The slow reads are after-action steps (median 405, p90 2,215 new tokens), whose screen doesn't
exist in advance. Constant reading would burn 1-3 s of full GPU per app switch, mostly unused.
