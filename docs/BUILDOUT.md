# Voxdom build-out plan: harnesses and capabilities for doing real things

Written 2026-12-20 after the first real-use sessions on the Neural Engine build. Grounded in the
traces: of 53 voice commands, 11 ended in a question back and 11 were cancelled; 6 of the last 10
worked. Button presses through Accessibility worked every time. The failures were typing into the
wrong field, names the model couldn't resolve, misheard words, and false "done" claims. The
slowest commands were reading huge, constantly changing screens.

Principles (kept from earlier decisions):
- **Generic, not per-app.** Every capability works the same way for every app. No hand-written
  per-app hints or formatting ("in Messages, Enter sends").
- **Through the screen.** Clicks, typing, menus and keys on what's in front, like a person;
  no app scripting or other behind-the-scenes calls (decided 2026-12-20).
- **Code, not prompt rules.** When the model does something wrong, fix what it sees or what an
  action does, and verify effects in code.
- **Local only.** No cloud model, no screen recording to disk.
- **Measured.** Nothing ships without a test that shows it helps and doesn't regress.

---

## Part 1. Testing harness (first, because everything else depends on it)

Problem: today's native-app testing means running commands by hand on your real Mac. Results
depend on what happens to be open, take your keyboard and mouse, and can't be repeated.
Browser tasks have a repeatable suite (41 hand-made pages, 36 real sites, headless); native
apps have none.

### 1.1 A macOS virtual machine for native-app tests
- Run a second macOS in a VM (Apple's Virtualization framework, via Tart or similar). Native-app
  tests run inside it, so they never touch your windows, keyboard or mouse, and every run starts
  from the same saved state.
- The model stays on the host (one copy, on the real GPU). Only the Swift daemon runs in the VM
  and talks to the host engine over a local network socket instead of the Unix socket.
- Costs: one macOS image (~20–30 GB on disk) and ~8 GB RAM while tests run. Apple's licence
  allows two macOS VMs at a time on a Mac.
- The VM gets a test account with test data only: a few fake contacts (Omar Test, Priya Test…),
  test notes, reminders lists, calendar events, folders of files, a test Mail account if possible.
- Snapshot the VM after setup; each test restores the snapshot (seconds with APFS clones).

### 1.2 State checkers instead of judging by eye
Each task declares what must be true afterwards, checked by code, not by the model:
- Apps with scripting support: AppleScript/JXA queries (Notes has a note titled X; Reminders list
  Y contains Z; Calendar has an event at 3 pm; Mail draft to Priya with body …).
- System state: `defaults read` (dark mode, dock settings), `osascript` volume, `pmset`, files on
  disk (`stat`, contents), clipboard.
- Messages: send only to a test contact inside the VM; check the chat database in the VM.
- UI state: the daemon's own Accessibility read of the final screen (window title, selected
  item, field value).
- Every task also checks for **damage**: nothing deleted or sent that wasn't asked for, no
  extra windows left open, no text typed into the wrong field.

### 1.3 Screen fixtures for fast decision tests
- Capture real Accessibility snapshots from the VM (test data only) as fixtures:
  screen text + element list + the correct next action(s).
- Run the model on them offline: hundreds of single-step decisions in a few minutes, no apps
  involved. Catches decision regressions (wrong element, false done, rambling) on every change.
- The 41 hand-made browser pages already work this way. This extends it to native apps.

### 1.4 Determinism
- Greedy decoding in tests (it already is), fixed VM snapshot, fixed window size and position,
  fixed date/time in the VM, network off for native tasks unless the task needs it.
- Each task runs 3 times; a task counts as passing only if all 3 pass ("flaky" is reported
  separately instead of hidden in an average).

### 1.5 What every run reports
Per task and overall: passed / failed / flaky, steps, wall time, model reading and writing time,
wait time, wrong actions, false "done", unnecessary questions, confirmations asked, damage.
Stored as JSON next to the bench results, compared against the previous run automatically.

