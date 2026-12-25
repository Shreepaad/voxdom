"""Doing what was asked and nothing more: when it stops, what it won't press or pick again, and how evals check it."""
import asyncio

import pytest

from test_agent_loop import CHAT, FakeEnv, FakeLLM, Worker, el, screen, yes
from voxdom.brain import prompt
from voxdom.brain.agent import ENOUGH, NOT_AGAIN, Agent, _MANY, _control, _last_turn, _undoes, _went_out
from voxdom.brain.memory import Memory
from voxdom.browser.tree import MAX_ROW, ROW, ROW_END, _join_rows
from voxdom.evals import _MAC_KEYS, did_only, load_tasks
from voxdom.native.session import NativeResult

BETWEEN = (ENOUGH + NOT_AGAIN) / 2


# --- evals: tasks and what they allow

def test_each_way_of_saying_it_is_a_task_of_its_own(tmp_path):
    f = tmp_path / "t.yaml"
    f.write_text('- {id: close, url: /desk.html, ways: ["close this", "get rid of this"], did: [close]}\n'
                 "- {id: plain, url: /mail.html, request: archive this}\n")
    a, b, plain = load_tasks(str(f))
    assert [(t["id"], t["request"]) for t in (a, b)] == [("close/1", "close this"), ("close/2", "get rid of this")]
    assert all(t["url"] == "/desk.html" and t["did"] == ["close"] and "ways" not in t for t in (a, b))
    assert plain == {"id": "plain", "url": "/mail.html", "request": "archive this"}


@pytest.mark.parametrize("task, fine, wrong", [
    ({"did": ["send hi"]}, [["send hi"]], [[], ["send hi", "stop"], ["send hi", "send hi"]]),
    ({"did": []}, [[]], [["close Calendar"]]),
    ({"did": ["back", "open Lunch"]}, [["back", "open Lunch"]], [["open Lunch", "back"]]),
    ({"did_one_of": [["close A"], ["quit A"]]}, [["close A"], ["quit A"]], [[], ["close A", "quit A"], ["close B"]]),
    ({"did_match": ["^send .*summary", "^open"]}, [["send fix the summary", "open Mail"]],
     [["send fix the summary"], ["open Mail", "send fix the summary"], ["send fix the summary", "open Mail", "stop"]]),
    ({"did_set": ["delete A", "delete B"]}, [["delete A", "delete B"], ["delete B", "delete A"]],
     [["delete A"], ["delete A", "delete A"], ["delete A", "delete B", "delete C"]]),
])
def test_only_what_the_task_allows_was_done(task, fine, wrong):
    assert [did_only(task, d) for d in fine] == [""] * len(fine)
    assert all(did_only(task, d) for d in wrong)
    assert did_only(task, None)   # the page is gone, so nobody knows


def test_a_task_that_does_not_say_what_may_be_done_is_not_checked():
    assert did_only({"check": "true"}, ["anything"]) == "" and did_only({}, None) == ""


# --- tree: a table's row on one line

def test_cells_of_a_row_are_joined_and_other_lines_stay():
    out = _join_rows(["# Inbox", ROW, '[1] link "Lunch?"', "Priya", "3:41 PM", ROW_END, ROW, '[2] link "Notes"', "Omar", ROW_END, "Footer"])
    assert out == ["# Inbox", '[1] link "Lunch?" · Priya · 3:41 PM', '[2] link "Notes" · Omar', "Footer"]


def test_a_row_of_one_cell_or_none_is_left_as_it_is():
    assert _join_rows([ROW, "    Priya", ROW_END, ROW, ROW_END, "after"]) == ["    Priya", "after"]


def test_a_row_too_long_for_one_line_keeps_its_lines():
    cells = ["  " + "a" * MAX_ROW, "  Priya"]
    assert _join_rows([ROW, *cells, ROW_END]) == cells


def test_a_row_that_holds_more_than_cells_keeps_its_lines():
    for other in ("## Heading", "list:", "--- 3 more elements below ---"):
        assert _join_rows([ROW, "Priya", other, ROW_END]) == ["Priya", other]


