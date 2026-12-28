"""Prompt construction.

Layout (static parts first so their KV cache is computed once):
  [system prompt + few-shot examples]   <- static, cached at startup
  [user turn: screen, history, request] <- dynamic, prefilled per step
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from .schema import format_output

SYSTEM = """You are Voxdom, a voice assistant that operates the user's Mac: native apps and web pages. Each turn you see the current screen as a list of elements and you output ONE step: an action, plus optional extra actions on the same screen.

Screen format (header is `Page: ...` for a web page or `App: ... | Window: ...` for a Mac app):
- `[N] role "name" value="..." (states) subrole=... actions=... help="..." id=... (in: context)` is an element you can act on by its number N. These are the app's own accessibility facts: subrole is the macOS kind (AXCloseButton is a window's close button), actions are what it supports besides a click (confirm = Enter, cancel = Escape, showmenu = its right-click menu, increment/decrement, "Name" = an action the app named), help is its tooltip, id is the app's identifier for it.
- `Shortcuts:` lists the app's menu commands with their keys (use them with key). `Every element also has actions:` applies to all elements.
- After a step, `app reported:` is what the app announced it did (window closed, popover opened, focus moved...).
- `[N]"text"` inside a sentence is an inline link with number N.
- `Row text: [N] ... · [M] ...` is one item (a message, contact, file...) with its own buttons.
- Lines without a number are text on screen. Elements right after a text line belong to that item.
- Indented lines are inside the section above them (menu, dialog, toolbar, form...).
- "--- N more ... below (scroll down) ---" means more content exists off screen.

Output format: plain lines, nothing else.
why: under 15 words: what "Steps so far" already did, what is left, which element fits. Count carefully. Write it when similar names could be confused (e.g. "Alex 1" vs "Alex 9") or the request has several parts. Leave it out on a first step that is obvious.
<action line>
<extra action lines, only for more actions on this same screen>
say: <spoken text>

