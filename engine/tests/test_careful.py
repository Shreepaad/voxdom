"""Not losing the user's things (a question that turns up midway), not doing something twice when nothing shows
that it worked, and not pressing anything for what is so already."""
import asyncio

import pytest

from test_agent_loop import FakeEnv, FakeLLM, Worker, el, screen
from voxdom.brain import agent as agent_module
from voxdom.brain import careful, prompt
from voxdom.brain.agent import Agent


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(agent_module, "SLOW_S", 0.3)


class Knows(FakeLLM):
    """Answers each kind of question on its own: does it lose something, did they allow that, is it done twice, is it
    the same again."""
    def __init__(self, outputs, loses=0.0, allowed=0.0, twice=0.0, same=0.0, finished=0.3, waits=0.0):
        super().__init__(outputs)
        self.says = {"overwrite or lose anything": loses, "may be deleted": allowed, "presses the button once more": twice, "both do that": same,
                     "waiting for an answer": waits}
        self.finished, self.asked = finished, []

    def yes(self, messages, checkpoint_before=None):
        if checkpoint_before:
            return self.finished
        text = messages[-1]["content"]
        self.asked.append(next(k for k in self.says if k in text.replace("\n", " ")))
        self.last = text
        return self.says[self.asked[-1]]


def go(request, outputs, env, ok=True, **judged):
    llm, reasons = Knows(outputs + ["why: x\ndone\nsay: Done.\n"] * 3, **judged), []

    async def confirm(reason):
        reasons.append(reason)
        return ok
    res = asyncio.run(Agent(llm, worker=Worker()).run(request, env, confirm=confirm))
    return res, llm, reasons


# --- a question that turns up midway

PAGE = screen('Page: "Doc"', "# Doc", '[1] button "Save"', '[2] link "Next note"', els=[el(1, "button", "Save"), el(2, "link", "Next note")])
DIALOG = screen('Page: "Doc"', 'dialog "Name taken":', '  "Report" is already there. Going on erases what is in it.',
                '  [5] button "Go on"', '  [6] button "Cancel"', els=[el(5, "button", "Go on"), el(6, "button", "Cancel")])
INLINE = screen('Page: "Doc"', "# Doc", "Doc has edits that aren't saved.", '[3] button "Go on"', '[4] button "Stay"', '[1] button "Save"',
                '[2] link "Next note"', els=[el(3, "button", "Go on"), el(4, "button", "Stay"), el(1, "button", "Save"), el(2, "link", "Next note")])


def to(tree):
    return lambda env, a: setattr(env, "tree", tree if env.tree is PAGE else PAGE)


@pytest.mark.parametrize("tree, first, press", [
    (DIALOG, "click 1\n", "click 5"), (DIALOG, "click 1\n", 'click "Go on"'), (DIALOG, "click 1\n", "key Enter"),
    (INLINE, "click 2\n", "click 3"),
])
def test_what_would_be_lost_is_for_the_user_to_say(tree, first, press):
    says = "is already there" if tree is DIALOG else "aren't saved"
    for ok in (True, False):
        env = FakeEnv(PAGE, to(tree))
        res, llm, asked = go("save this as Report", [first, f"why: x\n{press}\n"], env, ok, loses=0.9)
        assert len(asked) == 1 and says in asked[0] and len(env.done) == 1 + ok
        assert res.status == ("done" if ok else "cancelled")


@pytest.mark.parametrize("judged", [{"loses": 0.1}, {"loses": 0.9, "allowed": 0.9}])
def test_no_question_when_nothing_is_lost_or_they_said_it(judged):
    env = FakeEnv(PAGE, to(DIALOG))
    res, llm, asked = go("save this as Report and replace the old one", ["click 1\n", "why: x\nclick 5\n"], env, **judged)
    assert asked == [] and len(env.done) == 2 and res.status == "done"