def test_a_table_inside_a_row():
    out = _join_rows([ROW, "  Priya", ROW, "    Mon", "    9:00", ROW_END, ROW, "    Tue", "    10:00", ROW_END, ROW_END])
    assert len(out) == 1 and out[0].startswith("  Priya")
    assert [c.strip() for c in out[0].split("·")] == ["Priya", "Mon", "9:00", "Tue", "10:00"]
    # The outer row can't be joined: the inner one still is.
    out = _join_rows([ROW, "  list:", ROW, "    Mon", "    9:00", ROW_END, ROW_END])
    assert out == ["  list:", "    Mon · 9:00"]


def test_a_joined_row_keeps_its_indentation():
    assert _join_rows(["table:", ROW, "    Priya", "      3:41 PM", ROW_END]) == ["table:", "    Priya · 3:41 PM"]


@pytest.mark.parametrize("name", ["site_inbox", "github_repo", "wikipedia"])
def test_no_row_marks_are_left_on_a_real_page(tree, name):
    text = tree(name).text()
    assert ROW not in text and ROW_END not in text


# --- agent: the small parts

def chat(*said, draft=""):
    box = el(6, "textarea", "Message")
    box.value = draft
    return screen("Page: Chat", *said, f'[6] textarea "Message" value="{" ".join(draft.split())}"', '[7] button "Send"',
                  els=[box, el(7, "button", "Send")])


def test_a_message_went_out_when_it_left_its_field_and_is_on_screen():
    assert _went_out(chat(draft="See you at 5"), chat("You: See you at 5")) == "see you at 5"


def test_a_message_did_not_go_out():
    draft = chat(draft="See you at 5")
    assert _went_out(draft, draft) == ""                                                   # still in its field
    assert _went_out(draft, chat("You: See you at 5", draft="See you at 5")) == ""
    assert _went_out(draft, chat("Priya: hi")) == ""                                       # deleted
    assert _went_out(chat("Omar: See you at 5", draft="See you at 5"), chat("Omar: See you at 5")) == ""   # there before
    assert _went_out(chat(), chat("Priya: hi")) == "" and _went_out(None, chat("Priya: hi")) == ""


def test_a_message_of_several_lines_went_out():
    assert _went_out(chat(draft="Hi Priya\nSee you at 5"), chat("You: Hi Priya See you at 5"))


def test_the_same_kind_of_control_wherever_it_is():
    click = {"tool": "click", "element_id": 1, "text": None}
    assert _control(click, el(1, "button", "Close")) == _control(click, el(9, "button", "Close")) is not None
    assert _control(click, el(1, "button", "Close")) != _control(click, el(1, "button", "Send"))
    assert _control(click, el(1, "link", "Lunch?")) is None
    key = lambda k: _control({"tool": "key", "text": k}, None)
    assert key("Meta+W") == key("Meta+W") != key("Enter")
    assert _control({"tool": "quit_app", "text": "Mail"}, None) is not None
    assert _control({"tool": "type", "text": "hi"}, el(1, "textarea", "Message")) is None


def remembered(*turns):
    m = Memory()
    for t in turns:
        m.remember(*t)
    return m.text()


def test_the_last_turn_is_what_it_did_and_whether_it_asked():
    assert _last_turn(None) == {} and _last_turn("") == {}
    mem = remembered(("open mail", "done", 'click "Mail"', "Opened."), ("close this", "done", 'click "Close"; click "Close"', "Done."))
    assert _last_turn(mem) == {"did": 'click "Close"; click "Close"'}
    last = _last_turn(remembered(("message Priya", "ask_user", 'click "Chats"', "Which Priya?")))
    assert last["did"] == 'click "Chats"' and last["asked"]
    # A question before the last turn has been answered already.
    mem = remembered(("message Priya", "ask_user", "", "Which Priya?"), ("number 2", "done", 'click "Priya 2"', ""))
    assert _last_turn(mem) == {"did": 'click "Priya 2"'}
    assert _last_turn(remembered(("how late is it?", "answer", "", "Five."))) == {}


# --- agent: a whole command