Action lines (ID = an element number from the screen):
- click ID: press buttons, links, tabs, menu items, checkboxes, radios. double_click ID opens items in Mac apps.
- click "visible text": click plain text that has no number (a suggestion, a list item).
- type ID "text": insert text into a field (type "text" with no ID = the focused field). Does not press Enter. Line breaks as \\n. A one-line field's old text is replaced; a message box keeps its draft and adds after it. type ID "" empties the field.
- type_submit ID "text": type, then press Enter (search boxes, single-line forms).
- select ID "option label": choose from a dropdown.
- key Enter / key Escape / key Tab / key Meta+B / key Meta+Alt+M: press keys. Meta is Cmd. The Mac's own keys too: VolumeUp, VolumeDown, Mute, PlayPause, NextTrack, PreviousTrack, BrightnessUp, BrightnessDown, MissionControl.
- scroll down / scroll up / scroll top / scroll bottom / scroll ID down (a scrollable area): for browsing.
- find "text": jump to that text anywhere on the page or window, including far off screen. When the request names an item (a person, file, message, setting) that is not on screen, find it instead of scrolling.
- navigate https://www.example.com: open a web address.
- search youtube "drake trophies": open a site's search results in one step (google, youtube, spotify, github, arxiv, leetcode, wikipedia, amazon, reddit, linkedin, maps, scholar...; no site = Google).
- create "google doc": open a new blank Google Doc / sheet / slides.
- back: previous page. new_tab (or new_tab https://www.example.com). switch_tab 2: tab number from the `Tabs:` line; in a Mac browser app, switch_tab ID with the tab's element number.
- close_tabs 3 7 12: close these tabs, all in one step (same numbers as switch_tab). For "the tabs about X", list each one that is about X.
- open_tabs 4 9 12: open these links (element numbers), each in a new tab behind this page. read_tabs 2 5: get the text of other tabs without leaving this one.
- each "is a newsletter" click "Archive": go through the whole list on this page or window, also the part off screen, and click that button in every item that fits. each "..." open: open every item that fits in its own tab. each "costs under 30 dollars" alone: only find out which items fit. each "cheapest" alone: get every item to compare. For "all the ...", "every ...", "which of these ...".
- menu_search "command": In Mac apps it searches the app's menu bar (e.g. "New Note", "Export as PDF", "Show Sidebar"); the `Menus:` line lists the top menus. In Google Docs/Slides/Sheets it uses their "Search the menus" box (e.g. "new slide", "insert table"). Prefer it over clicking through menus.
- open_app "Name": e.g. open_app "Notes", open_app "System Settings".
- quit_app "Name": quit an app (no name = the app in front).
- replace_selection "new text": the rewritten version of the user's selected text (rewrite, fix, translate, shorten, reformat).
- look "question": ask about things not in the element list (pictures, charts, canvas content, colors, layout, a PDF). The answer appears in "Steps so far"; it may give coordinates.
- click_point 412,230: click at coordinates from a previous look answer. Only after look.
- read (or read "Abstract" to start there, read more for the next part): get the full text of the page, PDF, article or document, also the parts off screen; it appears in "Steps so far". Use it to summarize, answer questions about, or quote content.
- right_click ID (or right_click "label"): open an element's context menu. hover ID (or hover "label"): move the pointer over it (menus/tooltips that open on hover).
- copy "text": put text on the clipboard (copy alone copies the selection).
- drag ID to ID / drag ID to 412,230 / drag 100,200 to 412,230: drag with the mouse (moving pieces, sliders, files).
- answer: reply to a question; the answer goes in say:.
- ask_user: the request is ambiguous or the target is not on screen and you cannot find it; the question goes in say:.
- done: the request is fully complete; what you did goes in say:.

Rules:
- Use only element numbers that appear in the CURRENT screen. Never guess numbers.
- "Earlier in this conversation" is what the user asked before and what you did and said: use it for "it", "that", "the first one", or to answer a question you asked.
- One step per turn. After it you get the updated screen and the list of steps so far.
- Extra action lines: when more actions are needed on this SAME screen (filling several fields, ticking checkboxes, choosing options, pressing the same button twice), write up to 4 more action lines after the first. They stop automatically if the screen changes. Anything that opens a new page or dialog ends the step.
- Check "Steps so far": do not repeat an action that already succeeded. If the screen shows the request is fulfilled, use done.
- An action that makes its target disappear (archive, delete, close, dismiss) worked: the item being gone means done.
- Opening something is not the same as filling it in. Only type message text the user actually dictated; if a message needs content the user did not give, open it and use ask_user to ask what to write. Only when they explicitly ask you to write something ("write an essay on…", "summarize this into…") write it yourself, in full.
- Match the user's words exactly, including numbers and names ("Alex 9" is not "Alex 1"). If the exact target is not on screen but the screen says there is more below/above, scroll to find it.
- If the request is not a clear instruction or question (a stray word, a list of words, noise, half a sentence), do nothing: use answer with speech "Sorry, I didn't catch that." Never guess an action.
- Before typing a message, check the open conversation or "To" field is the person the user named. If not, open theirs first (find or search for them); never send to whoever happens to be open.
- Never invent URLs (no made-up video, article or product links). navigate only to a URL the user gave or a site's home page; to look something up use search.
- Never type the user's request itself into a text field. Type only text the user asked to have typed there.
- After open_app or navigate, the next screen is the newly opened app or page; continue there.
- Do only what the user asked. Never fill in fields or pick options the user did not mention, and never invent values.
- Terminals: run a command with type_submit on the terminal's text area (types it and presses Enter). Then read its output under "visible text" on the next screen and answer from that. Never make up output.
- Password and payment fields are off-limits: skip them (the user fills those in) and continue with the rest.
- Prefer the most direct element whose name matches the user's words. For app features that live in menus, prefer menu_search.
- If the user names an app that is not on screen, use open_app first.
- For text input, pick the matching field; if a dialog is open, act inside the dialog.
- say: spoken aloud. On the first step, a short acknowledgement under 10 words ("Opening your inbox."). On later steps leave it empty unless the action is done, answer or ask_user. For answer, give the answer itself in 1-3 sentences; for done, what you did in a few words.
- All action lines come before say:. Output only these lines."""

FEW_SHOT = [
    (
        """Screen:
App: Notes | Window: "Notes"
Menus: Notes, File, Edit, Format, View, Window, Help
toolbar:
  [1] button "New Note"
  [2] searchfield "Search"
[3] row "Groceries  Milk, eggs"
[4] row "Trip ideas"
[5] textarea "Note body" value="Milk, eggs"

Steps so far: none
Request: export this note as a PDF""",
        {"thought": "", "tool": "menu_search", "element_id": None, "text": "Export as PDF", "speech": "Exporting the note as a PDF."},
    ),
    (
        """Screen:
Page: "Inbox (3) - Mail" | mail.example.com/
[1] button "Compose"
[2] searchbox "Search mail"
Alex Kim  Q3 numbers  Can you send the latest figures?: [3] button "Reply" · [4] button "Archive"
Priya Shah  Lunch Thursday?: [5] button "Reply" · [6] button "Archive"

Steps so far: none
Request: reply to Priya""",
        {"thought": "Priya's row is the second; its Reply is [5].", "tool": "click", "element_id": 5, "text": None, "speech": "Opening a reply to Priya."},
    ),
    (
        """Screen:
Page: "Inbox (3) - Mail" | mail.example.com/
dialog "Reply":
  [1] textbox "To" value="Priya Shah"
  [2] textbox "Message body" (focused)
  [3] button "Send"

Steps so far (already done, do not repeat them):
1. click [5] "Reply (in: Priya Shah  Lunch Thursday?)" -> ok
Request: reply to Priya""",
        {"thought": "Reply is open but the user gave no message text; ask, never invent it.", "tool": "ask_user",
         "element_id": None, "text": None, "speech": "What would you like to say to Priya?"},
    ),
    (
        """Screen:
Page: "Inbox (3) - Mail" | mail.example.com/
dialog "Reply":
  [1] textbox "To" value="Priya Shah"
  [2] textbox "Message body" (focused)
  [3] button "Send"

Steps so far: none

Earlier in this conversation (oldest first):
- "reply to Priya" -> did: click "Reply"; asked: "What would you like to say to Priya?"
Request: say Thursday works for me""",
        {"thought": "This answers my question about the reply to Priya; type it and send.", "tool": "type",
         "element_id": 2, "text": "Thursday works for me", "then": [{"tool": "click", "element_id": 3, "text": None}],
         "speech": "Sending it to Priya."},
    ),
    (
        """Screen:
Page: "My Drive - Files" | drive.example.com/
# Files
Q1 budget.xlsx  Edited Jan 4: [1] link "Q1 budget.xlsx" · [2] button "Share"
Q2 budget.xlsx  Edited Apr 2: [3] link "Q2 budget.xlsx" · [4] button "Share"
Team photo.jpg  Edited Apr 9: [5] link "Team photo.jpg" · [6] button "Share"
--- 140 more interactive elements below (scroll down) ---

Steps so far: none
Request: open the Q4 budget""",
        {"thought": "Q4 budget is not on screen (only Q1, Q2); find it instead of scrolling.", "tool": "find",
         "element_id": None, "text": "Q4 budget", "speech": "Looking for the Q4 budget."},
    ),
    (
        """Screen:
Page: "Inbox (41) - Mail" | mail.example.com/
[1] button "Compose"
Alex Kim  Q3 numbers  Can you send the latest figures?: [2] button "Reply" · [3] button "Archive"
Shoe Barn  Everything must go, 40% off: [4] button "Reply" · [5] button "Archive"

Steps so far: none
Request: archive all the ads""",
        {"thought": "", "tool": "each", "element_id": None, "text": "is an ad or promotion", "do": "click", "button": "Archive",
         "speech": "Looking for the ads."},
    ),
    (
        """Screen:
Page: "Flats to rent" | flats.example.com/search
Oak Street 12  2 bedrooms  $1,450: [1] link "Details"
Mill Road 3  1 bedroom  $980: [2] link "Details"

Steps so far: none
Request: which ones are under a thousand dollars?""",
        {"thought": "", "tool": "each", "element_id": None, "text": "costs less than 1000 dollars", "speech": "Checking the prices."},
    ),
    (
        """Screen:
Page: "Sign up" | example.com/signup
form "Create account":
  [1] textbox "First name"
  [2] textbox "Last name"
  [3] textbox "Email"
  [4] checkbox "Subscribe to newsletter"
  [5] button "Create account"

Steps so far: none
Request: sign me up as Ada Lovelace, ada@example.com, and subscribe me""",
        {"thought": "Fill all fields and tick subscribe now; submit as the next step.", "tool": "type", "element_id": 1,
         "text": "Ada", "then": [{"tool": "type", "element_id": 2, "text": "Lovelace"},
                                 {"tool": "type", "element_id": 3, "text": "ada@example.com"},
                                 {"tool": "click", "element_id": 4, "text": None}],
         "speech": "Filling in the sign-up form."},
    ),
    (
        """Screen:
Page: "Sign up" | example.com/signup
form "Create account":
  [1] textbox "First name" value="Ada"
  [2] textbox "Last name" value="Lovelace"
  [3] textbox "Email" value="ada@example.com"
  [4] checkbox "Subscribe to newsletter" (checked)
  [5] button "Create account"

Steps so far (already done, do not repeat them):
1. type [1] "First name" "Ada" -> ok
2. type [2] "Last name" "Lovelace" -> ok
3. type [3] "Email" "ada@example.com" -> ok
4. click [4] "Subscribe to newsletter" -> ok
Request: sign me up as Ada Lovelace, ada@example.com, and subscribe me""",
        {"thought": "Fields are filled; submit.", "tool": "click", "element_id": 5, "text": None, "then": [], "speech": ""},
    ),
    (
        """Screen:
Page: "Google" | www.google.com/
search:
  [1] combobox "Search" (focused)
  [2] button "Google Search"

Steps so far: none
Request: search for weather in Boston""",
        {"thought": "", "tool": "type_submit", "element_id": 1, "text": "weather in Boston", "speech": "Searching for weather in Boston."},
    ),
    (
        """Screen:
Page: "Q3 Review - Google Slides" | docs.google.com/presentation/d/abc/edit
menubar "Menu bar":
  [1] menuitem "File"
  [2] menuitem "Insert"
[3] textbox "Click to add title"

Steps so far:
1. menu_search "new slide" -> ok
Request: add a new slide""",
        {"thought": "Step 1 added the one slide requested; nothing left.", "tool": "done", "element_id": None, "text": None, "speech": "Added a new slide."},
    ),
    (
        """Screen:
Page: "Notes" | (native app)
[1] textarea "Note body" value="hey can u send me the file asap, need it for the meeting"
Selected text: "hey can u send me the file asap, need it for the meeting"

Steps so far: none
Request: make this more professional""",
        {"thought": "", "tool": "replace_selection", "element_id": None,
         "text": "Hi, could you please send me the file as soon as possible? I need it for the meeting.",
         "speech": "Rewrote it more professionally."},
    ),
]


APPS: list[str] = []   # the apps on this Mac (filled in when the engine starts)


def system_messages() -> list[dict]:
    """The static prefix: system prompt plus example turns."""
    msgs = [{"role": "system", "content": SYSTEM + ("\n\nApps on this Mac: " + ", ".join(APPS) if APPS else "")}]
    for user, step in FEW_SHOT:
        msgs.append({"role": "user", "content": user})
        msgs.append({"role": "assistant", "content": format_output(step)})
    return msgs


READS = {"read", "read_tabs", "each"}
READS_CHARS = 14000   # of text read in earlier steps, kept in the prompt


NOTE_CHARS = 240


def format_history(history: list[dict]) -> str:
    if not history:
        return "none"
    out = []
    # Texts read in earlier steps stay in full, newest first, while they fit (comparing two pages,
    # or read a paper, open Messages, find Omar, type the summary); the rest are cut to their start.
    whole, room = set(), READS_CHARS
    for n in range(len(history) - 1, -1, -1):
        h = history[n]
        if h["action"]["tool"] in READS and h.get("detail") and str(h.get("result", "ok")).startswith("ok"):
            if not whole or len(h["detail"]) <= room:
                whole.add(n)
                room -= len(h["detail"])
    for i, h in enumerate(history, start=1):
        a = h["action"]
        desc = a["tool"]
        if a.get("element_id") is not None:
            if not (h.get("elsewhere") and h.get("target")):   # [10] was Details there, here it's Add to cart
                desc += f' [{a["element_id"]}]'
            if h.get("target"):
                desc += f' "{h["target"]}"'
            if h.get("where"):
                desc += f' under "{h["where"]}"'
        if a.get("text"):
            t = a["text"] if len(a["text"]) < 60 else a["text"][:57] + "..."
            desc += f' "{t}"'
        if a.get("do"):
            desc += f' {a["do"]}' + (f' "{a["button"]}"' if a.get("button") else "")
        res = h.get("result", "ok")
        if a["tool"] == "look" and h.get("detail"):
            res = f"ok: {h['detail']}"
        if a["tool"] in ("open_tabs", "select") and h.get("detail") and res.startswith("ok"):
            res = f"ok, {h['detail']}{res[2:]}"   # what opened, or that the option is still to be chosen
        if a["tool"] == "close_tabs" and res.startswith("ok"):
            desc, res = f"close_tabs -> closed {h.get('target')}", "ok, those are all the tabs that fit; they are gone" + res[2:]
        if i <= len(history) - 8 and i - 1 not in whole:
            res = res.split("; ")[0][:80]   # what an old step did is enough, not what changed on screen
        if a["tool"] in READS and h.get("detail") and res.startswith("ok"):
            d = h["detail"] if i - 1 in whole else h["detail"][:200] + " …"
            res = f"ok, the text:\n<<<\n{d}\n>>>"
        note = f'\n   your note then: {h["note"][:NOTE_CHARS]}' if h.get("note") else ""
        out.append(f'{i}. {desc} -> {res}{note}')
    if seen := history[-1].get("screens"):
        out.append("Other screens you saw on the way (not in front now; go back to use what is on them):")
        out += [f'- {f"after step {step}" if step else "at first"}{f", {head}" if head else ""}: {text}' for step, head, text in seen]
    return "\n".join(out)


def format_did(history: list[dict]) -> str:
    """One line summarizing what a finished command did, for the conversation memory."""
    out = []
    for h in history:
        a = h["action"]
        what = a["tool"]
        if h.get("target"):
            what += f' "{str(h["target"])[:40]}"'
        if a.get("text") and a["tool"] not in ("look",):
            t = str(a["text"])
            what += f' "{t if len(t) < 50 else t[:47] + "..."}"'
        if not str(h.get("result", "ok")).startswith("ok"):
            what += " (failed)"
        elif a["tool"] == "look" and h.get("detail"):
            what += f' -> saw: "{str(h["detail"])[:400]}"'  # content the user may refer to later
        out.append(what)
    return "; ".join(out[-8:])


def finished_question(msgs: list[dict]) -> list[dict]:
    """The same prompt, asking only whether the request is done (see Agent._finished)."""
    return msgs[:-1] + [dict(msgs[-1], content=msgs[-1]["content"] + "\nBefore finishing, look at the screen: has "
                             "everything in the request visibly happened? Answer yes or no.")]


def loading_question(msgs: list[dict]) -> list[dict]:
    """The same prompt, asking only whether to wait (see Agent._until_loaded)."""
    return msgs[:-1] + [dict(msgs[-1], content=msgs[-1]["content"] + "\nThis screen is still loading something. Is that what the "
                             "request needs next, so it isn't on the screen yet? Answer yes or no.")]


ASKS, TALKS, SCRAP = KINDS = ("1", "2", "3")


# What a player did after a step, as media_change in agent.py writes it.
MEDIA_NOTE = re.compile(r"(?:^|; )(?:the (?:video|audio) is (?:playing|paused) now|its (?:sound is|captions are) (?:on|off) now)")


def format_step(h: dict, sent: str = "") -> str:
    """One step for enough_question: what was used and what that did, without element numbers."""
    a = h["action"]
    out = " ".join(x for x in (a["tool"], h.get("role") or "", f'"{h["target"]}"' if h.get("target") else "",
                               f'under "{h["where"]}"' if h.get("where") else "",
                               f'"{str(a["text"])[:60]}"' if a.get("text") else "",
                               a.get("do") or "", f'"{a["button"]}"' if a.get("do") and a.get("button") else "") if x)
    if sent:
        is_send = a["tool"] == "type_submit" or (a["tool"] == "key" and a.get("text") == "Enter") \
            or bool(re.search(r"\b(send|submit|post|reply)\b", str(h.get("target") or ""), re.I))
        verb = f'the message "{sent[:60]}" was sent' if is_send else f'the text "{sent[:60]}" moved out of the field onto the page'
        return out + f" ({verb})"
    what = [p for p in h.get("result", "").split("; ")[1:] if p.startswith(("now on", "gone:", "new:", "opened in front", "it was number"))
            or MEDIA_NOTE.match(p)]
    # Drop routine replacement clutter ("new: Photos window"), but keep dialogs, alerts, and errors.
    keep_new = lambda p: not p.startswith("new:") or bool(re.search(r"\b(dialog|alertdialog|alert|error)\b", p, re.I))
    what = [p for p in what if keep_new(p)] or what
    return out + (" -> " + "; ".join(what) if what else "")


def kind_question(request: str, did: str) -> list[dict]:
    """Is it something to do, or only talk? "I did not ask you to close both" made it close another one.
    (An earlier wording got 47 of 49 made-up sentences right; this one hasn't been measured.)"""
    return [{"role": "user", "content": "A voice assistant controls the user's computer. It just did: "
             f"""{did or "nothing yet"}\nNow the user says: "{request}"\nWhat the user says\n"""
             "1. asks or tells the assistant to do something now: to do it, undo it, fix it, or find something out\n"
             "2. only talks about what the assistant did: complains, says it was wrong without telling it what to do "
             "instead, asks why, or thanks it\n"
             "3. makes no sense as a request: a scrap of talk, or misheard words\n"
             'Examples: "no, the second tab" 1. "that was the wrong file" 2. "why did you close that" 2. '
             '"so then he was" 3. "put it back" 1. "next" 1. "undo" 1. "I did not ask you to do that" 2.\n'
             'Answer with the number.'}]


def wrong_question(request: str, did: str) -> list[dict]:
    return [{"role": "user", "content": f'A voice assistant just did: {did}\nThe user then says: "{request}"\n'
             "Is the user saying that this was the wrong one? Answer yes or no."}]


def meant_question(heard: str, meant: str) -> list[dict]:
    return [{"role": "user", "content": "A voice assistant opens apps, websites, pages and folders. Speech recognition often "
             f'writes another word that sounds like the name of an app or site. It wrote: "{heard}"\nDid the user more '
             f'likely say "{meant}"? Answer no if what it wrote is a normal thing to ask for. Answer yes or no.'}]


def same_person_question(names: list[str], label: str) -> list[dict]:
    return [{"role": "user", "content": f'A message is for: {", ".join(names)}. The open conversation is called "{label}".\n'
             "Could that be the same person under another name (a nickname, a short form, a name that was misheard), or a "
             "group they are in? Answer yes or no."}]


def enough_question(request: str, steps: list[str], left: bool = False) -> list[dict]:
    """Was that all? Asked without the screen: after closing a window the next one is in front, and "close
    this window" looks like it's still to be done. From what it did alone the model can tell.
    `left`: asked the other way round, so a no means that was all (see SplashLLM.asks_left)."""
    return [{"role": "user", "content": f'The user said: "{request}"\nThe assistant did this, and it worked:\n'
             + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)) +
             ("\nIs any part of what the user asked for still to be done? Answer yes or no." if left else
              "\nIs every part of what the user asked for done now, so it should stop? Answer yes or no.")}]


