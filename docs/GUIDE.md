# Using Voxdom, and how to break it

Hold **Right Option**, say what you want, let go. The card at the top of the screen shows what it heard,
each step as it happens (spinner → ✓ or ✗), and the result. If it needs your OK, press **Return** (or say "yes");
Start talking when the pill says **Listening** (it shows "Starting mic…" for the moment the mic takes to switch on). **Esc** (or "no") cancels. Pressing Right Option again while it works stops it and listens for a new command.

## What it can do

| Kind | Examples | How it works |
|---|---|---|
| Instant commands | "scroll down", "scroll to the top", "go back", "new tab", "undo", "copy", "paste", "save", "zoom in", "escape", "press enter", "go to github.com", "open Notes", "quit OBS", "close this tab", "next tab", "reopen the last tab", "refresh", "minimize" | Matched by pattern, no model. Fastest (<30 ms). |
| Click / fill | "archive the GitHub email", "sign me up as Ada Lovelace, ada@example.com", "set the country to Germany", "turn on email notifications" | The model reads the screen as a list of numbered elements and picks one. Several fields on one screen are filled in one step. |
| Multi-step | "reply to Alex saying the numbers are attached and send it", "add a new slide titled Roadmap", "message Frances Allen 9" (jumps to it with find) | Step by step: act, re-read the screen, decide again. Up to 12 steps. An action that did nothing or failed twice is refused, so it tries something else instead of looping. |
| Menus | "export this as a PDF", "show the sidebar", "insert a table" (Google Docs/Slides/Sheets) | Uses the app's menu search. |
| Questions | "what's the cart total?", "what menus does this app have?" | Answers from the screen. For pictures/charts it uses the vision model (slower: ~2.5 s). |
| Rewrite selection | select text, then "make this more formal", "fix the grammar", "translate to Spanish" | Replaces the selected text. |
| Apps and tabs | "open Safari", "quit OBS", "switch to tab 2" (also in Brave/Safari) | Fuzzy app names ("chrome", "vs code"). |
| Closing tabs | "close all the AI or ML tabs", "close the recipe ones" | Judges each tab by its title, one at a time, not by a word in it. Asks before closing more than one. |
| Dropdowns | "select Fall 2026", "pick Alaska and Nevada" | Opens the list and picks from it; opening alone doesn't count as done. |
| Whole lists | "archive all the newsletters", "which of these cost under $30?", "find the cheapest one" | Judges every item in the list on its own, also those off screen. Asks once before it changes more than one. |
| Several tabs | "compare my grades tab with my inbox", "open the first three in new tabs" | Reads other tabs without leaving this one (needs the browser extension; without it, it visits each tab). |
| Remembering | "remember that Omar is in Messages", "what do you remember", "forget about Omar" | Kept on this Mac in `~/.voxdom/notes.json`. Also keeps an answer you gave it when it will hold next time. |
| Dictation | hold **Shift + Right Option** and talk | Writes what you say at the cursor, in any app. Drops "um", follows "no wait, six" and "new paragraph". Never in password fields. |
| Conversation | "summarize this paper" → "send that to Omar"; "open the first one"; answering its questions | It remembers your last 6 commands (15 min): what you asked, what it did, said and read. |
| Reading | "summarize this article", "what does the abstract say?", "send Omar the summary" | `read` pulls the full text of the page, PDF or document (also off screen). |
| Searching / creating | "search Spotify for Trophies by Drake", "find LeetCode 426", "make a new Google Doc" | Opens the site's results page or a blank doc directly (about 25 sites). |
| Mouse | "drag this to the folder", "right-click the file", "open settings from the profile menu" (hover), clicking a suggestion that has no button | drag, right_click, hover, click by visible text. |
| Clipboard | "summarize this and copy it", "copy that" | `copy` puts text on the clipboard. |
| System prompts | "click Allow", "don't allow" on location / permission prompts | Reads dialogs from macOS background processes. Granting needs your OK; declining doesn't. |
| Conversation commands | "what can you do", "repeat that", "start over" | Instant, no model. |
| Typing instead of talking | menu bar › Type a Command… (⌘T while the menu is open) | Same as speaking, for quiet places or names it mishears. |
| Terminals | "list the files here" | Types the command. Anything not on the safe list (ls, pwd, cat, git status, …) needs your OK. |