### 1.6 From real use to tests (the loop)
1. You use Voxdom normally. Traces keep timings and actions (no screen content).
2. Failed or cancelled commands get sorted into a cause:
   speech → knowledge → perception → decision → execution → verification.
3. Each one becomes a VM task or a screen fixture that reproduces it.
4. The fix lands only when that test passes and nothing else regresses.

Exit criteria for Part 1: the native suite runs unattended in the VM, ~60 tasks across
the apps in Part 6, in under 20 minutes, with a single command.

---

## Part 2. The action layer: actions that check their own effect

Problem: actions report "ok" when they asked macOS to do something, not when it happened.
That's how "Pri Yanta" was typed twice into the message box and sent.

### 2.1 Verified actions (each action checks its own result)
| Action | Check after |
|---|---|
| type | the target field's value contains the text; nothing else changed (done for focus, 2026-12-20) |
| type + Enter / key Enter | the field emptied (sent) or the page/window changed; which one is reported |
| click | something reported a change (window, focus, value, selection, URL); "no visible effect" otherwise |
| select | the popup's value is the option |
| open_app | the app is frontmost with a window (reopens one if none, done) |
| navigate | URL changed and the page finished loading |
| scroll | the visible items changed |
The model gets the real outcome ("it stayed in the message box", "nothing changed").

### 2.2 Set values directly where possible
For fields that allow it, set the value through Accessibility (no keystrokes, no focus needed),
then verify. Keystrokes only as a fallback, after the focus check.

### 2.3 Stable element targeting
Element numbers change between reads. Keep an identity per element (role + name + path + app id)
so an action planned on one read still hits the same element after the screen shifts, and refuse
when it's gone instead of hitting whatever now has that number.

### 2.4 Waiting for conditions, not fixed delays
`wait until` window titled X / element Y appears / URL changes / list stops changing, with a
timeout. Replaces fixed settle times; fewer steps where the model re-reads a half-loaded screen.

### 2.5 Working without stealing focus (later)
Pressing buttons and setting values through Accessibility work on background windows. Use that
where possible so you can keep typing elsewhere; bring the app forward only for keystrokes.

---

## Part 3. Perception: what the model sees

### 3.1 Screen size budget
Cap long lists (process tables, file lists, inboxes) at ~30 rows plus "N more rows: use find or
scroll". Activity Monitor's screen was ~7,000 tokens and changed every second, costing 8–11 s
per command. Target: no screen over ~2,500 tokens.

### 3.2 The real page in your own Brave (answer to "why not the DOM for Brave?")

Built 2026-12-20: `extension/` + `engine/voxdom/browser/extension.py`. Tested headless in Brave
(`VOXDOM_EXT_TEST=1 uv run pytest tests/test_extension_live.py`): same page text as the debug port,
typing, choosing options and new tabs work. Not yet tried in your everyday Brave.
Since 0.3.0 the browser connects it to the engine through native messaging and a private socket
(`engine/voxdom/browser/host.py`), instead of a local port.
- The Chrome tests use the DevTools protocol, which only works on a browser started with a debug
  port and a separate profile. Chrome and Brave both refuse it on your everyday profile, so your
  Brave (with your logins) is read through Accessibility instead. Chromium exposes the page there,
  but less completely than the DOM.
- Fix: a small Voxdom browser extension, installed once in Brave (and Chrome/Arc/Edge, all
  Chromium). It reads the page DOM with the same serializer the tests use and talks to the daemon
  over the extension "native messaging" channel. Same page view in tests and real use, your
  profile and logins untouched, no debug port open.
- It also gives reliable page actions: click by DOM element, fill inputs, read video state, wait
  for page load.

Added 2026-12-21: with the extension, the browser's own window (every tab, address bar, menus,
pop-ups) is read through Accessibility next to the page and numbered as one screen. Clicks go to
whichever part the element belongs to. Not yet tried in your everyday Brave.

### 3.3 Text recognition for apps that hide their contents
Apple's Vision text recognition (local, tens of ms) on the window when the Accessibility tree is
thin (Electron apps, canvases, images of text, PDFs as images). Recognized words become clickable
"text at x,y" lines. The vision model stays as the last resort for icons and layout.