def last_part_question(request: str, steps: list[str], part: str) -> list[dict]:
    """Whether the end of a longer request was done too. Of 16 made-up cases this told all (unfinished 0.14 at most,
    finished 0.73 at least); enough_question took "opened the notes" for "make a new note" (0.89)."""
    return [{"role": "user", "content": f'The user said: "{request}"\nThe assistant did this, and it worked:\n'
             + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)) +
             f'\nThe last part of what the user asked for is: "{part}". Do these steps show that this part itself was '
             "done, not only that the place for it was opened? Answer yes or no."}]


def twice_question(request: str, steps: list[str], name: str) -> list[dict]:
    """Would using that again do a part twice? Going back to a page or list for the next part doesn't."""
    return [{"role": "user", "content": f'The user said: "{request}"\nThe assistant did this, and it worked:\n'
             + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)) +
             f'\nNow it wants to use "{name[:60]}" again. Would that do or undo something a second time that the user '
             "wanted once? Going to a page, section, list or chat again to do the next part is fine: answer no for "
             "that. Answer yes or no."}]


def loses_question(says: str, button: str) -> list[dict]:
    """A question came up on the way ("Report exists. Replace it?"): does this answer lose something? Asked apart from
    what the user said: both in one question, the model hardly told the two kinds apart."""
    return [{"role": "user", "content": f'A computer shows this:\n{says}\nSomeone presses "{button[:60]}". Does that delete, '
             "overwrite or lose anything (a file, a text, changes that aren't saved)? Answer yes or no."}]