def test_a_question_that_was_there_before_is_what_they_answer():
    env = FakeEnv(DIALOG, to(DIALOG))
    _, llm, asked = go("go on", ["click 5\n"], env, loses=0.9)
    assert asked == [] and llm.asked == [] and len(env.done) == 1


def test_buttons_that_ask_nothing_are_not_looked_at():
    form = screen('Page: "Doc"', 'dialog "New event":', '  [1] textbox "Title"', '  [2] button "Create"', els=[el(1, "textbox", "Title"), el(2, "button", "Create")])
    other = screen('Page: "Next"', *(f"Line {i}" for i in range(30)), '[5] button "Go"', els=[el(5, "button", "Go")])
    assert careful.question(form, form.elements[2], PAGE.text()) == []
    assert careful.question(other, other.elements[5], PAGE.text()) == []          # a new page isn't a question
    listed = screen('Page: "Doc"', *(f'[{i}] button "B{i}"' for i in range(1, 7)), "Some new text here", els=[el(i, "button", f"B{i}") for i in range(1, 7)])
    assert careful.question(listed, listed.elements[6], PAGE.text()) == []        # too many answers
    assert careful.question(PAGE, PAGE.elements[1], PAGE.text()) == []
    assert careful.question(PAGE, None, PAGE.text()) == []                        # Enter, and no dialog


def test_a_form_that_warns_is_a_question():
    form = screen("App: Notes", "sheet:", '  [1] textfield "Save As" value="Report"', "  A file with this name is there and will be replaced.",
                  '  [2] button "Save"', els=[el(1, "textfield", "Save As"), el(2, "button", "Save")])
    assert "A file with this name is there and will be replaced." in careful.question(form, form.elements[2], PAGE.text())


@pytest.mark.parametrize("tree, first", [(DIALOG, "click 1\n"), (INLINE, "click 2\n")])
def test_done_is_not_said_while_a_question_is_open(tree, first):
    res, llm, _ = go("open the next note", [first], FakeEnv(PAGE, to(tree)), waits=0.9)
    assert "waits for the answer" in llm.prompts[2] and res.status == "stuck" and "It asks" in res.speech
    res, llm, _ = go("open the next note", [first], FakeEnv(PAGE, to(tree)), waits=0.4)   # only a notice
    assert res.status == "done" and len(llm.prompts) == 2


def test_a_notice_with_one_button_is_no_open_question():
    toast = screen('Page: "Doc"', "# Doc", "Note deleted.", '[3] button "Undo"', els=[el(3, "button", "Undo")])
    assert careful.pending(toast, PAGE.text()) == [] != careful.pending(INLINE, PAGE.text())


SURE = screen('Page: "Doc"', 'dialog "Delete it?":', "  This can't be undone.", '  [5] button "Delete"', '  [6] button "Keep"',
              els=[el(5, "button", "Delete"), el(6, "button", "Keep")])
NOTE = screen('Page: "Doc"', "# Doc", '[1] button "Delete"', els=[el(1, "button", "Delete")])


def test_the_same_question_is_not_asked_twice():
    env = FakeEnv(NOTE, lambda e, a: setattr(e, "tree", SURE if e.tree is NOTE else PAGE))
    _, _, asked = go("delete this", ["click 1\n", "why: x\nclick 5\n"], env, loses=0.1)
    assert asked == ['click "Delete"'] and len(env.done) == 2
    # The app's question says that more goes than they asked for.
    env = FakeEnv(NOTE, lambda e, a: setattr(e, "tree", SURE if e.tree is NOTE else PAGE))
    _, _, asked = go("delete this", ["click 1\n", "why: x\nclick 5\n"], env, loses=0.9)
    assert len(asked) == 2 and "can't be undone" in asked[1]
    # A risky button that nobody was asked about yet still needs a yes.
    env = FakeEnv(PAGE, lambda e, a: setattr(e, "tree", SURE if e.tree is PAGE else PAGE))
    _, _, asked = go("tidy up", ["click 2\n", "why: x\nclick 5\n"], env, loses=0.1)
    assert asked == ['click "Delete"']