### 3.4 Wider context, cheaply
One line each: running apps, other windows of the front app, the frontmost browser tab's URL and
title, Finder's selection, clipboard type. Lets "send this to Omar" or "close the other window"
work without exploring.

---

## Part 4. Working the screen like a person (all apps)

Decided 2026-12-20: Voxdom does things through what's on screen (clicks, typing, menus, keys),
not through app scripting, Shortcuts or other behind-the-scenes calls. If a person could do it by
looking and clicking, Voxdom should; if it isn't on screen, it gets it on screen first.

### 4.1 Finding things that aren't visible
- Scroll a list until the item appears (stop when the list stops changing), instead of giving up.
- Use the app's own search field: type the name, wait for results, pick the match. This is how a
  person finds a contact in Messages or a file in Finder; it replaces a contacts lookup.
- Open menus and submenus (the menu bar is already listed) and context menus.

### 4.2 Common screen patterns, handled in code
Generic mechanics that appear in every app, so the model doesn't have to work them out each time:
dialogs and sheets (find the default and cancel buttons), popovers and dropdowns (open, pick,
check it closed), sidebars + content lists, tabs, search-as-you-type results, text fields that
autocomplete (check what's in the field after typing).

### 4.3 Reading what Accessibility misses
- Text recognition on the window (3.3) for unlabeled or drawn content.
- Icon-only buttons with no label: a small crop sent to the vision model, once per icon, cached.

### 4.4 Speech word list (from docs/IDEAS.md)
Feed the names and labels currently on screen to speech recognition as favoured words, so
"Priyanta" comes out as the name shown in the sidebar.

## Part 5. Doing it reliably and faster

### 5.1 Keys a person would press
Media and volume keys (done), app shortcuts from the menus (already listed), Spotlight
(Cmd+Space, type the app name) to open apps.

### 5.2 Procedures: remember and replay what worked
- Save successful step sequences (element identities, not numbers) per app and request type.
- Next time: replay them, checking each step against the screen; hand back to the model the
  moment the screen differs.
- "Watch me do it once": record your clicks in an app as a procedure.

### 5.3 Not pursued (behind-the-scenes routes)
AppleScript/app scripting, running Shortcuts, Contacts/Calendar APIs, Spotlight file search
APIs, URL schemes. The test harness may still use these to *check* results (Part 1.2), never
to act.


## Part 6. Use cases by app: what "works" means (becomes the native test suite)

Each row: common requests → capabilities needed → how the test checks it.

| App | Common requests | Needs | Check |
|---|---|---|---|
| Messages | message X saying Y; reply to the last message; read my last messages from X; send a photo | search field (4.1), verified typing (2.1), confirmation | chat db in VM has exactly one message, right person, right text |
| Mail | email X about Y; reply/forward; find the email from X about Y; summarize unread | search field, verified typing, read | draft/sent mailbox via AppleScript |
| Calendar | what's next today; add an event; move my 3 pm; invite X | read, popovers/sheets (4.2) | event exists with right time/attendee |
| Reminders | remind me to X at Y; what's on my list; mark X done | verified typing, lists (4.1) | list contents |
| Notes | new note saying X; add to note Y; find my note about Z | search field, verified typing | note body |
| Finder / files | open/find file X; make folder; move X to Y; rename; show downloads | Finder search field, sidebar, verified actions | file system state |
| Browser (Brave/Chrome/Safari) | search X; open site; play video; mute; speed; captions; fill form; read/summarize page; switch/close tab | extension DOM (3.2), media state, read | URL, page state, video state |
| YouTube / Spotify / Music | play X; pause; next; volume; like; add to playlist | media keys, DOM, search field | player state |
| System Settings | dark mode; Wi-Fi; Bluetooth device; display; notifications for app X | Settings search field, toggles | `defaults`, system queries |
| Zoom / Meet / Teams | start/join meeting; mute; share screen; copy invite link; leave | verified clicks, shortcuts line, confirmation | app state via AX |
| Slack / Discord | message channel/person; reply in thread; set status | search/quick switcher, verified typing | sent message visible via AX |
| Terminal / editor | run X; what did that print; open file in editor | existing terminal handling, read | output text |
| Preview / PDFs | summarize this PDF; go to page; highlight | read, OCR (3.3) | answer contains facts |
| Office / iWork | write X into this doc; new slide; format | menus, verified typing | document contents |
| Photos / Maps / FaceTime | find photos of X; directions to Y; call X | search fields, Spotlight (5.1) | app state |

---

## Part 7. The agent loop: deciding well

### 7.1 Check "done" before accepting it
Before the run ends with done, compare the request's parts against what changed (verified action
results + final screen). "Open Crab Rave" with no video opened is not done: go on. Code checks
the obvious cases (a search page is not a video; a draft that's still in the field isn't sent).

