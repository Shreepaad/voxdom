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