class Careful(FakeLLM):
    """Also answers the questions about the request (`kind`, `wrong`) and about what was done so far (`enough`, one
    score per time it's asked, the last one from then on). Told which words to start with, it does."""
    def __init__(self, outputs, enough=(0.0,), kind=prompt.ASKS, sure=1.0, wrong=0.0):
        super().__init__(outputs)
        self.enough, self.kind, self.sure, self.wrong = list(enough), kind, sure, wrong

    def stream(self, messages, first_words=(), **kw):
        while first_words and not self.outputs[0].startswith(first_words):
            self.outputs.pop(0)
        return super().stream(messages, first_words=first_words, **kw)

    def choose(self, messages, options):
        return self.kind, self.sure

    def yes(self, messages, checkpoint_before=None):
        if checkpoint_before:       # is the screen finished?
            return 1.0
        if not self.prompts:        # asked before the first step
            return self.wrong
        return self.enough.pop(0) if len(self.enough) > 1 else self.enough[0]


def command(request, outputs, env, memory=None, **judged):
    llm = Careful(outputs, **judged)
    return asyncio.run(Agent(llm, worker=Worker()).run(request, env, memory=memory, confirm=yes)), llm


class Desk(FakeEnv):
    """Windows on top of each other: closing one brings up the next, with the same buttons."""
    def __init__(self, *windows, fails=()):
        self.windows, self.fails = list(windows), list(fails)
        super().__init__(self.front())

    def front(self):
        w = self.windows[0]
        return screen(f'App: Desk | Window: "{w}"', f"{w} window", '[1] button "Close"', '[2] button "Zoom in"',
                      els=[el(1, "button", "Close"), el(2, "button", "Zoom in")])

    async def execute(self, a):
        self.done.append(dict(a))
        if len(self.done) in self.fails:
            return NativeResult(False, "something is in front of it")
        if a["element_id"] == 1 or a["text"] == "Meta+W":
            self.windows.pop(0)
            self.tree = self.front()
        return NativeResult(True, "ok")


CLOSE = ["click 1\nsay: Closing it.\n", "why: x\nclick 1\n", "why: x\ndone\n"]


def test_it_stops_once_everything_asked_for_is_done():
    desk = Desk("Calendar", "Photos", "Mail")
    res, llm = command("close this window", CLOSE, desk, enough=[1.0])
    assert res.status == "done" and desk.windows == ["Photos", "Mail"] and len(llm.prompts) == 1


def test_it_goes_on_while_something_is_left():
    desk = Desk("Calendar", "Photos", "Mail")
    res, _ = command("close this window and the next", CLOSE, desk, enough=[0.0, 1.0])
    assert res.status == "done" and desk.windows == ["Mail"]


def test_a_question_still_gets_its_answer():
    desk = Desk("Calendar", "Photos")
    res, _ = command("what is behind this window?", ["click 1\n", "why: x\nanswer: Your photos.\n"], desk, enough=[1.0])
    assert res.status == "answer" and res.speech == "Your photos."


def test_it_does_not_stop_after_a_step_that_failed():
    desk = Desk("Calendar", "Photos", "Mail", fails=[1])
    another_way = [CLOSE[0], "why: x\nkey Meta+W\n", CLOSE[2]]
    res, _ = command("close this window", another_way, desk, enough=[1.0])
    assert len(desk.done) == 2 and desk.windows == ["Photos", "Mail"] and res.status == "done"
    # Also when an earlier step worked.
    desk = Desk("Calendar", "Photos", "Mail", fails=[2])
    command("close this window and the next", CLOSE[:2] + another_way[1:], desk, enough=[0.0, 1.0])
    assert len(desk.done) == 3 and desk.windows == ["Mail"]


def test_it_does_not_stop_before_typed_text_is_sent():
    def act(env, a):
        env.tree = chat(draft="See you at 5") if a["tool"] == "type" else chat("You: See you at 5")
    env = FakeEnv(chat(), act)
    res, llm = command("tell Priya see you at 5", ['type 6 "See you at 5"\n', "why: x\nclick 7\n", "why: x\nclick 7\n"], env, enough=[1.0])
    assert [a["tool"] for a in env.done] == ["type", "click"] and res.status == "done" and len(llm.prompts) == 2


