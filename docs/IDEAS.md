# Ideas to test later

## Favoured words for speech recognition: built in (2026-12-25)
Names on screen, of apps and of sites are sent to the app at key-down, and what was heard is checked against them in the
audio (`Favoured.swift`, results in bench/stt/RESULTS.md). Heard names that aren't fixed by that are still matched by
sound (`brain/soundalike.py`): both are needed. Left to do:
- A name heard as another ordinary word stays wrong ("vessel tab" for Vercel, "lead code" for LeetCode): replacing words
  that are spelled right did far more harm than good.
- Dictation doesn't use the list: the engine isn't told when it starts, so no names are read.
- Only tried on synthetic voices.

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