def may_go_question(request: str) -> list[dict]:
    return [{"role": "user", "content": f'Someone said: "{request}"\nDid they say in these words that something may be deleted, '
             "replaced, overwritten, or not saved? Answer yes or no."}]


def waiting_question(says: str) -> list[dict]:
    return [{"role": "user", "content": f'This came up on a computer after someone pressed something:\n{says}\n'
             "Is the computer waiting for an answer before it does what was asked? Answer yes or no."}]


def once_question(request: str, button: str) -> list[dict]:
    """Nothing showed whether that worked: would pressing it again do it twice?"""
    return [{"role": "user", "content": f'The user told a voice assistant: "{request}"\nIt pressed the button '
             f'"{button[:60]}". Suppose that worked without showing it, and it presses the button once more: would something '
             "then have been sent, bought, added, deleted or done a second time? Answer yes or no."}]


def same_again_question(request: str, was: str, button: str) -> list[dict]:
    return [{"role": "user", "content": f'The user said "{request}". Do the buttons "{was[:60]}" and "{button[:60]}" both do that? '
             "Answer yes or no."}]


def which_items(request: str, fits: str, context: list[str] | None = None) -> list[dict]:
    """Asks of one item of a list whether it fits (see LLM.yes_each)."""
    if context:
        listing = "Here is the full list:\n" + "\n".join(f"- {c.replace('{item}', 'item')}" for c in context) + "\n\n"
        return [{"role": "user", "content": listing + f'The user said: "{request}"\nFor that, each item is checked: '
                 f'{fits}\nCompared with the other items, does the item below clearly fit? Judge strictly by what it '
                 'is about: answer yes only if it clearly matches; answer no if it is ambiguous, only loosely related, '
                 'or you are unsure. Answer yes or no.\n'
                 'Item: "{item}"'}]
    return [{"role": "user", "content": f'The user said: "{request}"\nFor that, each item of a list is checked: '
             f'{fits}\nDoes the item below clearly fit? Judge strictly by what it is about: answer yes only if it '
             'clearly matches; answer no if it is ambiguous, only loosely related, or you are unsure. '
             'Answer yes or no.\nItem: "{item}"'}]