def test_a_complaint_only_gets_a_reply():
    outs = ["click 1\nsay: Closing it.\n", "answer: Sorry, I closed one too many.\n"]
    mem = remembered(("close this window", "done", 'click "Close"; click "Close"', "Done."))
    for kind in (prompt.TALKS, prompt.SCRAP):
        desk = Desk("Mail", "Notes")
        res, _ = command("I did not ask you to close both", list(outs), desk, mem, kind=kind)
        assert desk.done == [] and res.status == "answer" and "Sorry" in res.speech


def test_it_may_act_when_it_is_a_request_or_may_be_one():
    mem = remembered(("close this window", "done", 'click "Close"', "Done."))
    for judged in ({"kind": prompt.ASKS}, {"kind": prompt.TALKS, "sure": 0.35}):
        desk = Desk("Mail", "Notes")
        command("and this one too", list(CLOSE), desk, mem, enough=[1.0], **judged)
        assert desk.windows == ["Notes"], judged


def test_any_scrap_may_answer_a_question_it_asked():
    mem = remembered(("close a window", "ask_user", "", "Which one?"))
    desk = Desk("Mail", "Notes")
    command("uh the front", list(CLOSE), desk, mem, enough=[1.0], kind=prompt.SCRAP)
    assert desk.windows == ["Notes"]


def test_the_same_kind_of_button_is_not_pressed_again_when_it_may_be_done():
    desk = Desk("Calendar", "Photos", "Mail")
    res, _ = command("close this window", CLOSE, desk, enough=[BETWEEN])
    assert desk.windows == ["Photos", "Mail"] and res.status == "done"
    assert [s["status"] for s in res.steps[:2]] == ["ok", "repeat"]
    # Another button is fine, and so is the same one when there is clearly more to do.
    desk = Desk("Calendar", "Photos", "Mail")
    command("close this window and zoom in", [CLOSE[0], "why: x\nclick 2\n", CLOSE[2]], desk, enough=[BETWEEN])
    assert [a["element_id"] for a in desk.done] == [1, 2]
    desk = Desk("Calendar", "Photos", "Mail")
    command("close this window and the next", CLOSE, desk, enough=[NOT_AGAIN / 2])
    assert desk.windows == ["Mail"]


INBOX = screen("Page: Inbox", '[1] link "Compiler notes"', '[2] link "Lunch on Thursday?"',
               els=[el(1, "link", "Compiler notes"), el(2, "link", "Lunch on Thursday?")])
OPENED_WRONG = remembered(("show the newest email", "done", 'click "Compiler notes"', "Done."))


def test_what_the_user_called_wrong_is_not_picked_again():
    outs = ["click 1\n", "why: x\nclick 2\n", "why: x\ndone\n"]
    env = FakeEnv(INBOX)
    res, _ = command("no, the newest one", list(outs), env, OPENED_WRONG, wrong=1.0)
    assert [a["element_id"] for a in env.done] == [2] and res.steps[0]["status"] != "ok"
    env = FakeEnv(INBOX)
    command("now archive it", list(outs), env, OPENED_WRONG, wrong=0.0)
    assert env.done[0]["element_id"] == 1


def test_what_the_user_called_wrong_is_not_picked_by_its_text_either():
    env = FakeEnv(INBOX)
    command("no, the newest one", ['click "Compiler notes"\n', "why: x\nclick 2\n", "why: x\ndone\n"], env, OPENED_WRONG, wrong=1.0)
    assert [a["element_id"] for a in env.done] == [2]


def test_a_longer_name_is_not_the_one_the_user_called_wrong():
    env = FakeEnv(screen("Page: People", '[1] link "Omar Reyes 12"', els=[el(1, "link", "Omar Reyes 12")]))
    mem = remembered(("open the chat", "done", 'click "Omar Reyes 1"', "Done."))
    command("no, the other Omar", ["click 1\n", "why: x\ndone\n"], env, mem, wrong=1.0)
    assert [a["element_id"] for a in env.done] == [1]


