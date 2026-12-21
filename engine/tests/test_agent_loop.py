"""The agent loop with a scripted model and a fake screen: replays of real failures."""
import asyncio
import concurrent.futures

from voxdom.brain.agent import Agent
from voxdom.brain.llm import GenStats
from voxdom.browser.tree import Element
from voxdom.native.session import NativeResult, NativeTree


def el(i, role, name):
    return Element(i, role, name, None, [], None, i, None, [0, 20 * i, 10, 10])


def screen(*lines, els=()):
    return NativeTree("Brave Browser", "w", list(lines), {e.id: e for e in els})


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

    def prefill_screen(self, messages, checkpoint_before=None):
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
