"""The agent loop with a scripted model and a fake screen: replays of real failures."""
import asyncio
import concurrent.futures
import re

from voxdom.brain.agent import Agent
from voxdom.brain.llm import GenStats
from voxdom.browser.tree import Element
from voxdom.native.session import NativeResult, NativeTree


def el(i, role, name):
    return Element(i, role, name, None, [], None, i, None, [0, 20 * i, 10, 10])


def screen(*lines, els=()):
    tree = NativeTree("Brave Browser", "w", list(lines), {e.id: e for e in els})
    tabs = next((ln for ln in lines if ln.startswith("Tabs: ")), "")   # as a page's snapshot has them
    found = re.findall(r"(?:^Tabs: | · )(\d+)\. (.*?)( \(this tab\))?(?= · \d+\. |$)", tabs)
    tree.tab_names, tree.this_tab = {int(n): t for n, t, _ in found}, next((int(n) for n, _, this in found if this), 0)
    return tree


class FakeLLM:
    SENTINEL = "\x00REQ\x00"

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.prompts = []

    def stream(self, messages, max_tokens=200, temperature=0.0, use_prefix=True, on_text=None, stop=None,
               prefix="", checkpoint_before=None, first_words=()):
        self.prompts.append(messages[-1]["content"])
        self.first_words = getattr(self, "first_words", []) + [first_words]
        self.prefixes = getattr(self, "prefixes", []) + [prefix]
        out = self.outputs.pop(0)
        if prefix and out.startswith(prefix):
            out = out[len(prefix):]
        if on_text:
            on_text(out)
        return out, GenStats(prompt_tokens=10)

    def prefill_screen(self, messages, checkpoint_before=None, stop=None):
        return 0


class Worker:
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)

    def submit(self, fn, *a, **kw):
        return self.pool.submit(fn, *a, **kw)


class FakeEnv:
    def __init__(self, tree, on_action=None):
        self.tree, self.done, self.on_action = tree, [], on_action

    async def snapshot(self):
        return self.tree

    async def execute(self, a):
        self.done.append(dict(a))
        if self.on_action:
            self.on_action(self, a)
        return NativeResult(True, "ok")

    async def settle(self, kind="full"):
        pass

    async def screen_rect(self, e):
        return None

    async def read_selection(self):
        return ""


def run(outputs, env, request="do it", look=None, memory=None, confirm=None, emit=None):
    llm = FakeLLM(outputs)
    agent = Agent(llm, worker=Worker())
    res = asyncio.run(agent.run(request, env, look=look, memory=memory, confirm=confirm, emit=emit))
    return res, llm


SUGGESTIONS = screen("Page: LeetCode", "[16] combobox \"Search questions\"", "[18] radio \"All\"",
                     "list \"Suggestions\":", "  426. Convert Binary Search Tree to Sorted Doubly Linked List",
                     els=[el(16, "combobox", "Search questions"), el(18, "radio", "All")])
OPENED = screen("Page: 426. Convert Binary Search Tree - LeetCode", "[3] button \"Run\"", els=[el(3, "button", "Run")])


def test_repeat_on_same_screen_is_refused_then_click_by_text_recovers():
    # Real trace #79: click 18 / click 16 alternated 7 times on an unchanged screen, then "stuck".
    def act(env, a):
        if a.get("text", "") and a["text"].startswith("426."):
            env.tree = OPENED
    env = FakeEnv(SUGGESTIONS, act)
    res, llm = run(["click 18\nsay: Opening it.\n",
                    "why: open the suggestion\nclick 18\n",
                    "why: that did nothing; click its text\nclick \"426. Convert Binary Search Tree to Sorted Doubly Linked List\"\n",
                    "why: it is open\ndone\nsay: Opened problem 426.\n"], env)
    assert res.status == "done"
    assert [a["tool"] for a in env.done] == ["click", "click"]           # the repeat never ran
    assert env.done[1]["element_id"] is None and env.done[1]["text"].startswith("426.")
    assert any(s.get("status") == "repeat" for s in res.steps)
    assert "already did exactly this" in llm.prompts[2]                   # the model was told why
    assert "no visible change" in llm.prompts[1]                          # ...and saw it changed nothing