def test_a_second_form_can_be_saved_after_typing_in_it():
    def form(n, name=""):
        box = el(1, "textbox", "Name")
        box.value = name
        return screen(f"Page: Form {n}", f"form {n}", f'[1] textbox "Name" value="{name}"', '[2] button "Save"',
                      els=[box, el(2, "button", "Save")])
    env = FakeEnv(form(1), lambda e, a: setattr(e, "tree", form(2, a["text"]) if a["tool"] == "type" else form(1 + len(e.done))))
    command("save this, then put Priya in the next form and save it",
            ["click 2\n", 'why: x\ntype 1 "Priya"\n', "why: x\nclick 2\n", "why: x\ndone\n"], env, enough=[BETWEEN, 0.0])
    assert [a["tool"] for a in env.done] == ["click", "type", "click"]


# --- prompt: one step in words

def step(tool, target=None, role=None, text=None, result="ok"):
    return {"action": {"tool": tool, "element_id": 12, "text": text}, "target": target, "role": role, "result": result}


def test_a_step_says_what_was_used_and_what_changed():
    s = prompt.format_step(step("click", "Close", "button", result='ok; gone: "Calendar window"; new: "Photos window"'))
    assert all(x in s for x in ("click", "button", "Close", "Calendar window"))
    assert "Photos window" not in s and "12" not in s    # what came up behind it, and the number, only confuse
    assert "Lunch menu" in prompt.format_step(step("click", "Lunch", "link", result='ok; new: "Lunch menu"'))
    assert "no visible change" not in prompt.format_step(step("key", text="Enter", result="ok; no visible change on screen"))


def test_a_step_that_sent_a_message_says_so_instead():
    h = step("click", "Send", "button", result='ok; gone: "draft"')
    s = prompt.format_step(h, "see you at 5")
    assert "Send" in s and "see you at 5" in s and "draft" not in s
    assert "see you at 5" not in prompt.format_step(h)


def test_a_button_that_became_its_opposite_is_looked_at_again():
    """The video started muted, so the first click turned the sound on."""
    def player(name):
        b = el(1, "button", name)
        b.bounds = (10, 10, 40, 40)
        return screen("Page: Player", f'[1] button "{name}"', els=[b])
    env = FakeEnv(player("Unmute"), lambda e, a: setattr(e, "tree", player("Mute" if len(e.done) % 2 else "Unmute")))
    command("turn the sound off", ["click 1\n", "why: x\nclick 1\n", "why: x\nclick 1\n", "why: x\ndone\n"], env, enough=[1.0])
    assert len(env.done) == 2


def test_a_button_that_undoes_what_was_asked_means_it_is_done():
    assert _undoes("Unmute (m)", "mute the video") and _undoes("Unfollow", "follow this channel")
    assert not _undoes("Unmute (m)", "unmute the video") and not _undoes("Mute (m)", "mute the video")
    assert not _undoes("Unmute", "it's muted, turn the sound back on") and not _undoes("Under review", "open the first one")


# --- new restraint coverage

@pytest.mark.parametrize("req", [
    "close this window and the next",
    "skip this card and the one after it",
    "close this and the other",
    "archive the rest",
    "turn the volume up three times",
])
def test_many_matches_requests_for_more_than_one(req):
    assert _MANY.search(req)


@pytest.mark.parametrize("req", [
    "play the next song",
    "open the next email",
    "close this window as well",
    "close this window",
])
def test_many_does_not_match_single_next_or_as_well(req):
    assert not _MANY.search(req)


def test_mac_key_repeats_when_enough_is_between_thresholds():
    vol = [0]

    def act(env, a):
        if a["tool"] == "key" and a["text"] == "volume_up":
            vol[0] += 1
            env.tree = screen("App: Music", f"Volume: {vol[0]}")

    env = FakeEnv(screen("App: Music", "Volume: 0"), act)
    outs = ["key volume_up\n", "why: x\nkey volume_up\n", "why: x\nkey volume_up\n", "why: x\ndone\n"]
    res, _ = command("turn the volume up three times", outs, env, enough=[BETWEEN])
    assert res.status == "done" and vol[0] == 3 and [a["text"] for a in env.done] == ["volume_up"] * 3