## Safety: what it will stop and ask about

- Sending, buying, deleting, posting, submitting payment: asks first, and shows the target outlined in orange.
- Password and card fields: it never types into them. It tells you to do it yourself.
- Terminal commands other than simple read-only ones: asks first.
- Pressing the key with no speech, or background noise: does nothing.

## Things to try to expose problems

Each of these targets a known weak spot. If one goes wrong, the trace shows why (see "Seeing what happened").

| Try | What could go wrong |
|---|---|
| "click the second result" on a search page | Counting is the model's weakest skill. |
| "message Frances Allen 9" on a long list | Look-alike names; items far off screen (it should use find, not scroll). |
| A long list that loads more as you scroll (Gmail, Slack) | find only sees what the page has loaded; it then has to scroll. |
| "add three new slides" | Repeated actions: it may stop early or do one too many. |
| A command for something not on screen ("open the settings for this repo" on another page) | Should scroll or ask, not guess. |
| Mumble, or say half a sentence and stop | Should say "Sorry, I didn't catch that", not act. |
| Talk right up to the moment you release | The final transcript then takes ~0.4 s more; check it heard the last word. |
| Native apps with weak accessibility (some Electron apps, games) | Few elements visible → it may need the slow vision path. |
| Canvas apps (Figma, Google Slides' slide area) | Contents aren't readable as text; relies on vision. |
| Pages that change while it acts (live feeds, autocomplete) | Batched actions stop when their target disappears; check it re-plans. |
| "Play the first video" on YouTube | Should search YouTube's own box, never invent a link. |
| Rapid commands back to back | The second should wait or cancel the first cleanly. |

## Seeing what happened

- Every command is logged to `~/.voxdom/logs/traces-<date>.jsonl`: transcript, each step's raw model output,
  timings (first token, action ready), what was executed and the result. Text read from the screen and answers
  about it are not saved, only their length.
- `cd ~/Documents/voxdom/engine && uv run voxdom ask "archive the GitHub email"` runs a typed command against the
  debug Chrome (port 9222) and prints each step.
- `uv run voxdom dump` prints exactly what the model sees for the current tab.
- `uv run voxdom eval` runs the test tasks against the local test sites (`eval/sites`) and prints pass/fail and time.
  `--repeat 3` runs each task three times and tells the ones that always fail from the ones that sometimes do. Every whole run adds a line to `bench/scores.jsonl`
  (counts and task ids only); `uv run voxdom eval --compare` shows what was lost and won since the run before it with the
  same task files, `--compare 3 7` compares lines 3 and 7, and `--compare f54347d` compares that commit with the last run.
  Results files work too: `--compare before.json after1.json,after2.json`. The line that starts with "net" says whether the difference
  is more than chance: two runs of the same code usually differ by a few tasks. A task that was edited in between isn't counted.
- The tasks in `eval/tasks/everyday.yaml` are said the way people talk, and not all of them pass. Each lists every change it allows
  on the page (`changed`) and how a person would do it (`by_hand`). `tests/test_everyday.py` does that in a hidden browser without
  the model, and checks that no task passes by doing nothing. Run it after editing tasks or test pages.

## Getting the best results

- Name the thing as it appears on screen: "click Archive on the GitHub email" beats "get rid of that".
- Give all the details in one go: "sign me up as Ada Lovelace, ada@example.com, pro plan".
- Name items exactly as shown ("Q4 budget.xlsx", "Frances Allen 9"): it can jump straight to them even off screen.
- Use the browser for web work: pages read in 2–14 ms and are more complete than macOS accessibility.
- Short commands that match an instant command ("scroll down", "go back", "open Notes") skip the model entirely.