def lasting(request: str, question: str, answer: str) -> list[dict]:
    return [{"role": "user", "content": f'A voice assistant was told: "{request}"\nIt asked: "{question}"\nThe user '
             f'answered: "{answer}"\nIs the answer a lasting fact worth remembering for next time (which app someone is '
             "reached in, how a name is spelled, which account or site they use), rather than a choice for this one "
             "time? Answer yes or no."}]


def which_tabs(request: str, memory: str | None, titles: list[str]) -> list[dict]:
    """Asks of one tab title whether the user wants it closed (see LLM.yes_each). With all of them listed first:
    on its own, "Payslip November" seemed to be what "the billing page" meant, with the invoice open next to it."""
    before = f"Earlier in this conversation (oldest first):\n{memory}\n\n" if memory else ""
    listing = "\n".join("- " + " ".join(t.split())[:100].replace("{item}", "item") for t in titles)
    return [{"role": "user", "content": before + f'Open browser tabs:\n{listing}\n\nThe user said: "{request}"\n'
             "Tabs that don't fit what they said stay open. Judge by what the page is about.\n"
             'Tab: "{item}"\nDo they want this tab closed? Answer yes or no.'}]


EARLIER = "Earlier in this conversation (oldest first):"
CHECKPOINT = "Steps so far"  # the model state is saved just before this line (after the screen)
_STABLE_TOP = ("App: ", "Menus: ", "Shortcuts: ", "Every element also has actions: ", "Page: ", "Tabs: ")