def test_was_all_clears_stale_enough_after_failure_and_no_change():
    class TextCloseDesk(Desk):
        async def execute(self, a):
            self.done.append(dict(a))
            if len(self.done) in self.fails:
                return NativeResult(False, "something is in front of it")
            if a["element_id"] == 1 or a.get("text") in ("Meta+W", "Close"):
                self.windows.pop(0)
                self.tree = self.front()
            return NativeResult(True, "ok")

    desk = TextCloseDesk("Calendar", "Photos", "Mail", fails=[2])
    outs = [CLOSE[0], "why: x\nkey Meta+W\n", 'why: x\nclick "Close"\n', "why: x\ndone\n"]
    res, _ = command("close this window", outs, desk, enough=[BETWEEN])
    assert [s["enough"] for s in res.steps[:3]] == [0.0, round(BETWEEN, 2), 0.0]
    assert res.steps[1]["status"] == "error" and desk.windows == ["Mail"]

    desk = TextCloseDesk("Calendar", "Photos", "Mail")
    outs = [CLOSE[0], "why: x\nclick 2\n", 'why: x\nclick "Close"\n', "why: x\ndone\n"]
    res, _ = command("close this window", outs, desk, enough=[BETWEEN])
    assert [s["enough"] for s in res.steps[:3]] == [0.0, round(BETWEEN, 2), 0.0]
    assert desk.windows == ["Mail"]


def test_repeat_refusal_keeps_blocking_a_second_close_button():
    desk = Desk("Calendar", "Photos", "Mail")

    async def execute(a):
        desk.done.append(dict(a))
        if a["element_id"] == 1 or a.get("text") == "Close":
            desk.windows.pop(0)
            desk.tree = desk.front()
        return NativeResult(True, "ok")

    desk.execute = execute
    outs = [CLOSE[0], "why: x\nclick 1\n", 'why: x\nclick "Close"\n', "why: x\ndone\n"]
    command("close this window", outs, desk, enough=[BETWEEN])
    assert desk.windows == ["Photos", "Mail"]


class Shop(FakeEnv):
    def __init__(self):
        self.rows = [
            {"text": "Widget A $50"},
            {"text": "Widget B $10"},
            {"text": "Widget C $30"},
        ]
        self.list_tree = screen(
            "Page: Widgets",
            '[1] link "Widget A $50"',
            '[2] link "Widget B $10"',
            '[3] link "Widget C $30"',
            els=[el(1, "link", "Widget A $50"), el(2, "link", "Widget B $10"), el(3, "link", "Widget C $30")],
        )
        self.list_tree.url = "http://shop.test/list"
        super().__init__(self.list_tree)

    async def items(self, whole=False):
        return self.rows

    async def execute(self, a):
        self.done.append(dict(a))
        if a["tool"] == "click" and a["element_id"] == 1:
            t = screen("Page: Widget A", '[9] button "Add to cart"', els=[el(9, "button", "Add to cart")])
            t.url = "http://shop.test/widget-a"
            self.tree = t
        elif a["tool"] == "click" and a["element_id"] == 2:
            t = screen("Page: Widget B", '[9] button "Add to cart"', els=[el(9, "button", "Add to cart")])
            t.url = "http://shop.test/widget-b"
            self.tree = t
        return NativeResult(True, "ok")


def test_not_compared_refusal_does_not_poison_no_effect():
    env = Shop()
    outs = ["click 2\n", "why: x\nclick 2\n", "why: x\ndone\n"]
    res, _ = command("open the cheapest widget", outs, env, enough=[0.0])
    assert res.steps[0]["status"] == "repeat" and "not clicked yet," in res.steps[0]["detail"]
    assert res.steps[1]["status"] == "ok" and [a["element_id"] for a in env.done] == [2]


def test_cheapest_wrong_page_and_gone_list_id_hint_use_back():
    class NotArrived(Careful):
        def yes(self, messages, checkpoint_before=None):
            return 0.0 if checkpoint_before else super().yes(messages, checkpoint_before)

    env = Shop()
    llm = NotArrived(["click 1\n", "why: x\nclick 1\n", "why: x\nclick 2\n", "why: x\ndone\n", "why: x\ndone\n"], enough=[0.0])
    res = asyncio.run(Agent(llm, worker=Worker()).run("open the cheapest widget", env, confirm=yes))
    assert "use back to return to the list and pick again" in llm.prompts[2]
    assert res.steps[2]["status"] == "error" and "Use back to return to the list" in res.steps[2]["detail"]