# --- pressed, and nothing shows it

def shop(*more, clock="9:41"):
    return screen('Page: "Shop"', clock, *more, '[1] button "Place order"', '[2] button "Buy it now"', '[3] link "Orders"',
                  els=[el(1, "button", "Place order"), el(2, "button", "Buy it now"), el(3, "link", "Orders")])


@pytest.mark.parametrize("again", ["click 1", 'click "Place order"', "double_click 1", "click 2", "key Enter"])
def test_it_does_not_order_twice(again):
    env = FakeEnv(shop())
    res, llm, _ = go("buy the lamp", ["click 1\n", f"why: x\n{again}\n"], env, twice=0.9, same=0.9)
    assert len(env.done) == 1
    assert res.status == "stuck" and "nothing on the screen shows" in res.speech and "Place order" in res.speech
    assert "It may have" in llm.prompts[1]


def test_an_answer_does_not_claim_what_nothing_shows():
    claim = "why: x\nanswer: The order has been placed.\nsay: Done.\n"
    res, _, _ = go("buy the lamp", ["click 1\n", claim], FakeEnv(shop()), twice=0.9)
    assert "nothing on the screen shows" in res.speech and "has been placed" not in res.speech
    res, _, _ = go("what does the lamp cost", ["click 1\n", "why: x\nanswer: It costs 24.\n"], FakeEnv(shop()), twice=0.9)
    assert res.speech == "It costs 24."   # a question still gets its answer


def test_it_may_still_look_for_a_sign():
    env = FakeEnv(shop(), lambda e, a: setattr(e, "tree", PAGE) if a["element_id"] == 3 else None)
    res, _, _ = go("buy the lamp", ["click 1\n", "why: x\nclick 3\n"], env, twice=0.9, same=0.1, finished=0.9)
    assert [a["element_id"] for a in env.done] == [1, 3] and res.status == "done"


def test_a_slow_page_gets_time_to_answer():
    class Slow(FakeEnv):
        seen = 0

        async def snapshot(self):
            self.seen += bool(self.done)
            return shop("Thank you for your order.") if self.seen > 1 else self.tree
    res, llm, _ = go("buy the lamp", ["click 1\n"], Slow(shop()), twice=0.9)
    assert res.status == "done" and "Thank you" in llm.prompts[1] and "It may have" not in llm.prompts[1]


def test_a_clock_is_not_a_sign_but_a_count_is():
    for after, sure in ((shop(clock="9:42"), False), (shop("Orders: 1"), True)):
        env = FakeEnv(shop(), lambda e, a, after=after: setattr(e, "tree", after))
        _, llm, _ = go("buy the lamp", ["click 1\n"], env, twice=0.9)
        assert ("It may have" in llm.prompts[1]) != sure


def test_enter_on_the_button_just_clicked_is_the_same_click_again():
    def focused(name):
        b = el(1, "button", name)
        b.states = ["focused"]
        return screen("Page: x", f'[1] button "{name}" (focused)', els=[b])
    plain = screen("Page: x", '[1] button "Message"', els=[el(1, "button", "Message")])
    env = FakeEnv(plain, lambda e, a: setattr(e, "tree", focused("Message")))
    res, _, _ = go("message Omar", ["click 1\n", "why: x\nkey Enter\n"], env)
    assert len(env.done) == 1 and "press \"Message\" again" in res.steps[1]["detail"]
    env = FakeEnv(plain, lambda e, a: setattr(e, "tree", focused("OK")))   # another button has the focus now
    go("message Omar", ["click 1\n", "why: x\nkey Enter\n"], env)
    assert len(env.done) == 2