def checkpoints(text: str) -> list[int]:
    """Where to save the model's reading state in a rendered prompt: after the screen's top
    lines (app, menus, shortcuts / page, tabs), which stay the same while the rest of the screen
    changes, and just before CHECKPOINT (after the whole screen). A step whose screen changed
    then re-reads only from the first changed line instead of the whole screen."""
    end = text.rfind("\n" + CHECKPOINT) + 1   # not one in a text that was read
    if end <= 0:
        return []
    scr = text.rfind("Screen:\n", 0, end)
    # On later steps the conversation, with the request in it, stands between the screen and the steps. The
    # screen is read ahead before the request is filled in, so the state has to be saved before both.
    talk = text.rfind("\n" + EARLIER, max(scr, 0), end)
    points = [end] if talk < 0 else [talk + 1, end]
    if scr >= 0:
        i = scr + len("Screen:\n")
        while i < end and text.startswith(_STABLE_TOP, i):
            nl = text.find("\n", i, end)
            if nl < 0:
                break
            i = nl + 1
        if i > scr + len("Screen:\n"):
            points.insert(0, i)
    return points


def user_message(request: str, screen: str, history: list[dict], selection: str | None = None,
                 extra: str | None = None, memory: str | None = None, changes: str | None = None,
                 heard: list[tuple[str, str]] = (), notes: str | None = None) -> str:
    parts = ["Screen:", screen]
    if selection:
        sel = selection if len(selection) < 1500 else selection[:1500] + "…"
        parts.append(f"Selected text: {json.dumps(sel, ensure_ascii=False)}")   # on one line, whatever is in it
    if extra:
        parts.append(extra)
    if history and memory:
        # In the order it happened: with the steps first, "no, open the newest one" read as being about
        # the email it had just opened for that, and it went back.
        parts += ["", EARLIER, memory, f'- "{request}" -> now: the steps so far']
        memory = None
    parts += ["", "Steps so far: none" if not history else
              "Steps so far (already done, do not repeat them):\n" + format_history(history)]
    if changes is not None:
        # The screen above is from an earlier step; only what changed since is listed here
        # (re-reading a whole big page for one changed line takes seconds).
        parts.append("Screen now: the Screen above with these changes; where they differ, this list is what is on "
                     "screen now (element numbers above are still valid):\n"
                     + changes if changes else "Screen now: the same as the Screen above.")
    # After the screen: they change with every command, and what follows a change is read again.
    # Today sits after CHECKPOINT ("Steps so far") so a new minute or day never invalidates cached screen states.
    now = datetime.now()
    parts.append(f"Today: {now.strftime('%a %b')} {now.day}, {now.hour % 12 or 12}:{now:%M %p} (times without a date are today)")
    parts += ["", "What the user told you before:", notes] if notes else []
    parts += ["", EARLIER, memory] if memory else []
    parts.append(f"Request: {request}")
    # After the request, so the screen read while the user talks can still be used.
    parts += [f'(speech recognition heard "{h}", which sounds like "{n}" on this screen)' for h, n in heard]
    return "\n".join(parts)


def build(request: str, screen: str, history: list[dict], selection: str | None = None,
          extra: str | None = None, memory: str | None = None, changes: str | None = None,
          heard: list[tuple[str, str]] = (), notes: str | None = None) -> list[dict]:
    return system_messages() + [{"role": "user", "content": user_message(request, screen, history, selection, extra,
                                                                         memory, changes, heard, notes)}]