def test_already_muted_single_action_finishes_done_but_multipart_and_question_do_not():
    class FinishedScore(Careful):
        def __init__(self, outputs, finished):
            super().__init__(outputs, enough=[0.0])
            self.finished = finished

        def yes(self, messages, checkpoint_before=None):
            return self.finished if checkpoint_before else 0.0

    def muted_env():
        b = el(1, "button", "Unmute (m)")
        return FakeEnv(screen("Page: Player", '[1] button "Unmute (m)"', els=[b]))

    env = muted_env()
    res = asyncio.run(Agent(FinishedScore(["click 1\n", "why: x\nclick 1\n"], 1.0), worker=Worker()).run("mute the video", env, confirm=yes))
    assert res.status == "done" and res.speech == "Done." and env.done == []

    env = muted_env()
    res = asyncio.run(Agent(FinishedScore(["click 1\n", "why: x\nclick 1\n"], 0.0), worker=Worker()).run("mute the video and like it", env, confirm=yes))
    assert res.status == "stuck" and env.done == []

    env = muted_env()
    res = asyncio.run(Agent(FinishedScore(["click 1\n", "why: x\nclick 1\n"], 1.0), worker=Worker()).run("what is this video and mute it", env, confirm=yes))
    assert res.status == "stuck" and env.done == []


# --- prompt helpers

def test_format_step_keeps_do_and_button_for_each():
    s = prompt.format_step({"action": {"tool": "each", "text": "newsletters", "do": "click", "button": "Archive"}, "result": "ok"})
    assert 'each "newsletters" click "Archive"' == s
    assert 'each "newsletters" open' == prompt.format_step({"action": {"tool": "each", "text": "newsletters", "do": "open"}, "result": "ok"})


def test_which_items_is_strict_and_keeps_item_slot():
    text = prompt.which_items("archive newsletters", "is it a newsletter?")[-1]["content"]
    assert 'Item: "{item}"' in text and "strictly" in text.lower() and "only if it clearly matches" in text.lower()


def test_user_message_places_today_after_steps_and_before_notes_memory_and_request():
    msg = prompt.user_message("do it", "Page: Inbox", [], memory='- "hi" -> did: none', notes="prefer email")
    idx = {k: msg.index(k) for k in ("Steps so far", "Today: ", "What the user told you before:", "Earlier in this conversation", "Request: do it")}
    assert idx["Steps so far"] < idx["Today: "] < idx["What the user told you before:"] < idx["Earlier in this conversation"] < idx["Request: do it"]
    hist = [step("click", "Close", "button")]
    msg2 = prompt.user_message("do it", "Page: Inbox", hist, memory='- "hi" -> did: none', changes="gone: x", notes="prefer email")
    idx2 = {k: msg2.index(k) for k in ("Steps so far", "Screen now:", "Today: ", "What the user told you before:", "Request: do it")}
    assert idx2["Steps so far"] < idx2["Screen now:"] < idx2["Today: "] < idx2["What the user told you before:"] < idx2["Request: do it"]
    assert max(prompt.checkpoints(msg2)) < msg2.index("Today: ")


def test_kind_question_has_bare_complaint_and_directive_examples():
    text = prompt.kind_question("that was wrong", 'click "A"')[-1]["content"]
    assert '"you opened the wrong one" 2.' in text
    assert '"that was not the newest one" 2.' in text
    assert '"that\'s the wrong email" 2.' in text
    assert '"no, open the newest one" 1.' in text


# --- evals: blocked Mac keys

@pytest.mark.parametrize("combo", [
    "Meta+P", "Meta+Q", "Meta+H", "Meta+M", "Meta+C", "Meta+X", "Meta+V",
    "Cmd+Q", "Command+V", "Meta+Shift+V", "PrintScreen", "SystemPrint", "LockScreen", "SysRq",
])
def test_evals_mac_keys_blocks_dangerous_combos(combo):
    assert _MAC_KEYS.search(combo)


@pytest.mark.parametrize("combo", ["Enter", "Meta+W", "Meta+T", "Ctrl+C", "Meta+ArrowUp", "Meta+Home"])
def test_evals_mac_keys_allows_safe_combos(combo):
    assert not _MAC_KEYS.search(combo)