def test_failing_action_is_refused_after_two_failures():
    # Real trace #72: menu_search "New blank document" failed 3 times with other steps in between.
    class Env(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            if a["tool"] == "menu_search":
                return NativeResult(False, "no menu item matches")
            self.tree = screen(f"Page: {len(self.done)}", "[1] button \"x\"", els=[el(1, "button", "x")])
            return NativeResult(True, "ok")
    env = Env(screen("Page: Docs", "[1] button \"x\"", els=[el(1, "button", "x")]))
    res, _ = run(['menu_search "New blank document"\n', "why: x\nclick 1\n", 'why: x\nmenu_search "New blank document"\n',
                  "why: x\nclick 1\n", 'why: x\nmenu_search "New blank document"\n', "why: x\ncreate \"google doc\"\n",
                  "why: x\ndone\nsay: Made a new doc.\n"], env)
    assert [a["tool"] for a in env.done].count("menu_search") == 2
    assert env.done[-1] == {"tool": "navigate", "element_id": None, "text": "https://docs.new"}
    assert res.status == "done"


def test_search_builds_the_url():
    env = FakeEnv(SUGGESTIONS, lambda e, a: setattr(e, "tree", OPENED))
    run(['search spotify "trophies drake"\nsay: Searching.\n', "why: x\ndone\n"], env)
    assert env.done[0] == {"tool": "navigate", "element_id": None,
                           "text": "https://open.spotify.com/search/trophies%20drake"}


def test_look_answer_is_spoken_when_model_ends_silently():
    # Real trace #113: "summarize the abstract" -> look, then done with nothing said.
    async def look(q, env):
        return "The paper shows the Positivity problem is undecidable for polynomial maps."
    res, _ = run(['look "summarize the abstract"\n', "why: summarized\ndone\n"], FakeEnv(OPENED), look=look)
    assert res.status == "answer" and "Positivity" in res.speech
    assert "Positivity" in res.did  # kept for "send that to Omar"


def test_memory_reaches_the_prompt():
    mem = '- "summarize the abstract" -> did: look -> saw: "Positivity is undecidable"'
    _, llm = run(["done\nsay: ok\n"], FakeEnv(OPENED), request="send that to Omar", memory=mem)
    assert mem in llm.prompts[0]


def test_essay_with_paragraphs_is_typed_whole():
    # Real trace #73: the essay got cut to 40 characters.
    doc = screen("Page: Untitled document", "[84] textarea \"Document\" (focused)", els=[el(84, "textarea", "Document")])
    env = FakeEnv(doc, lambda e, a: setattr(e, "tree", screen("Page: Untitled document", "Grass ...")))
    essay = "Grass\\n\\nGrass covers a fifth of the land.\\n\\nIt feeds most of our animals."
    run([f'type 84 "{essay}"\nsay: Writing it.\n', "why: x\ndone\n"], env)
    assert env.done[0]["text"] == "Grass\n\nGrass covers a fifth of the land.\n\nIt feeds most of our animals."


def test_read_text_reaches_the_next_step_and_is_capped():
    # Real traces #113-#117: summarizing a paper took scrolling, vision, and failed to send.
    paper = "Abstract. We show the Positivity problem is undecidable for polynomial maps. " + "x " * 9000

    class Env(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            return NativeResult(True, paper if a["tool"] == "read" else "ok")
    res, llm = run(['read "Abstract"\nsay: Reading it.\n',
                    "why: have the text\nanswer\nsay: It proves positivity is undecidable.\n"], Env(OPENED))
    assert res.status == "answer"
    assert "Positivity problem is undecidable" in llm.prompts[1]
    assert "more characters" in llm.prompts[1] and len(llm.prompts[1]) < 12000


def test_read_more_pages_without_rereading():
    text = "start " + "word " * 4500 + "THE-END"   # three parts

    class Env(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            return NativeResult(True, text)
    env = Env(OPENED)
    res, llm = run(["read\n", "why: more\nread more\n", 'why: more\nread "<words from further on>"\n',
                    "why: x\nanswer\nsay: ok\n"], env)
    assert [a["tool"] for a in env.done] == ["read"]       # later parts come from memory
    assert "THE-END" in llm.prompts[2] or "THE-END" in llm.prompts[3]



def test_step_result_says_what_disappeared():
    # Real eval regression: after archiving, the model went looking for the email it had just archived.
    inbox = screen("Page: Inbox", "Alex Kim  Q3 numbers: [3] button \"Archive\"",
                   "GitHub  PR #42 ready: [4] button \"Archive\"",
                   els=[el(3, "button", "Archive"), el(4, "button", "Archive")])
    after = screen("Page: Inbox", "Alex Kim  Q3 numbers: [3] button \"Archive\"", els=[el(3, "button", "Archive")])
    env = FakeEnv(inbox, lambda e, a: setattr(e, "tree", after))
    res, llm = run(["click 4\nsay: Archiving.\n", "why: it is gone\ndone\n"], env)
    assert 'gone: "GitHub  PR #42 ready: button \\"Archive\\""' in llm.prompts[1] or 'gone: "GitHub' in llm.prompts[1]


def test_screen_change_notes():
    from voxdom.brain.agent import screen_change
    assert screen_change("Page: A\n[1] button \"x\" (focused)", "Page: A\n[1] button \"x\"") == ""
    assert screen_change("Page: A\nrow one: [1] button\nrow two: [2] button",
                         "Page: A\nrow two: [1] button") == 'gone: "row one: button"'
    assert screen_change("Page: A\n[1] button \"Reply\"", "Page: B\n[1] textbox \"Body\"").startswith('now on Page: B')


def test_answer_text_on_the_action_line_is_what_is_said():
    # Eval failure: "answer: <the summary>" + "say: Summarized it." -> the user heard only
    # "Summarized it." and the next command ("type that summary") had nothing to type.
    res, _ = run(["answer: The spectrometer misread 4.2 percent of samples.\nsay: Summarized Appendix B.\n"],
                 FakeEnv(OPENED))
    assert res.status == "answer" and res.speech == "The spectrometer misread 4.2 percent of samples."
    res, _ = run(['ask_user "Which Grace do you mean?"\nsay: Ready to type your message.\n'], FakeEnv(OPENED))
    assert res.status == "ask_user" and res.speech == "Which Grace do you mean?"


def test_copy_puts_text_on_clipboard(monkeypatch):
    import voxdom.brain.agent as AG
    got = {}

    class Proc:
        async def communicate(self, data):
            got["data"] = data

    async def fake_exec(*args, **kw):
        got["args"] = args
        return Proc()
    monkeypatch.setattr(AG.asyncio, "create_subprocess_exec", fake_exec)
    env = FakeEnv(OPENED)
    res, _ = run(['copy "Positivity is undecidable."\nsay: Copied.\n', "why: x\ndone\n"], env)
    assert got["args"][0] == "/usr/bin/pbcopy" and got["data"] == b"Positivity is undecidable."
    assert env.done == []                      # nothing done on screen
    env2 = FakeEnv(OPENED)
    run(["copy\n", "why: x\ndone\n"], env2)
    assert env2.done[0] == {"tool": "key", "element_id": None, "text": "Meta+C"}


def ctx_el(i, name, context):
    e = el(i, "button", name)
    e.context = context
    return e


GRACES = screen("Page: Contacts", *[f"Grace Hopper {n}: [{n}] button \"Message\"" for n in (1, 2, 3)],
                "Ada Lovelace 3: [4] button \"Message\"",
                els=[ctx_el(n, "Message", f"Grace Hopper {n}") for n in (1, 2, 3)] + [ctx_el(4, "Message", "Ada Lovelace 3")])


def test_ambiguous_name_is_held_back_once():
    env = FakeEnv(GRACES)
    res, llm = run(["click 1\nsay: Messaging Grace.\n", 'why: several Graces\nask_user "Which Grace Hopper?"\n'],
                   env, request="message Grace")
    assert env.done == [] and res.status == "ask_user"
    assert "matches 3 items" in llm.prompts[1]


def test_precise_or_follow_up_requests_are_not_ambiguous():
    env = FakeEnv(GRACES, lambda e, a: setattr(e, "tree", OPENED))
    run(["click 3\nsay: ok\n", "why: x\ndone\n"], env, request="message Grace Hopper 3")
    assert env.done and env.done[0]["element_id"] == 3
    env = FakeEnv(GRACES, lambda e, a: setattr(e, "tree", OPENED))
    run(["click 3\nsay: ok\n", "why: x\ndone\n"], env, request="number 3",
        memory='- "message Grace"; asked: "Which Grace Hopper?"')
    assert env.done and env.done[0]["element_id"] == 3


def test_made_up_id_gets_a_by_text_hint_for_the_same_action():
    page = screen("Page: Account", 'image "Profile"', "# Welcome back")
    env = FakeEnv(page)
    _, llm = run(["hover 1\n", 'why: use its label\nhover "Profile"\n', "why: x\ndone\n"], env)
    assert 'hover "Profile"' in llm.prompts[1]
    assert env.done[0] == {"tool": "hover", "element_id": None, "text": "Profile"}


async def yes(*a, **k):
    return True


CHAT = screen("Page: Claude", "Claude: What next?", '[23] textarea "Write your prompt" (focused)',
              els=[el(23, "textarea", "Write your prompt")])


def test_text_is_not_sent_twice():
    # Real trace: "text Omar Hello" typed and sent Hello, then typed it again two more times.
    env = FakeEnv(CHAT)
    res, llm = run(['type_submit 23 "Hello"\n', 'why: x\ntype_submit 23 "Hello"\n', "why: x\ndone\n"],
                   env, request="text Omar hello", confirm=yes)
    assert len(env.done) == 1 and "not sent again" in llm.prompts[2]


def test_typed_then_enter_counts_as_sent_but_again_is_allowed():
    env = FakeEnv(CHAT)
    _, llm = run(['type 23 "I want tea"\nkey Enter\n', 'why: x\ntype 23 "I want tea"\n', "why: x\ndone\n"],
                 env, request="send it", confirm=yes)
    assert [a["tool"] for a in env.done] == ["type", "key"] and "not sent again" in llm.prompts[2]
    def bubble(e, a):  # each send adds the message to the conversation
        e.tree = screen(*(e.tree.text().splitlines()[:-1] + ["You: ping", e.tree.text().splitlines()[-1]]),
                        els=[el(23, "textarea", "Write your prompt")])
    env = FakeEnv(CHAT, bubble)
    run(['type_submit 23 "ping"\n', 'why: x\ntype_submit 23 "ping"\n', "why: x\ndone\n"],
        env, request="send ping twice", confirm=yes)
    assert len(env.done) == 2


def test_trying_to_resend_ends_as_sent_not_stuck():
    env = FakeEnv(CHAT)
    res, _ = run(['type_submit 23 "Hello"\n'] + ['why: x\ntype_submit 23 "Hello"\n'] * 3, env,
                 request="tell it hello", confirm=yes)
    assert len(env.done) == 1 and res.status == "done" and res.speech == "That's sent."


def test_empty_type_clears_and_is_not_a_repeat():
    n = [0]

    def change(e, a):
        n[0] += 1
        e.tree = screen("Page: Claude", f"draft {n[0]}", '[23] textarea "Write your prompt"',
                        els=[el(23, "textarea", "Write your prompt")])
    env = FakeEnv(CHAT, change)
    run(['type 23 ""\n', 'why: x\ntype 23 ""\ntype 23 "What time is it?"\n', "why: x\ndone\n"], env)
    assert [a["text"] for a in env.done] == ["", "", "What time is it?"]


def test_runaway_reasoning_is_cut_and_the_action_follows():
    ramble = "why: The user wants a table. " + "I will try menu search. If it doesn't work, I will click Insert. " * 20
    env = FakeEnv(GRACES, lambda e, a: setattr(e, "tree", OPENED))
    res, llm = run(["click 1\n", ramble, "click 3\n", "why: x\ndone\n"], env, request="open grace hopper 1")
    second = res.steps[1]
    assert second["reasoning_cut"] and second["raw"].startswith(" The user wants a table.")
    # The retry after the cut must begin with an action, not more explanation.
    assert "click" in llm.first_words[2] and llm.first_words[1] == ()
    assert llm.prefixes[2].endswith(".\n") and len(llm.prefixes[2]) <= 330
    assert [a["element_id"] for a in env.done] == [1, 3]


def test_long_typed_text_is_not_cut():
    essay = 'type 23 "' + "Grass is green. " * 60 + '"\n'
    env = FakeEnv(CHAT)
    res, _ = run([essay, "why: x\ndone\n"], env, request="write an essay on grass")
    assert not res.steps[0]["reasoning_cut"] and len(env.done[0]["text"]) > 900


def test_redoing_a_succeeded_action_ends_honestly():
    page = screen("Page: Contacts", '[5] button "Call"', els=[el(5, "button", "Call")])
    env = FakeEnv(page)   # calling shows nothing on screen
    res, _ = run(["click 5\n"] + ["why: x\nclick 5\n"] * 4, env, request="call her")
    assert len(env.done) == 1 and res.status == "done" and "don't see a change" in res.speech


def test_clicking_again_after_it_worked_is_refused():
    # Real trace (chess.com): clicked "1 min", the button became focused, then "it is focused now,
    # so clicking it will start the game" clicked it again. Same in Zoom (two "Start new meeting").
    before = screen("Page: Play", '[34] button "1 min"', els=[el(34, "button", "1 min")])
    after = screen("Page: Play", '[34] button "1 min" (focused)', '[40] button "Play"',
                   els=[el(34, "button", "1 min"), el(40, "button", "Play")])
    def act(env, a):
        env.tree = after
    env = FakeEnv(before, act)
    res, llm = run(["click 34\n", "why: it is focused, click it to start\nclick 34\n",
                    "why: start it with Play\nclick 40\n", "why: started\ndone\nsay: Started.\n"], env,
                   request="start a one minute game")
    assert [a["element_id"] for a in env.done] == [34, 40]
    assert "already clicked this and it worked" in llm.prompts[2]
    assert res.status == "done"


def test_repeating_is_allowed_when_asked_for_or_for_next_buttons():
    page = screen("Page: Deck", '[3] button "New slide"', '[4] button "Next"',
                  els=[el(3, "button", "New slide"), el(4, "button", "Next")])
    pages = iter(range(100))
    def act(env, a):  # every click changes the screen a little
        n = next(pages)
        env.tree = screen(f"Page: Deck {n}", '[3] button "New slide"', '[4] button "Next"',
                          els=[el(3, "button", "New slide"), el(4, "button", "Next")])
    env = FakeEnv(page, act)
    run(["click 3\n", "why: one more\nclick 3\n", "why: x\ndone\n"], env, request="add two slides")
    assert [a["element_id"] for a in env.done] == [3, 3]
    env = FakeEnv(page, act)
    run(["click 4\n", "why: x\nclick 4\n", "why: x\nclick 4\n", "why: x\ndone\n"], env, request="go forward a bit")
    assert [a["element_id"] for a in env.done] == [4, 4, 4]


def test_doing_the_same_thing_a_third_time_is_refused():
    # Real trace (YouTube in Brave): address bar search -> Google -> back to YouTube -> address bar
    # search again..., 8 steps in a circle.
    yt = screen("Page: YouTube", '[7] textfield "Address and search bar"', els=[el(7, "textfield", "Address and search bar")])
    google = screen("Page: crab rave - Google", '[7] textfield "Address and search bar"',
                    els=[el(7, "textfield", "Address and search bar")])
    class Env(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            self.tree = google if a["tool"] == "type_submit" else yt
            # the address bar keeps the text after Enter, so it doesn't count as sent
            return NativeResult(True, "typed and pressed Enter; the text is still in the field"
                                if a["tool"] == "type_submit" else "opened")
    env = Env(yt)
    res, llm = run(['type_submit 7 "crab rave"\n', "why: x\nnavigate https://www.youtube.com\n",
                    'why: x\ntype_submit 7 "crab rave"\n', "why: x\nnavigate https://www.youtube.com\n",
                    'why: x\ntype_submit 7 "crab rave"\n', "why: x\nask_user\nsay: I can't find YouTube's search.\n"],
                   env, request="play crab rave on youtube")
    assert [a["tool"] for a in env.done].count("type_submit") == 2
    assert any("already ran 2 times" in p for p in llm.prompts)
    assert res.status == "ask_user"


def test_waits_for_a_page_that_is_still_loading():
    # Real traces: right after navigate in Brave, half the screens had no web page at all
    # (the browser goes quiet while waiting on the network), so the model saw only the toolbar.
    chrome = ["tabs:", '  [1] tab "YouTube"', "toolbar:", '  [7] textfield "Address and search bar"']
    blank = screen("App: Brave Browser", *chrome, els=[el(1, "tab", "YouTube"), el(7, "textfield", "Address")])
    loaded = screen("App: Brave Browser", *chrome, 'webpage "YouTube":',
                    *[f'  [{20 + i}] link "Video {i} with a fairly long title here"' for i in range(30)],
                    els=[el(1, "tab", "YouTube"), el(7, "textfield", "Address")]
                        + [el(20 + i, "link", f"Video {i} with a fairly long title here") for i in range(30)])
    class Env(FakeEnv):
        reads = 0
        async def snapshot(self):
            if self.done:
                self.reads += 1
                return blank if self.reads < 3 else loaded
            return blank
    env = Env(blank)
    res, llm = run(["navigate https://www.youtube.com\n", "why: x\nclick 20\n", "why: x\ndone\n"], env)
    assert "Video 0" in llm.prompts[1]


def test_going_back_twice_is_refused_unless_asked():
    # Real-site run: "go back" went back three times (Algae -> Lichen -> Fungus -> ...).
    pages = iter(range(100))
    def act(env, a):
        env.tree = screen(f"Page: {next(pages)}", '[1] link "x"', els=[el(1, "link", "x")])
    env = FakeEnv(screen("Page: Algae", '[1] link "x"', els=[el(1, "link", "x")]), act)
    res, llm = run(["back\n", "why: go back\nback\n", "why: x\ndone\n"], env, request="go back")
    assert [a["tool"] for a in env.done] == ["back"]
    assert "already went back" in llm.prompts[2]
    env = FakeEnv(screen("Page: Algae", '[1] link "x"', els=[el(1, "link", "x")]), act)
    run(["back\n", "why: x\nback\n", "why: x\ndone\n"], env, request="go back two pages")
    assert [a["tool"] for a in env.done] == ["back", "back"]


def test_scrolling_back_and_forth_is_stopped():
    # Real-site run (Wikipedia "go to the history section"): down, down, up, up, down, up...
    pages = iter(range(100))
    def act(env, a):
        env.tree = screen(f"Page: Eiffel {next(pages)}", '[1] link "History"', els=[el(1, "link", "History")])
    env = FakeEnv(screen("Page: Eiffel", '[1] link "History"', els=[el(1, "link", "History")]), act)
    res, llm = run(["scroll down\n", "why: x\nscroll up\n", "why: x\nscroll down\n", "why: x\nscroll up\n",
                    "why: x\nclick 1\n", "why: x\ndone\n"], env, request="go to the history section")
    assert [a.get("text") for a in env.done if a["tool"] == "scroll"] == ["down", "up", "down"]
    assert any("scrolling back and forth" in p for p in llm.prompts)
    assert env.done[-1]["tool"] == "click"


def test_a_toggle_is_not_clicked_again_when_its_label_flips():
    # Real-site run (YouTube): the video was playing; "Pause (k)" was read as "paused" and the
    # button clicked 6 times. Its name flips Pause <-> Play, so the name-based check missed it.
    playing = screen('Page: Crab Rave', '[14] button "Pause (k)"', els=[el(14, "button", "Pause (k)")])
    paused = screen('Page: Crab Rave', '[14] button "Play (k)"', els=[el(14, "button", "Play (k)")])
    def act(env, a):
        env.tree = paused if env.tree is playing else playing
    env = FakeEnv(paused, act)
    res, llm = run(["click 14\n", "why: still paused, play it\nclick 14\n", "why: x\ndone\n"], env,
                   request="play the video")
    assert len(env.done) == 1
    assert "already clicked this same button" in llm.prompts[2]


def test_a_second_line_of_thinking_is_cut_and_the_action_follows():
    # Real-site run: line 1 reasoning, then 1000+ tokens of "Let's look... Wait... Usually..." (14 s).
    env = FakeEnv(screen("Page: Lichen", '[5] link "Fungus"', els=[el(5, "link", "Fungus")]))
    res, llm = run(["click 1\n" if False else 'why: the fungus link opens the article\nLet\'s look at the elements. ' + "Wait, maybe " * 40 + "\nclick 5\n",
                    "click 5\n", "why: opened\ndone\n"], env, request="open the article about fungi")
    assert env.done[0]["element_id"] == 5
    assert llm.prefixes[1].startswith("why: the fungus link opens the article\n")
    assert res.steps[0]["reasoning_cut"]


def test_an_app_without_a_window_gets_one_back():
    # Real run: "close button" closed the Messages window; with "(no window)" nothing could be
    # clicked and the command failed. The window is brought back before the model is asked.
    lost = NativeTree("Messages", "", ['App: Messages | Window: ""', "Menus: Messages, File", "(no window)"], {})
    back = NativeTree("Messages", "Omar", ['App: Messages | Window: "Omar"', '[6] textfield "Message" value="" (focused)'],
                      {6: el(6, "textfield", "Message")})
    def act(env, a):
        if a["tool"] == "open_app":
            env.tree = back
    env = FakeEnv(lost, act)
    async def yes(reason):
        return True
    res, llm = run(['type_submit 6 "hello"\n', "why: sent\ndone\n"], env, request="message omar hello", confirm=yes)
    assert env.done[0] == {"tool": "open_app", "text": "Messages", "element_id": None}
    assert env.done[1]["tool"] == "type_submit" and "(no window)" not in llm.prompts[0]


def test_what_the_app_reported_reaches_the_model():
    # Real run: "close button" closed the Messages window and the model only saw "(no window)".
    # The app's own notifications are passed on as they are.
    a = NativeTree("Messages", "Omar", ['App: Messages | Window: "Omar"', '[22] button "close button" subrole=AXCloseButton'],
                   {22: el(22, "button", "close button")})
    class Env(FakeEnv):
        def take_events(self):
            return ['window "Omar Reyes" closed'] if self.done else []
    env = Env(a)
    res, llm = run(["click 22\n", "why: x\ndone\n"], env)
    assert 'app reported: window "Omar Reyes" closed' in llm.prompts[1]


def test_saved_traces_hold_no_text_from_the_screen(tmp_path):
    env = FakeEnv(OPENED)

    async def execute(a):
        return NativeResult(True, "SECRET page text " * 50)
    env.execute = execute
    res, _ = run(["read\nsay: Reading.", 'why: read it\nanswer "SECRET summary"\nsay:'], env, request="summarize this")
    assert "SECRET" in res.speech                      # said out loud, and in memory...
    saved = next(tmp_path.glob("traces-*.jsonl")).read_text()
    assert "SECRET" not in saved and "850 characters" in saved and "summarize this" in saved


# ---- a real session (22 Dec): a dropdown that never got chosen from, and tabs that never got closed

def at(i, role, name, box, *states):
    return Element(i, role, name, None, list(states), None, i, None, box)


def dropdown(open_, picked=False):
    """A dropdown whose list opens where the button was."""
    if picked:
        return screen("Page: Grades", '[1] button "Undergrad"', els=[at(1, "button", "Undergrad", [0, 0, 200, 30])])
    if open_:
        return screen("Page: Grades", '[1] button "Course Level" (expanded)', '[2] option "Undergrad"',
                      els=[at(1, "button", "Course Level", [0, 0, 200, 30], "expanded"),
                           at(2, "option", "Undergrad", [0, 2, 200, 26])])
    return screen("Page: Grades", '[1] button "Course Level"', els=[at(1, "button", "Course Level", [0, 0, 200, 30])])


def test_an_option_where_the_button_was_is_not_the_same_button():
    def act(env, a):
        env.tree = dropdown(True) if a["element_id"] == 1 else dropdown(False, picked=True)
    env = FakeEnv(dropdown(False), act)
    res, llm = run(["click 1\n", "why: pick it\nclick 2\n", "why: x\ndone\n"], env, request="select a course level")
    assert [a["element_id"] for a in env.done] == [1, 2] and res.status == "done"


def test_a_list_that_closed_again_can_be_reopened():
    steps = iter([dropdown(True), dropdown(False), dropdown(True), dropdown(False, picked=True)])
    env = FakeEnv(dropdown(False), lambda env, a: setattr(env, "tree", next(steps)))
    res, llm = run(["click 1\n", "why: x\nkey Escape\n", "why: open it again\nclick 1\n", "why: x\nclick 2\n", "why: x\ndone\n"],
                   env, request="select a course level")
    assert [a["element_id"] for a in env.done] == [1, None, 1, 2]


def test_opening_a_list_is_not_done_yet():
    env = FakeEnv(dropdown(False), lambda env, a: setattr(env, "tree", dropdown(True) if a["element_id"] == 1
                                                          else dropdown(False, picked=True)))
    res, llm = run(["click 1\n", "why: x\ndone\nsay: Selected it.\n", "why: x\nclick 2\n", "why: x\ndone\n"], env,
                   request="select a course level")
    assert "nothing was picked from it yet" in llm.prompts[2] and len(env.done) == 2
    env = FakeEnv(dropdown(False), lambda env, a: setattr(env, "tree", dropdown(True)))
    res, llm = run(["click 1\n", "why: x\ndone\n"], env, request="open the course level list")
    assert len(llm.prompts) == 2   # that was all they asked for


def test_refused_repeats_do_not_end_as_done_when_nothing_was_picked():
    env = FakeEnv(dropdown(False), lambda env, a: setattr(env, "tree", dropdown(True)))
    res, _ = run(["click 1\n"] + ["why: x\nclick 1\n"] * 3, env, request="select a course level")
    assert res.status == "stuck" and "Done" not in res.speech and len(env.done) == 1


def test_try_again_does_not_switch_off_the_repeat_checks():
    env = FakeEnv(dropdown(False), lambda env, a: setattr(env, "tree", dropdown(True)))
    res, _ = run(["click 1\n"] + ["why: x\nclick 1\n"] * 3, env, request="Can you try again? Can you try again?")
    assert len(env.done) == 1


def tab_screen(names):
    return screen("App: X", "tabs:", *[f'  [{i}] tab "{n}"' for i, n in names.items()],
                  els=[el(i, "tab", n) for i, n in names.items()] + [el(9, "button", "Reload")])


def test_closes_the_tabs_the_model_picked_after_asking():
    asked = []
    async def ok(reason):
        asked.append(reason)
        return True
    env = FakeEnv(tab_screen({3: "PyTorch docs", 4: "Grades", 5: "Hugging Face"}))
    run(["close_tabs 3 5\n", "why: x\ndone\n"], env, request="close the AI tabs", confirm=ok)
    assert env.done[0]["ids"] == [3, 5]
    assert asked == ['close 2 tabs: "PyTorch docs", "Hugging Face"']
    env = FakeEnv(tab_screen({3: "PyTorch docs"}))
    _, llm = run(["close_tabs 3 9\n", "why: x\nask_user\nsay: Which?\n"], env, request="close them", confirm=ok)
    assert env.done == [] and "[9] are not tabs" in llm.prompts[1]


def test_which_tabs_is_asked_title_by_title_not_taken_from_the_numbers(monkeypatch):
    seen = []
    def yes_each(self, messages, items):
        seen.append((messages[-1]["content"], items))
        return [t in ("PyTorch docs", "Hugging Face") for t in items]
    monkeypatch.setattr(FakeLLM, "yes_each", yes_each, raising=False)
    async def ok(reason):
        return True
    env = FakeEnv(tab_screen({3: "PyTorch docs", 4: "Grades", 5: "Hugging Face"}))
    run(["close_tabs 4 5\n", "why: x\ndone\n"], env, request="close the AI tabs", confirm=ok)   # 4 is a wrong number
    assert env.done[0]["ids"] == [3, 5] and "close the AI tabs" in seen[0][0]
    env = FakeEnv(tab_screen({4: "Grades", 6: "Mail"}))
    _, llm = run(["close_tabs 4\n", "why: x\nask_user\nsay: Which?\n"], env, request="close the AI tabs", confirm=ok)
    assert env.done == [] and "none of the open tabs" in llm.prompts[1]
    env = FakeEnv(tab_screen({4: "Grades", 6: "Mail"}))
    run(["close_tabs 4\n", "why: x\ndone\n"], env, request="close this tab", confirm=ok)
    assert env.done[0]["ids"] == [4] and len(seen) == 2   # meant by place: no questions


def test_tab_numbers_from_the_tabs_line_are_not_element_numbers():
    page = screen("Page: A", "Tabs: 1. A · B (this tab) · 2. Mail · 3. C", '[2] link "Home"', els=[el(2, "link", "Home")])
    env = FakeEnv(page)
    async def ok(reason):
        return True
    run(["close_tabs 2, 3\n", "why: x\nswitch_tab 1\n", "why: x\ndone\n"], env, confirm=ok)
    assert env.done[0]["ids"] == [2, 3] and env.done[0]["names"] == ["Mail", "C"]
    assert env.done[1]["text"] == "1" and env.done[1]["element_id"] is None


def test_hints_do_not_offer_the_header_lines():
    page = screen("App: X", "Shortcuts: New Meta+N", "Every element also has actions: showmenu", "Undergrad")
    _, llm = run(["click 7\n", "why: x\ndone\n", "why: x\ndone\n"], FakeEnv(page))
    assert 'click "Undergrad"' in llm.prompts[1] and "showmenu\"" not in llm.prompts[1]


def test_a_list_that_closes_after_each_pick_can_be_opened_for_the_next():
    def box(value, open_):
        states = ["expanded"] if open_ else []
        return screen("Page: Trip", f'[1] combobox "States" value="{value}"', *(['[2] option "Ohio"', '[3] option "Utah"'] if open_ else []),
                      els=[at(1, "combobox", "States", [0, 0, 200, 30], *states)]
                          + ([at(2, "option", "Ohio", [0, 30, 200, 20]), at(3, "option", "Utah", [0, 50, 200, 20])] if open_ else []))
    after = iter([box("", True), box("Ohio", False), box("Ohio", True), box("Ohio Utah", False)])
    env = FakeEnv(box("", False), lambda env, a: setattr(env, "tree", next(after)))
    run(["click 1\n", "why: x\nclick 2\n", "why: x\nclick 1\n", "why: x\nclick 3\n", "why: x\ndone\n"], env,
        request="pick Ohio and Utah")
    assert [a["element_id"] for a in env.done] == [1, 2, 1, 3]


def test_it_looks_before_asking_who_someone_is():
    env = FakeEnv(screen('App: Brave Browser | Window: "YouTube"', '[1] link "Crab Rave"', els=[el(1, "link", "Crab Rave")]))
    outs = ["ask_user\nsay: Who is Omar?\n", 'why: x\nopen_app "Messages"\nsay:\n', "why: x\nask_user\nsay: Which Omar?\n"]
    res, llm = run(outs, env, request="Can you message Omar hello?")
    assert [a["tool"] for a in env.done] == ["open_app"] and res.speech == "Which Omar?"
    assert "haven't looked anywhere yet" in llm.prompts[1]
    # Someone on screen, or nobody named: the question stands.
    env.tree = screen('App: Mail | Window: "Reply"', "To: Priya Shah")
    assert run(["ask_user\nsay: What should I say?\n"], env, request="reply to Priya")[0].speech == "What should I say?"
    assert run(["ask_user\nsay: About what?\n"], env, request="Write an essay")[0].speech == "About what?"


def test_the_installed_app_instead_of_its_website(monkeypatch):
    from voxdom.brain import agent, prompt
    monkeypatch.setattr(prompt, "APPS", ["zoom.us", "Slack", "GitHub Desktop"])
    assert agent._app_for("https://zoom.us/start", "start a zoom meeting") == "zoom.us"
    assert agent._app_for("https://app.slack.com", "open slack") == "Slack"
    assert agent._app_for("https://github.com/x", "open github") is None
    assert agent._app_for("https://slack.com", "open the pricing page") is None


class Judge(FakeLLM):
    """A model that says yes to the items holding `word`."""
    def __init__(self, outputs, word):
        super().__init__(outputs)
        self.word = word

    def yes_each(self, messages, items, slot="{item}"):
        return [self.word in i.lower() for i in items]


def each_run(env, outs, word, request, ok=True):
    llm, asked = Judge(outs, word), []

    async def confirm(reason):
        asked.append(reason)
        return ok
    res = asyncio.run(Agent(llm, worker=Worker()).run(request, env, confirm=confirm))
    return res, asked, llm


def test_each_goes_through_an_apps_list_and_asks_once():
    rows = ["Old Navy 50% sale", "Priya Lunch?", "Uber Eats sale", "Prof. Reed Grades"]

    def mailbox():
        els = [at(1, "button", "Archive", [0, 0, 20, 10])] + [at(i + 2, "row", r, [0, 40 + 20 * i, 300, 20]) for i, r in enumerate(rows)]
        return screen('App: Mail | Window: "Inbox"', *(f'[{e.id}] {e.role} "{e.name}"' for e in els), els=els)
    picked = []

    def act(env, a):
        e = env.tree.find(a["element_id"])
        if e.role == "row":
            picked.append(e.name)
        elif e.name == "Archive":
            rows.remove(picked[-1])
            env.tree = mailbox()
    env = FakeEnv(mailbox(), act)
    res, asked, llm = each_run(env, ['each "is a sale" click "Archive"\nsay:\n', "why: x\ndone\nsay: Archived two.\n"], "sale", "archive the sales")
    assert rows == ["Priya Lunch?", "Prof. Reed Grades"] and res.status == "done"
    assert asked == ['click "Archive" for 2 items: "Old Navy 50% sale", "Uber Eats sale"']
    assert 'clicked "Archive" for 2 of the 2 items' in res.steps[0]["detail"] and "for 2 of the 2" not in str(res.speech)
    # Said no: nothing is touched.
    rows[:] = ["A sale", "B sale", "C"]
    env = FakeEnv(mailbox(), act)
    res, asked, _ = each_run(env, ['each "is a sale" click "Archive"\nsay:\n'], "sale", "archive the sales", ok=False)
    assert res.status == "cancelled" and env.done == [] and len(asked) == 1


def test_each_only_asked_which_fit_changes_nothing():
    els = [at(i + 1, "row", r, [0, 20 * i, 300, 20]) for i, r in enumerate(["Red shoes sale", "Blue hat", "Green coat sale"])]
    env = FakeEnv(screen('App: Shop | Window: "S"', *(f'[{e.id}] row "{e.name}"' for e in els), els=els))
    res, asked, llm = each_run(env, ['each "is on sale"\nsay:\n', "why: x\nanswer\nsay: Shoes and a coat.\n"], "sale", "which are on sale?")
    assert env.done == [] and asked == [] and "2 of the 3 items fit" in llm.prompts[1] and "- [1] Red shoes sale" in llm.prompts[1]


def test_a_page_read_earlier_stays_readable_for_comparing():
    from voxdom.brain import prompt
    h = [{"action": {"tool": "read", "element_id": None, "text": None}, "detail": f"{c * 3000} END{c}", "result": "ok"} for c in "ab"]
    assert "ENDa" in prompt.format_history(h) and "ENDb" in prompt.format_history(h)
    big = [dict(h[0], detail="c" * 13000 + "ENDc")] + h
    assert "ENDc" not in prompt.format_history(big) and "ENDa" in prompt.format_history(big)


class Sure(Judge):
    """Also answers "is it finished?" with probability p."""
    def __init__(self, outputs, p, word="sale"):
        super().__init__(outputs, word)
        self.p, self.asked = p, 0

    def yes(self, messages, checkpoint_before=None):
        if "a second time?" in (q := messages[-1]["content"]) or "both do that?" in q:   # see test_careful.py
            return 0.0
        self.asked += 1
        return self.p


def web(title, url, *els):
    t = screen(f"Page: {title} | {url}", *(f'[{e.id}] {e.role} "{e.name}"' for e in els), els=els)
    t.url = url
    return t


def opened(request, outs, p, *pages):
    """Every click or navigate shows the next of `pages`."""
    left = list(pages)
    env = FakeEnv(left.pop(0), lambda e, a: setattr(e, "tree", left.pop(0)) if left and a["tool"] in ("click", "navigate") else None)
    llm = Sure(outs, p)
    return asyncio.run(Agent(llm, worker=Worker()).run(request, env)), env, llm


def test_opening_one_thing_ends_when_it_is_open():
    video = web("Crab Rave", "https://v.com/watch/1", el(1, "link", "Monstercat"))
    channel = web("Monstercat", "https://v.com/@monstercat", el(1, "link", "Instagram"))
    outs = ["click 1\nsay: Opening.\n"] + ["why: x\nclick 1\n"] * 5
    res, env, _ = opened("open this video's channel", list(outs), 0.8, video, channel)
    assert res.status == "done" and len(env.done) == 1
    # Not sure it's the one: it goes on. A page of search results never is.
    assert len(opened("open this video's channel", ["click 1\nsay: x\n", "why: x\ndone\nsay: Open.\n"], 0.6, video, channel)[2].prompts) == 2
    found = web("Lichen", "https://v.com/search?q=lichen", el(1, "link", "Lichen"))
    assert len(opened("open the lichen article", ["click 1\nsay: x\n", "why: x\ndone\nsay: Open.\n"], 1.0, video, found)[2].prompts) == 2


def test_the_next_page_is_one_page():
    pages = [web("News", "https://n.com/" + q, el(1, "link", "More")) for q in ("", "?p=2", "?p=3")]
    res, env, llm = opened("go to the next page", ["click 1\nsay: Next.\n", "why: x\nclick 1\n"], 0.0, *pages)
    assert res.status == "done" and len(env.done) == 1 and llm.asked == 0


def test_a_question_or_a_second_part_is_never_ended_by_opening_a_page():
    from voxdom.brain.agent import _opens_one, _turned
    a, b = web("List", "https://n.com/a", el(1, "link", "Tower")), web("Tower", "https://n.com/tower")
    res, _, _ = opened("how tall is the tower?", ["click 1\nsay: x\n", "why: x\nanswer: 300 meters\n"], 1.0, a, b)
    assert res.status == "answer" and res.speech == "300 meters"
    for r in ("open the tower article and tell me how tall it is", "go to youtube and play crab rave", "open the first three books in new tabs",
              "find the cheapest travel book and open it", "open the article then scroll down", "search for lichen"):
        assert _opens_one(r) is None, r
    assert _opens_one("pull up the Attention Is All You Need paper") and _opens_one("Can you pull up the CS 229 Stanford course website?")
    assert _turned("https://n.com/news", "https://n.com/news?p=2") and _turned("https://s.com/a?q=x&page=2", "https://s.com/a?q=x&page=3")
    assert not _turned("https://n.com/news", "https://n.com/login") and not _turned("https://n.com/a", "https://n.com/a")


def test_stuck_is_not_turned_into_done_for_a_question_or_after_a_failure():
    def stuck(request, fail=False):
        class Env(FakeEnv):
            async def execute(self, a):
                self.done.append(dict(a))
                return NativeResult(a["element_id"] != 2, "no" if a["element_id"] == 2 else "ok")
        env = Env(screen("Page: P", '[1] button "x"', '[2] button "y"', els=[el(1, "button", "x"), el(2, "button", "y")]))
        agent = Agent(Sure(["click 1\nsay: x\n", "why: x\nclick 2\n"][: 2 if fail else 1], 0.99), worker=Worker())
        agent.max_steps = 2 if fail else 1
        return asyncio.run(agent.run(request, env))
    assert stuck("press x").status == "done"
    assert stuck("who won the cup?").status == "max_steps"
    assert stuck("press x", fail=True).status == "max_steps"


class Shop(FakeEnv):
    """A page whose list is read as items, each with its own button."""
    named = None   # what the button found is really called

    def __init__(self, items, click):
        super().__init__(screen("Page: Shop", "x"))
        self.list, self.click = list(items), click

    async def items(self):
        return [{"text": t} for t in self.list]

    async def click_in(self, item, button, allow=None):
        named = (self.named or button).lower()
        if not allow(named):
            return NativeResult(False, f'"{named}" needs its own yes')
        self.done.append(item)
        return self.click(self, item)


def test_each_says_so_when_only_part_of_it_worked():
    def click(env, item):
        if item.startswith("B"):
            return NativeResult(False, "no such button")
        env.list.remove(item)
        return NativeResult(True, "ok")
    env = Shop(["A sale", "B sale", "C sale", "D"], click)
    res, _, llm = each_run(env, ['each "is a sale" click "Archive"\nsay:\n', "why: x\ndone\nsay: Archived them all.\n",
                                 "why: x\ndone\nsay: Archived them all.\n"], "sale", "archive the sales")
    assert env.done == ["A sale", "B sale", "C sale"] and "not accepted" in llm.prompts[2]
    assert res.status == "stuck" and res.speech == '"Archive" worked for 2 of the 3, not for the other 1.'


def test_each_with_vanished_items_the_same_text_twice_and_esc():
    def remove(env, item):
        if item not in env.list:
            return NativeResult(False, "that item is no longer in the list")
        env.list = [x for x in env.list if x != item] if item.startswith("Thread") else env.list[:env.list.index(item)] + env.list[env.list.index(item) + 1:]
        return NativeResult(True, "ok")
    outs = ['each "is a sale" click "Archive"\nsay:\n', "why: x\ndone\nsay: Archived them.\n"]
    # Two alike: both go. A conversation that takes its other rows along: not a failure.
    for items, n in ((["Old Navy sale", "Old Navy sale", "D"], 2), (["Thread sale", "Thread sale", "D"], 1)):
        env = Shop(items, remove)
        res, _, _ = each_run(env, list(outs), "sale", "archive the sales")
        assert res.status == "done" and env.list == ["D"], res.steps
    # Still there after its click (a star): the first of two alike isn't clicked twice.
    env = Shop(["A sale", "A sale"], lambda e, i: NativeResult(True, "ok"))
    each_run(env, list(outs) + ["why: x\ndone\nsay: x\n"], "sale", "star the sales")
    assert env.done == ["A sale"]
    # Esc in the middle: nothing more is clicked and nothing is claimed.
    env = Shop(["A sale", "B sale", "C sale"], None)
    agent = Agent(Judge(list(outs), "sale"), worker=Worker())
    env.click = lambda e, i: (agent.cancel(), NativeResult(True, "ok"))[1]

    async def yes(_):
        return True
    res = asyncio.run(agent.run("archive the sales", env, confirm=yes))
    assert env.done == ["A sale"] and res.status == "cancelled" and res.speech == ""


def test_only_a_real_comparison_gets_the_whole_list():
    from voxdom.brain.agent import _BEST
    for t in ("the cheapest", "the most expensive one", "first three", "the latest one", "best rated"):
        assert _BEST.search(t), t
    for t in ("newsletters from last week", "is at least 4 stars", "costs at most 30", "is a top story", "most of these", "are most likely spam"):
        assert not _BEST.search(t), t


def test_what_fits_is_said_without_numbers_when_the_model_says_nothing():
    env = Shop(["Red sale", "Hat", "Coat sale"], None)
    res, _, _ = each_run(env, ['each "is on sale"\nsay:\n', "why: x\ndone\nsay:\n"], "sale", "which are on sale?")
    assert res.speech == "2 of 3: Red sale, Coat sale."


# ---------------------------------------------------------------- stopping, answers, reading, batches, traces

def stop_midway(llm, env, after=0.15, request="archive this", confirm=None):
    async def main():
        agent = Agent(llm, worker=Worker())
        t = asyncio.ensure_future(agent.run(request, env, confirm=confirm))
        await asyncio.sleep(after)
        agent.cancel()
        t.cancel()
        await asyncio.wait({t}, timeout=1)
        n = len(env.done)
        await asyncio.sleep(0.5)
        return t.cancelled(), n
    return asyncio.run(main())


def test_stop_while_the_model_writes_stops_the_model_and_its_action():
    import threading
    import time
    ended = threading.Event()

    class Slow(FakeLLM):
        def stream(self, messages, on_text=None, stop=None, **kw):
            on_text("click 1\n")
            for _ in range(100):
                if stop():
                    ended.set()
                    break
                time.sleep(0.02)
            return "click 1\nsay: ok", GenStats()

    class Env(FakeEnv):
        async def screen_rect(self, e):
            await asyncio.sleep(0.3)   # the action has started, but nothing was clicked yet
    env = Env(screen("App: Mail", '[1] button "Archive"', els=[el(1, "button", "Archive")]))
    cancelled, _ = stop_midway(Slow([]), env)
    assert cancelled and env.done == [] and ended.wait(0.3)


def test_stop_in_the_middle_of_a_batch_or_a_list():
    class Env(FakeEnv):
        async def settle(self, kind="full"):
            await asyncio.sleep(0.1)
    boxes = [el(i, "button", f"Box {i}") for i in range(1, 6)]
    env = Env(screen("App: Form", *(f'[{e.id}] button "{e.name}"' for e in boxes), els=boxes))
    _, n = stop_midway(FakeLLM(["click 1\nclick 2\nclick 3\nclick 4\nclick 5\nsay: ok\n"]), env)
    assert 1 <= n < 5 and len(env.done) == n

    class List(Shop):
        settle = Env.settle
    shop = List([f"{c} sale" for c in "ABCDEF"], lambda e, i: NativeResult(True, "ok"))

    async def yes(_):
        return True
    _, n = stop_midway(Judge(['each "is a sale" click "Archive"\nsay:\n'], "sale"), shop, confirm=yes)
    assert 1 <= n < 6 and len(shop.done) == n


def test_a_read_ahead_nobody_needs_stops_and_keeps_what_it_read(monkeypatch):
    import copy
    import threading
    from types import SimpleNamespace
    from voxdom.brain import llm as L
    monkeypatch.setattr(L, "clone_cache", copy.deepcopy)
    llm, stop = L.LLM.__new__(L.LLM), threading.Event()
    read = []

    def model(toks, cache):
        cache[0].n += toks.shape[1]
        read.append(toks.shape[1])
        if len(read) == 2:
            stop.set()
    cache = lambda n: [SimpleNamespace(n=n, state=[])]
    llm.__dict__.update(model=model, _lock=threading.RLock(), _prefix_tokens=[1] * 10, _prefix_cache=cache(10), _spec_tokens=None,
                        _spec_cache=None, _ckpts=[], render=lambda m: m, encode=lambda t: [ord(c) for c in t])
    text = "\x01" * 10 + "x" * 3000 + "\nSteps so far" + "y" * 600 + "\nRequest: " + llm.SENTINEL
    marks = lambda t: [t.index("Steps so far")]
    assert llm.prefill_screen(text, marks, stop=stop) == 1024 and read == [512, 512]
    assert len(llm._spec_tokens) == llm._spec_cache[0].n == 1034 and llm._ckpts == []
    assert llm.prefill_screen(text, marks, stop=stop) == 0 and len(read) == 2     # stopped before it began
    assert llm.prefill_screen(text, marks) == len(text.split("\nRequest")[0]) + 1 - 1034   # goes on from there
    assert len(llm._spec_tokens) == llm._spec_cache[0].n and len(llm._ckpts[0][0]) == llm._ckpts[0][1][0].n


def test_what_changes_with_every_command_comes_after_the_screen():
    from voxdom.brain import prompt
    one = prompt.user_message("a", "Page: X\nlots", [], memory='- "x"', notes="- Omar is in Messages")
    two = prompt.user_message("b", "Page: X\nlots", [], memory='- "x"\n- "a"', notes="- Omar is in Messages")
    order = [one.index(t) for t in ("Screen:", "Steps so far", "What the user told you before:", "Earlier in this conversation", "Request:")]
    assert order == sorted(order) and two.startswith(one.split("\nRequest:")[0])
    for user, _ in prompt.FEW_SHOT:
        assert user.startswith("Screen:"), user[:60]


def contacts(*names, more=True):
    els = [at(i + 1, "button", "Message", [200, 40 * i, 60, 20]) for i in range(len(names))]
    for e, n in zip(els, names):
        e.context = n
    return screen("Page: Contacts", *(f'{e.context}: [{e.id}] button "Message"' for e in els),
                  *(["--- 300 more interactive elements below (scroll down) ---"] if more else []), els=els)


GRACE = '- "message Grace"; asked: "Which Grace?"'


def picked(outs, env, request="number 3", memory=GRACE):
    _, llm = run(outs + ["why: x\nask_user\nsay: Which?\n"] * 2, env, request=request, memory=memory)
    return [a["element_id"] for a in env.done if a["tool"] == "click"], llm.prompts


def test_an_answer_never_picks_someone_with_another_name():
    # web4: "message Grace", "Which Grace?", "number 3" messaged Alan Turing 1, the third row on screen.
    env = FakeEnv(contacts("Ada Lovelace 1", "Alan Turing 1", "Grace Hopper 1", "Katherine Johnson 1"))
    clicked, prompts = picked(["click 2\nsay: x\n", "why: x\nclick 2\n", "why: x\nclick 3\n"], env)
    assert clicked == [] and 'find "Grace Hopper 3"' in prompts[1]
    # On screen: that one is clicked at once, no other.
    names = ("Alan Turing 3", "Grace Hopper 3", "Grace Hopper 1")
    assert picked(["click 2\nsay: x\n"], FakeEnv(contacts(*names)))[0] == [2]
    clicked, prompts = picked(["click 1\nsay: x\n"], FakeEnv(contacts(*names)))
    assert clicked == [] and '"Grace Hopper 3"' in prompts[1]
    assert picked(["click 3\nsay: x\n"], FakeEnv(contacts(*names)))[0] == []


def test_the_button_of_another_row_than_the_one_they_named_is_not_pressed():
    people = ("Grace Hopper 9", "Ada Lovelace 10", "Grace Hopper 1")
    go = lambda outs, request, names=people: picked(outs, FakeEnv(contacts(*names)), request=request, memory=None)
    # The row below hers, then hers.
    clicked, prompts = go(["click 2\nsay: x\n", "why: x\nclick 1\n"], "message Grace Hopper 9")
    assert clicked == [1] and 'they said "Grace Hopper 9"' in prompts[1] and "That one is [1]" in prompts[1]
    # Another number, and hers isn't on the screen.
    clicked, prompts = go(["click 3\nsay: x\n"], "message Grace Hopper 12")
    assert clicked == [] and 'find "Grace Hopper 12"' in prompts[1]
    # Insisting is fine: it may be right.
    assert go(["click 2\nsay: x\n", "why: x\nclick 2\n"], "message the one below Grace Hopper 9")[0] == [2]
    # Both were named, or none exactly.
    assert go(["click 2\nsay: x\n"], "message Grace Hopper 9 and Ada Lovelace 10")[0] == [2]
    assert go(["click 2\nsay: x\n"], "message Ada")[0] == [2]


def test_answers_that_are_fine_are_left_alone():
    three = ("Grace Kelly", "Grace Hopper", "Grace Jones", "Alan Turing")
    assert picked(["click 3\nsay: x\n"], FakeEnv(contacts(*three, more=False)))[0] == [3]                      # by place
    assert picked(["click 4\nsay: x\n"], FakeEnv(contacts(*three)), request="Alan, sorry")[0] == [4]            # another name
    assert picked(["click 4\nsay: x\n"], FakeEnv(contacts(*three)), request="open the last chat")[0] == [4]     # a new request
    assert picked(["click 4\nsay: x\n"], FakeEnv(contacts(*three)), memory='- "message Grace"; said: "Sent."')[0] == [4]
    from voxdom.brain.agent import _asked_about
    assert _asked_about(GRACE + '\n- "number 3" -> did: x; asked: "On which phone?"', "the second one") == "message Grace number 3"
    for new in ("yes", "Message Omar", "click Settings", "book a flight", "open the last chat"):
        assert _asked_about(GRACE, new) is None, new
    grades = screen("Page: Courses", els=[at(1, "link", "Grades", [0, 0, 90, 20]), at(2, "link", "Biology 101", [0, 20, 90, 20])])
    assert picked(["click 2\nsay: x\n"], FakeEnv(grades), request="the second one", memory='- "Check my grades"; asked: "Which?"')[0] == [2]
    # Only rows of one list are compared: this is a menu elsewhere on the screen.
    apart = screen("Page: Chat", els=[at(1, "link", "Grace Hopper", [0, 0, 90, 20]), at(2, "link", "Next page", [400, 0, 90, 20])])
    assert picked(["click 2\nsay: x\n"], FakeEnv(apart), request="the second one")[0] == [2]


def test_other_ways_to_say_number_three():
    for said in ("message number three", "the third one", "3"):
        env = FakeEnv(contacts("Ada Lovelace 1", "Alan Turing 1", "Grace Hopper 1"))
        assert picked(["click 2\nsay: x\n"], env, request=said)[0] == [], said


def test_the_second_one_is_not_number_one():
    env = FakeEnv(contacts("Grace Hopper 1", "Grace Hopper 2", "Grace Hopper 3"))
    assert picked(["click 2\nsay: x\n"], env, request="the second one")[0] == [2]


def test_opening_something_may_take_many_pages_but_not_in_circles():
    pages = [web(f"P{i}", f"https://n.com/{i}", el(1, "link", f"L{i}")) for i in range(9)]
    outs = ["click 1\nsay: x\n"] + ["why: x\nclick 1\n"] * 7 + ["why: x\ndone\nsay: Open.\n"]
    res, env, _ = opened("open the syllabus", list(outs), 0.2, *pages)
    assert res.status == "done" and len(env.done) == 8
    res, env, _ = opened("open the syllabus", list(outs), 0.2, *(pages[:3] * 3))
    assert res.status == "stuck" and len(env.done) == 6
    from voxdom.brain.agent import _opens_one
    assert _opens_one("Open Gmail. Archive the newest one.") is None and _opens_one("Open Gmail.")


def test_volume_goes_up_as_often_as_asked():
    env = FakeEnv(screen("App: Music"))
    outs = ["key VolumeUp\nsay: x\n", "why: x\nkey VolumeUp\n", "why: x\nkey VolumeUp\n", "why: x\ndone\nsay: Louder.\n"]
    res, _ = run(list(outs), env, request="turn the volume up three times")
    assert len(env.done) == 3 and res.status == "done"
    env.done.clear()
    run(list(outs), env, request="turn the volume up")
    assert len(env.done) == 1


def test_a_list_is_scrolled_to_its_end_only_when_that_is_needed():
    class Long(Shop):
        async def items(self, whole=True):
            asked.append(whole)
            return [{"text": t} for t in self.list]
    for line, request, whole in (('each "is a sale"', "which are on sale?", False), ('each "is a sale"', "list all the sales", True),
                                 ('each "is a sale" click "Archive"', "archive the sales", True)):
        asked = []
        each_run(Long(["A sale", "B"], lambda e, i: NativeResult(True, "ok")), [line + "\nsay:\n", "why: x\ndone\nsay: x\n"], "sale", request)
        assert asked == [whole], request


def test_read_with_the_number_of_a_tab_reads_that_tab():
    class Env(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            return NativeResult(True, ("Statue " if a["tool"] == "read_tabs" else "Eiffel ") * 60)
    env = Env(screen("Page: Eiffel Tower", "Tabs: 1. Eiffel Tower (this tab) · 2. Statue of Liberty", '[2] link "Paris"', els=[el(2, "link", "Paris")]))
    res, llm = run(["read 2\nsay: x\n", "why: x\nread\n", 'why: x\nread [2] "Statue of Liberty"\n', "why: x\nread 1\n", "why: x\nanswer: 1886\n"],
                   env, request="which is older?")
    assert [(a["tool"], a.get("ids")) for a in env.done] == [("read_tabs", [2]), ("read", None), ("read_tabs", [2]), ("read", None)]
    # The same text isn't put in the prompt again: it's told where it is.
    assert [s["status"] for s in res.steps[:4]] == ["ok", "ok", "repeat", "repeat"]
    assert "step 1 already read this exact text" in llm.prompts[3] and "step 2 already read" in llm.prompts[4]
    assert llm.prompts[4].count("Statue Statue") == llm.prompts[1].count("Statue Statue") and res.speech == "1886"


def month(name, first, node=0):
    """A calendar: the same dates sit elsewhere in another month."""
    days = [at(i + 3, "link", str(i), [40 * ((i + first) % 7), 20 * ((i + first) // 7), 30, 20]) for i in range(1, 15)]
    els = [at(3, "link", "Next", [300, 0, 20, 20])] + days
    for e in els:
        e.backend_id = node + e.id
    return screen("Page: Calendar", name, *(f'[{e.id}] link "{e.name}"' for e in els), els=els)


def test_a_batched_number_is_not_used_in_another_month():
    # web4 pick-date: click 3 three times (Next), then click 14, which was the 11th of the first month.
    for page in (False, True):
        months = [month(n, f, 100 * i) for i, (n, f) in enumerate((("Dec", 1), ("Jan", 4), ("Feb", 0), ("Mar", 0)))]
        for m in months if page else ():
            m.target_id = "t"
        left = months[1:]
        env = FakeEnv(months[0], lambda e, a: setattr(e, "tree", left.pop(0)) if a["element_id"] == 3 and left else None)
        _, llm = run(["click 3\nclick 3\nclick 3\nclick 14\nsay: x\n", "why: x\ndone\n", "why: x\ndone\n"], env, request="set the date to March 14")
        assert [a["element_id"] for a in env.done] == [3, 3, 3], page      # Next is clearly the same button
        assert "the screen changed" in llm.prompts[1]


def test_the_same_node_or_place_is_still_the_same_element():
    from voxdom.brain.agent import _same_element
    a, b = month("Dec", 1), month("Dec", 3)
    assert _same_element(a, a, 14) == 14 and _same_element(a, b, 14) is None
    a.target_id = b.target_id = "t"
    assert _same_element(a, b, 14) == 14   # a page's own node, only moved


def people(*labels):
    """Two people, then buttons: above the list, or (label, y) beside a row."""
    els = [at(i + 1, "row", n, [0, 100 + 20 * i, 100, 20]) for i, n in enumerate(("Ada Lovelace", "Alan Turing"))]
    for i, b in enumerate(labels):
        name, y = b if isinstance(b, tuple) else (b, 0)
        els.append(at(i + 5, "button", name, [100, y, 50, 20]))
    return screen('App: Social | Window: "People"', *(f'[{e.id}] {e.role} "{e.name}"' for e in els), els=els)


def test_a_rows_button_is_the_one_asked_for():
    for button, labels, clicked in (("Follow", ["Unfollow"], None), ("Follow", ["Following"], None), ("Follow", ["Follow back"], 5),
                                    ("Archive", ["Archive all"], None), ("Archive", ["Archive all", "Archive"], 6),
                                    ("Archive", ["Archive message", "Archive thread"], None),   # which one?
                                    ("Archive", ["Archive and Delete"], None),                  # needs its own yes
                                    ("Follow", [("Follow", 120), ("Follow", 100)], 6)):         # the one beside Ada
        env = FakeEnv(people(*labels))
        each_run(env, [f'each "is Ada" click "{button}"\nsay:\n', "why: x\nask_user\nsay: x\n"], "ada", f"{button} Ada")
        assert [a["element_id"] for a in env.done if a["element_id"] > 2] == ([clicked] if clicked else []), labels


def test_a_pages_button_that_does_more_than_was_agreed_is_refused():
    shop = Shop(["A sale", "B"], lambda e, i: NativeResult(True, "ok"))
    shop.named = "Archive and Delete"
    res, _, _ = each_run(shop, ['each "is a sale" click "Archive"\nsay:\n', "why: x\nask_user\nsay: x\n"], "sale", "archive the sale")
    assert shop.done == [] and res.steps[0]["status"] == "error" and "needs its own yes" in res.steps[0]["detail"]


def test_opening_links_that_act_is_asked_about():
    class Links(Shop):
        async def items(self):
            return [{"text": t, "href": f"https://n.com/unsubscribe?u={i}"} for i, t in enumerate(self.list)]
    for ok in (False, True):
        shop = Links(["A sale", "B"], None)
        _, asked, _ = each_run(shop, ['each "is a sale" open\nsay:\n', "why: x\ndone\n"], "sale", "open the sale", ok=ok)
        assert len(asked) == 1 and len(shop.done) == ok


def test_rows_of_one_list_are_not_mixed_with_the_sidebars():
    from voxdom.brain.agent import _rows
    side = [at(i, "row", f"Mailbox {i}", [0, 20 * i, 200, 20]) for i in range(1, 9)]
    mails = [at(i, "row", f"A longer message row {i}", [200, 20 * i, 600, 20]) for i in range(10, 14)]
    assert _rows(screen("App: Mail", els=side + mails)) == mails
    # An outline's indented rows are one list: full width less the indent, or as wide as their text.
    outline = [at(i, "treeitem", f"Folder {i}", [16 * (i % 4), 20 * i, 300 - 16 * (i % 4), 20]) for i in range(1, 9)]
    assert _rows(screen("App: Files", els=outline)) == outline
    ragged = [at(i, "treeitem", f"Folder {i}", [12 * (i % 3), 20 * i, 80 + 9 * i, 20]) for i in range(1, 7)]
    assert _rows(screen("App: Files", els=ragged)) == ragged
    bare = [at(i, "row", f"Row {i}", None) for i in range(1, 4)]
    assert _rows(screen("App: Old", els=bare)) == bare


def test_only_the_browsers_own_tabs_are_closed():
    els = [el(1, "tab", "Reviews"), el(2, "tab", "AI news"), el(3, "tab", "Weather")]
    t = screen("Page: Shop", *(f'[{e.id}] tab "{e.name}"' for e in els), els=els)
    t.window_id = lambda i: None if i == 1 else i   # 1 is drawn on the page
    asked = []

    class Tabs(Judge):
        def yes_each(self, messages, items, slot="{item}"):
            asked.append(items)
            return ["ai" in i.lower() for i in items]
    env = FakeEnv(t)
    asyncio.run(Agent(Tabs(["close_tabs 1 2\nsay: x\n", "why: x\ndone\n"], "x"), worker=Worker()).run("close the AI tabs", env))
    assert asked[0] == ["AI news", "Weather"] and env.done[0]["ids"] == [2]


def test_a_new_page_in_an_app_whose_address_stays_the_same():
    from voxdom.brain.agent import _new_page
    h = {"result": "ok", "action": {"tool": "click"}}
    a, b = screen('App: Slack | Window: "general"'), screen('App: Slack | Window: "random"')
    a.url = b.url = "https://app.slack.com/"
    assert _new_page(h, a, b) and not _new_page(h, a, a)
    a.target_id = b.target_id = "t"   # a web page: its title alone (a count of new mail) doesn't make it another
    assert not _new_page(h, a, b)


def test_traces_keep_what_was_done_but_not_what_the_screen_said():
    import json
    from voxdom.brain.agent import _without_screen_text
    secret = "Biopsy"
    t = _without_screen_text({"request": "archive the Uber email", "status": "stuck", "speech": f"The {secret} one?", "steps": [
        {"raw": f' the {secret} mail is open\nclick 7\nclick "{secret} results"\nsay: Opening {secret}', "status": "ok", "detail": "clicked [7] at (1,2)",
         "gen_ms": 5, "url": f"https://mail.com/inbox?q={secret}",
         "then": [{"action": {"tool": "click", "element_id": None, "text": f"{secret} results"}, "status": "error", "role": None,
                   "target": secret, "detail": f'no "{secret} results" here'}]},
        {"raw": 'find "Uber"\nsay: x', "status": "ok", "detail": f"found '{secret}'"},
        {"raw": f"navigate https://a.com/x?q={secret}", "status": "ok", "detail": f"opened https://a.com/x?q={secret}"},
        {"raw": f"ask_user: Which {secret}?", "status": "skipped", "detail": ""}]})
    assert secret not in json.dumps(t) and "Uber" in t["steps"][1]["raw"]
    s = t["steps"][0]
    assert '"tool": "click", "element_id": 7' in s["raw"] and s["status"] == "ok" and s["gen_ms"] == 5
    assert s["detail"] == "clicked [7] at (1,2)" and s["url"] == "mail.com" and '"a.com"' in t["steps"][2]["raw"]
    from voxdom.brain.agent import screen_parts
    for d, kept in (("selected Biology 101 results", "selected"), ("opened https://a.com/Biopsy", "opened"), ("Biopsy results are in", ""),
                    ("typed 12 chars into [2] and pressed Enter", "typed 12 chars into [2] and pressed Enter")):
        saved = _without_screen_text({"request": "x", "steps": [{"raw": "", "detail": d}]})["steps"][0]["detail"]
        assert saved.split("[", 1)[0].strip() == kept.split("[", 1)[0].strip() and "Bio" not in saved, saved
    assert set(screen_parts('toolbar:\n  x\nbiopsy results:\n  y')) == {"toolbar", "other"}
    assert s["then"][0]["status"] == "error" and s["then"][0]["action"]["tool"] == "click" and "ask_user" in t["steps"][3]["raw"]


def test_the_app_is_the_one_in_front():
    from voxdom.brain.fastpath import match
    for said in ("close the app", "quit this app", "Quit the application.", "close app"):
        assert match(said) == {"tool": "quit_app", "element_id": None, "text": ""}, said
    assert match("open the app") is None and match("close all apps") is None and match("quit everything") is None
    assert match("quit the App Store")["text"] == "App Store" and match("quit the slack app")["text"] == "Slack"
    front = screen("App: Notes")
    front.app, front.apps = "Notes", ["App Store", "WhatsApp", "Notes"]
    for text in ("", "App"):
        agent = Agent(FakeLLM([]), worker=Worker())
        agent._request = agent._request_words = "close the app"
        assert agent._other_app({"tool": "quit_app", "text": text}, front) is None
    env = FakeEnv(front)
    run(['quit_app "App"\nsay: ok\n', "why: x\ndone\n"], env, request="close the app")
    assert env.done[0]["tool"] == "quit_app" and not env.done[0]["text"]


def test_evals_keep_out_of_the_users_logs_and_notes():
    import inspect
    from voxdom import evals
    src = inspect.getsource(evals.cmd_eval)
    assert src.index("brain_agent.LOG_DIR, agent.notes =") < src.index("await agent.warm()")


def test_a_list_that_goes_on_past_the_limit_is_said_to():
    env = Shop(["Red sale", "Hat", "Coat sale"], None)
    env.items_more = True
    res, _, _ = each_run(env, ['each "is on sale"\nsay:\n', "why: x\ndone\nsay:\n"], "sale", "which are on sale?")
    assert res.speech == "2 of the first 3: Red sale, Coat sale."


def test_a_number_whose_thing_closed_says_what_it_was():
    lines = [f"Row {i} with some words to make the screen long enough" for i in range(40)]
    date, day = el(1, "textbox", "Date"), el(2, "link", "14")
    closed = screen("Page: Dates", '[1] textbox "Date"', *lines, els=[date])

    def close(env, a):
        env.tree = closed
    env = FakeEnv(screen("Page: Dates", '[1] textbox "Date"', *lines, '[2] link "14"', els=[date, day]), close)
    res, llm = run(["click 1\nsay:\n", "why: x\nclick 2\nsay:\n", "why: x\ndone\nsay:\n"], env)
    assert '[2] "14" has gone from the screen' in llm.prompts[2] and [a["element_id"] for a in env.done] == [1]


def test_a_list_that_was_only_opened_is_not_a_choice_made():
    class Env(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            return NativeResult(True, "opened dropdown [1]; choose the option next" if a["tool"] == "select" else "ok")
    env = Env(screen("Page: Video", '[1] button "Speed"', '[2] menuitem "1.5"', els=[el(1, "button", "Speed"), el(2, "menuitem", "1.5")]))
    res, _ = run(['select 1 "1.5"\nsay:\n', "why: x\ndone\nsay: Speed is 1.5.\n", "why: x\nclick 2\nsay:\n", "why: x\ndone\nsay:\n"], env)
    assert [a["tool"] for a in env.done] == ["select", "click"] and res.status == "done"


def test_turning_on_what_is_on_already_does_not_turn_it_off():
    def clicks(request, states):
        e = el(1, "button", "Subtitles/closed captions")
        e.states = states
        env = FakeEnv(screen("Page: Video", '[1] button "Subtitles/closed captions"', els=[e]))
        run(["click 1\nsay:\n", "why: x\ndone\nsay: On.\n"], env, request)
        return len(env.done)
    assert clicks("turn on captions", ["pressed"]) == 0
    assert clicks("turn on captions", []) == 1 and clicks("turn the captions off", ["pressed"]) == 1
    assert clicks("turn on the lights", ["pressed"]) == 1   # another button than the one meant: not this rule's business


def test_going_back_from_another_page_is_not_a_repeat():
    lst = screen("Page: Books", '[1] link "Red"', '[2] link "Blue"', els=[el(1, "link", "Red"), el(2, "link", "Blue")])

    def go(env, a):
        env.tree = lst if a["tool"] == "back" else screen(f'Page: Book {a["element_id"]}', "text")
    env = FakeEnv(lst, go)
    run(["click 1\nsay:\n", "why: x\nback\nsay:\n", "why: x\nback\nsay:\n", "why: x\nclick 2\nsay:\n", "why: x\nback\nsay:\n", "why: x\ndone\nsay:\n"], env, "compare the books")
    assert [a["tool"] for a in env.done] == ["click", "back", "click", "back"]   # the second in a row is one


def test_what_was_done_before_does_not_stop_the_rest_of_a_batch():
    def pick(env, a):
        names.append(env.tree.elements[a["element_id"]].name)
        env.tree = screen("Page: States", f"picked {len(names)}", '[1] option "Alaska"', '[2] option "Nevada"', els=els)
    els, names = [el(1, "option", "Alaska"), el(2, "option", "Nevada")], []
    env = FakeEnv(screen("Page: States", '[1] option "Alaska"', '[2] option "Nevada"', els=els), pick)
    run(["click 1\nsay:\n", "why: x\nclick 1\nclick 2\nsay:\n", "why: x\ndone\nsay:\n"], env, "pick Alaska and Nevada")
    assert names == ["Alaska", "Nevada"]


def test_the_cheapest_is_not_opened_before_the_prices_were_compared():
    def shop(request):
        env = Shop(["Red book £45", "Blue book £23", "Green book £36"], None)
        env.tree = screen("Page: Books", '[1] link "Red book"', '[2] link "Blue book"', els=[el(1, "link", "Red book"), el(2, "link", "Blue book")])
        _, llm = run(["click 1\nsay:\n", "why: x\nclick 2\nsay:\n", "why: x\ndone\nsay:\n"], env, request)
        return [a["element_id"] for a in env.done], llm.prompts[1]
    done, prompt = shop("open the cheapest book")
    assert done == [2] and "- [2] Blue book £23" in prompt and "- Green book £36" in prompt
    assert shop("open the red book, then the blue one")[0] == [1, 2]


def test_what_a_new_tab_turned_out_to_be_is_in_the_steps():
    from voxdom.brain.prompt import format_history
    h = {"action": {"tool": "open_tabs", "element_id": None, "text": None}, "detail": 'opened 1 new tab(s) behind this one: "Ile aux Cygnes"', "result": "ok"}
    assert "Ile aux Cygnes" in format_history([h])


def test_a_listed_item_further_down_gets_a_number_that_opens_it(monkeypatch):
    class Books(Shop):
        async def items(self):
            return [{"text": t, "href": f"https://b.test/{n}"} for n, t in enumerate(self.list)]

    def books(sure):
        monkeypatch.setattr(FakeLLM, "yes", lambda self, *a, **k: sure, raising=False)
        env = Books(["Red book £45", "Blue book £23", "Green book £36"], None)
        env.tree = screen("Page: Books", '[1] link "Red book"', els=[el(1, "link", "Red book")])
        env.on_action = lambda env, a: setattr(env, "tree", screen("Page: Blue", "text"))
        res, llm = run(["click 1\nsay:\n", "why: x\nclick 1001\nsay:\n", "why: x\ndone\nsay: Here.\n"], env, "open the cheapest book")
        return res, llm, [(a["tool"], a["text"]) for a in env.done]
    res, llm, done = books(0.4)
    assert "- [1001] Blue book £23" in llm.prompts[1] and done == [("navigate", "https://b.test/1")]
    assert 'click [1001] "Blue book £23"' in llm.prompts[2]
    res, llm, _ = books(0.6)
    assert res.status == "done" and len(llm.prompts) == 2   # it's the one chosen from the list: no more steps


def test_done_waits_for_a_planned_action_that_was_not_run():
    a = el(1, "option", "Alaska")

    def pick(env, act):
        env.tree = screen("Page: States", '[3] option "Nevada"', els=[el(3, "option", "Nevada")]) if len(env.done) == 1 else screen("Page: States", "both")
    env = FakeEnv(screen("Page: States", '[1] option "Alaska"', '[2] option "Texas"', els=[a, el(2, "option", "Texas")]), pick)
    res, _ = run(["click 1\nclick 2\nsay:\n", "why: x\ndone\nsay: Both.\n", "why: x\nclick 3\nsay:\n", "why: x\ndone\nsay: Both.\n"], env, "pick Alaska and Nevada")
    assert len(env.done) == 2 and res.status == "done"