Built 2026-12-21, in three parts:
- Text typed and entered but still in its field, or no step that worked: held, from the screen alone.
- Otherwise the model is asked only "has everything visibly happened?" (one token, ~0.2 s) and
  "done" is held when it is over 90% sure it hasn't. Measured at every step of the 41 local tasks:
  1 of 29 finished tasks held, 10 of 34 unfinished steps caught. Of 8 false "done" cases modelled
  on real use it caught 2. Holding at 50% caught more but held 8 finished tasks, and the model then
  redid and undid one. A dedicated decision model could be compared on the same data.
- Each reason is given once per command; the model's second answer stands.

Also built that day: an action that opens another app moves on to that app, and otherwise a command stays in its app,
browser or not, whatever you switch to (FrontFollow); an app's
other windows are listed and can be brought forward; quitting an app you didn't name is refused or
confirmed; giving up on a name while a search field is unused is held once; names speech couldn't
spell are matched by sound to the screen (`soundalike.py`: 6 of 6 model tests, 0 of 6 without).
Tried and dropped: listing the running apps on screen (no difference).

### 7.2 Multi-part requests
Split "open YouTube and play Crab Rave and turn on captions" into parts up front (one short
model call or rules), tick them off, and don't end until all are ticked or one is impossible.

### 7.3 Recovery
When stuck: Escape out of dialogs, go back, reopen the window (done), re-read the whole screen
instead of changes-only, and as a last resort ask with a specific question.

### 7.4 Better questions
When unsure, offer the best guess ("Did you mean message Priyantha 'hello'?") so the answer is a
yes, using the speech recogniser's uncertain words and contact matches.

### 7.5 Start while you're talking, and steering
Act on a safe first step from the live transcript (open the app, go to the site) before you
finish; let new speech mid-task adjust the task instead of restarting it; pause when you touch
the mouse or keyboard.

---

## Part 8. Interface

Done 2026-12-20: startup checklist (models loading), "Reading the screen"/"Thinking"/"Speaking"
states with a timer, no fading while working or talking, full-length answers, draggable card,
clickable confirm buttons, and the card moves itself away from the element being used.

Next: show-me mode (highlight each step and say it, without clicking); a small history of recent
commands on hover; per-step reasons in the card (from the model's why line) when something fails.

---

## Order of work

| Phase | What | Why first |
|---|---|---|
| A | Part 1 (VM + checkers + fixtures), ~20 tasks from Part 6 | can't improve what can't be measured; stops "random" testing |
| B | 2.1 verified actions, 3.1 screen budget, 7.1 done check | the failures seen this week |
| C | 4.1 finding things (scroll, search fields, menus), 4.2 screen patterns, 4.4 word list | most tasks need something not yet visible |
| D | 3.3 text recognition, 4.3 icon labels | apps where Accessibility is thin |
| E | 5.2 procedures, 7.2 multi-part, 7.5 start-while-talking, steering | speed and reliability on repeat tasks |
| F | grow the suite to all of Part 6, then run it on every change | keep it from regressing |

Targets after B–C: native suite ≥ 85% (all 3 runs), zero damage, median command under 6 s.