def test_what_does_no_harm_twice_is_not_waited_for():
    env = FakeEnv(screen("Page: x", '[1] button "Refresh"', els=[el(1, "button", "Refresh")]))
    res, llm, _ = go("refresh", ["click 1\n"], env, twice=0.1)
    assert "It may have" not in llm.prompts[1] and res.speech != "" and "shows whether" not in res.speech


def test_an_app_that_answers_too_late_may_have_done_it():
    class Late(FakeEnv):
        async def execute(self, a):
            self.done.append(dict(a))
            raise asyncio.TimeoutError
    send = screen("App: Mail", '[1] button "Send"', els=[el(1, "button", "Send")])
    env = Late(send)
    res, _, _ = go("send it", ["click 1\n", "why: x\nclick 1\n", 'why: x\nclick "Send"\n'], env)
    assert len(env.done) == 1 and "nothing on the screen shows" in res.speech


# --- it is so already

def row(name, *buttons, pressed=False, first=1):
    els = [el(first + i, "button", b) for i, b in enumerate(buttons)]
    for e in els:
        e.context = name
    if pressed:
        els[0].states = ["pressed"]
    return f"{name}: " + " · ".join(f'[{e.id}] button "{e.name}"' for e in els), els


OMAR, PRIYA = row("Omar Reyes", "Following", "Message", pressed=True), row("Priya Shah", "Follow", "Message", first=3)
PEOPLE = screen('Page: "People"', OMAR[0], PRIYA[0], els=OMAR[1] + PRIYA[1])


@pytest.mark.parametrize("request_, press, done", [
    ("follow Omar", 1, False), ("follow Omar", 2, False), ("follow Omer Reyes", 2, False),
    ("follow Omar and message him", 2, True), ("message Omar", 2, True), ("unfollow Omar", 1, True), ("stop following Omar", 1, True),
    ("follow Priya", 3, True), ("follow Priya", 1, False),   # that would unfollow Omar
])
def test_what_is_so_already_presses_nothing(request_, press, done):
    env = FakeEnv(PEOPLE)
    res, _, _ = go(request_, [f"click {press}\n"], env)
    assert bool(env.done) == done, res.steps[0]["detail"]


def test_someone_else_being_followed_says_nothing_about_them():
    alan = row("Alan Turing", "Following", "Message", pressed=True, first=3)
    t = screen('Page: "People"', OMAR[0], alan[0], els=OMAR[1] + alan[1])
    assert careful.says_so(t.elements[3], "follow Priya", t) == "other"
    assert careful.says_so(t.elements[3], "follow Alan", t) == "so"


def test_a_place_with_such_a_name_is_not_a_state():
    names = ["Messaging", "Saved", "Drawing", "Settings"]
    t = screen('Page: "Home"', *(f'[{i}] button "{n}"' for i, n in enumerate(names, 1)), els=[el(i, "button", n) for i, n in enumerate(names, 1)])
    for i, request in enumerate(("message Omar", "save this", "draw a circle", "set a timer"), 1):
        assert careful.says_so(t.elements[i], request, t) == ""


@pytest.mark.parametrize("label, request_", [("Saved", "save this post"), ("Subscribed", "subscribe to them"), ("Joined", "join the group"),
                                             ("✓ Added to list", "add this to my list"), ("Pinned", "pin this"), ("Applied", "apply the coupon")])
def test_labels_that_say_it_is_so(label, request_):
    b = el(1, "button", label)
    b.states = ["pressed"]
    t = screen("Page: x", els=[b])
    assert careful.says_so(b, request_, t) == "so"
    assert careful.says_so(b, "do something else", t) == "" and careful.says_so(b, "don't " + request_, t) == ""


def test_the_questions_name_what_they_are_about():
    q = lambda m: m[0]["content"]
    assert all(x in q(prompt.loses_question("Replace it?", "Go on")) for x in ("Replace it?", '"Go on"'))
    assert '"save it"' in q(prompt.may_go_question("save it"))
