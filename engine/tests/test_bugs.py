"""Replays of bugs: text that never went out, success claimed too early, the wrong item, right actions refused."""
import asyncio
import json
import subprocess

import pytest

from test_agent_loop import FakeEnv, Worker, el, screen, yes
from test_restraint import BETWEEN, Careful, FakePage, chat, command
from voxdom.brain import prompt
from voxdom.brain.agent import Agent, _place, _undoes, _went_out, screen_change
from voxdom.brain.recipient import asked
from voxdom.browser import actions
from voxdom.browser.cdp import CDPError
from voxdom.native.session import NativeResult


# --- typing into something that takes no text

class Focused(FakePage):
    """A page that says `why` when asked if what has focus takes text."""
    def __init__(self, why="", value="", focusable=True):
        super().__init__()
        self.why, self.value, self.focusable = why, value, focusable

    async def send(self, method, params=None, timeout=None):
        await super().send(method, params)
        if method == "DOM.focus" and not self.focusable:
            raise CDPError("Element is not focusable")
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "o"}}
        if method == "Runtime.callFunctionOn":
            js = params["functionDeclaration"]
            return {"result": {"value": self.why if js == getattr(actions, "NO_TEXT_JS", None) else
                               {"value": self.value, "multi": False, "focused": False} if js == actions.FIELD_JS else self.value}}
        return {}

    def sent(self, method):
        return [p for kind, m, *p in self.calls if kind == "send" and m == method]


@pytest.mark.parametrize("submit", [False, True])
def test_typing_into_a_button_fails_and_presses_nothing(submit):
    page = Focused("doesn't take text", value="Send message")
    r = asyncio.run(actions.type_text(page, el(4, "button", "Send"), "Send message", submit=submit))
    assert not r.ok and r.detail.startswith("nothing typed: [4] button")
    assert not page.sent("Input.insertText") and not page.sent("Input.dispatchKeyEvent")


def test_typing_into_a_button_that_cannot_get_focus_does_not_click_it():
    page = Focused(focusable=False)
    assert not asyncio.run(actions.type_text(page, el(4, "button", "Send"), "hello")).ok
    assert not page.sent("Input.dispatchMouseEvent") and not page.sent("Input.insertText")


@pytest.mark.parametrize("role", ["textbox", "combobox", "button"])
def test_typing_goes_on_where_the_focus_is_in_a_field(role):
    page = Focused()
    assert asyncio.run(actions.type_text(page, el(4, role, "Search"), "hello")).ok
    keys = "".join(p.get("text", "") for (p,) in page.sent("Input.dispatchKeyEvent"))   # letter by letter where it suggests
    assert page.sent("Input.insertText") == ([] if role == "combobox" else [[{"text": "hello"}]])
    assert keys == ("hello" if role == "combobox" else "")


@pytest.mark.parametrize("text", ["hello\n", "hello\r\n"])
def test_typing_a_line_break_never_signals_enter(text):
    page = FakePage()
    assert asyncio.run(actions.type_text(page, None, text)).ok
    keyups = [c[1] for c in page.calls if c[0] == "eval"]
    assert keyups and "keyup" in keyups[0] and "Enter" not in keyups[0]


@pytest.mark.parametrize("want, options, got", [
    ("8 GB", [{"text": "128 GB"}, {"text": "8 GB (+$20)"}], "ok:8 GB (+$20)"),
    ("male", [{"text": "Female"}, {"text": "Other"}], "no-match"),
    ("Large", [{"text": "Large", "disabled": True}], "no-match"),     # sold out
    ("large", [{"text": "Small"}, {"text": "X-Large"}, {"text": "Large"}], "ok:Large"),
])
def test_an_option_is_not_picked_by_letters_inside_it_or_when_it_is_disabled(want, options, got):
    js = {}

    class Page(FakePage):
        async def send(self, method, params=None):
            js["fn"] = params.get("functionDeclaration")
            return {"object": {"objectId": "o"}, "result": {"value": "no-match"}}
    asyncio.run(actions.select_option(Page(), el(1, "combobox", "Size"), want))
    out = subprocess.run(["node", "-e", f"console.log(({js['fn']}).call({{tagName: 'SELECT', options: {json.dumps(options)}, dispatchEvent() {{}}}}, {json.dumps(want)}))"],
                         check=True, capture_output=True, text=True).stdout
    assert out.strip() == got


# --- text that never went out

class Chat(FakeEnv):
    """[3] is the message box, [4] Send. Typing into Send fails, or (`says_ok`) is only said to have worked."""
    def __init__(self, draft="", says_ok=False):
        self.draft, self.said, self.says_ok = draft, [], says_ok
        super().__init__(self.page())

    def page(self):
        box = el(3, "textbox", "Message")
        box.value = self.draft
        return screen("Page: Chat", *(f"You: {s}" for s in self.said), f'[3] textbox "Message" value="{self.draft}"',
                      '[4] button "Send"', els=[box, el(4, "button", "Send")])

    async def execute(self, a):
        self.done.append(dict(a))
        if a["tool"] in ("type", "type_submit") and a["element_id"] == 4:
            return NativeResult(True, "typed 16 chars into [4]") if self.says_ok else \
                NativeResult(False, "nothing typed: [4] button doesn't take text")
        if a["tool"] in ("type", "type_submit"):
            self.draft = a["text"]
        if (a["tool"] == "click" and a["element_id"] == 4 or a["tool"] in ("key", "type_submit")) and self.draft:
            self.said.append(self.draft)
            self.draft = ""
        self.tree = self.page()
        return NativeResult(True, "ok")


ASK = "clear the message box, then ask the assistant what time it is"
WRONG = 'type 3 ""\ntype 4 "What time is it?"\nclick 4\nsay: Asking the time.\n'
SEND, DONE = "why: x\nclick 4\n", "why: x\ndone\nsay: Asked it.\n"


@pytest.mark.parametrize("says_ok", [False, True])
def test_an_empty_box_that_was_sent_is_not_success(says_ok):
    env = Chat("Can you explain", says_ok)
    res, llm = command(ASK, [WRONG, SEND, DONE, DONE, DONE], env, enough=[1.0])
    assert env.said == [] and res.status != "done" and "sent" not in res.speech.lower()


def test_the_same_words_already_on_screen_do_not_mean_it_was_sent():
    env = Chat()
    env.said = ["What time is it?"]
    env.tree = env.page()
    res, _ = command("ask what time it is", ['type 4 "What time is it?"\n', SEND, DONE, DONE, "answer: I couldn't type it.\n"], env, enough=[1.0])
    assert len(env.said) == 1 and res.status != "done"


def test_a_choice_picked_from_a_list_after_typing_failed_is_done():
    menu = lambda name, *more: screen("Page: Form", f'[1] button "{name}"', *more, els=[el(1, "button", name)] +
                                      ([el(2, "option", "India")] if more else []))

    class Form(FakeEnv):
        async def execute(self, a):
            if a["tool"] == "type":
                return NativeResult(False, "nothing typed: [1] button doesn't take text")
            self.tree = menu("Country", '[2] option "India"') if a["element_id"] == 1 else menu("Country: India")
            return NativeResult(True, "ok")
    res, _ = command("set the country to India", ['type 1 "India"\n', "why: x\nclick 1\n", "why: x\nclick 2\n", DONE], Form(menu("Country")))
    assert res.status == "done"


@pytest.mark.parametrize("says_ok", [False, True])
def test_it_can_still_type_it_into_the_right_field(says_ok):
    env = Chat("Can you explain", says_ok)
    right = 'why: x\ntype 3 "What time is it?"\nclick 4\n'
    res, _ = command(ASK, [WRONG, DONE, right, DONE], env, enough=[1.0])
    assert env.said == ["What time is it?"] and res.status == "done"


def test_text_the_screen_does_not_show_can_be_checked_by_looking():
    async def look(q, env):
        return "Hello stands in the document, in bold."
    doc = screen("Page: Doc", '[1] textbox "Document"', '[2] button "Bold"', els=[el(1, "textbox", "Document"), el(2, "button", "Bold")])
    llm = Careful(['type 1 "Hello"\nclick 2\n', DONE, 'why: x\nlook "is Hello there?"\n', DONE])
    res = asyncio.run(Agent(llm, worker=Worker()).run("write hello in bold", FakeEnv(doc), look=look, confirm=yes))
    assert res.status == "done"


def test_a_field_that_rewrites_what_was_typed_took_it():
    phone = el(1, "textbox", "Phone")
    form = lambda: screen("Page: Form", '[1] textbox "Phone"', '[2] button "Save"', els=[phone, el(2, "button", "Save")])

    def act(env, a):
        if a["tool"] == "type":
            phone.value = "(555) 010-0199"
        env.tree = form() if a["tool"] == "type" else screen("Page: Saved", "Thank you")
    res, _ = command("set my phone to 5550100199 and save", ['type 1 "5550100199"\nclick 2\n', DONE], FakeEnv(form(), act), enough=[0.0])
    assert res.status == "done"


class Shopping(Chat):
    """The same with the list below its field, so nothing next to the button changes."""
    def page(self):
        t = super().page()
        t.lines = [ln for ln in t.lines if not ln.startswith("You:")] + [f"- {s}" for s in self.said]
        return t


@pytest.mark.parametrize("enough", [0.0, BETWEEN])
def test_add_may_be_pressed_again_for_another_text(enough):
    env = Shopping()
    command("add milk and eggs", ['type 3 "milk"\nclick 4\n', 'why: x\ntype 3 "eggs"\nclick 4\n', DONE, DONE], env, enough=[enough])
    assert env.said == ["milk", "eggs"]
    env = Shopping()   # typed in one step, pressed in the next
    command("add milk and eggs", ['type 3 "milk"\n', SEND, 'why: x\ntype 3 "eggs"\n', SEND, DONE, DONE], env, enough=[enough])
    assert env.said == ["milk", "eggs"]


def test_add_is_not_pressed_twice_for_the_same_text():
    env = Shopping()
    command("add milk", ['type 3 "milk"\nclick 4\n', SEND, DONE, DONE], env, enough=[0.0])
    assert sum(a["tool"] == "click" for a in env.done) == 1


# --- short messages

@pytest.mark.parametrize("text", ["ok", "hi"])
def test_a_short_message_went_out(text):
    assert _went_out(chat(draft=text), chat(f"You: {text}")) == text
    assert _went_out(chat(draft=text), chat("Read this book")) == ""


def test_a_short_message_is_not_taken_for_unsent_because_another_field_has_its_letters():
    search = el(1, "searchbox", "Search")
    search.value = "book flights"

    def page(draft, *said):
        box = el(3, "textbox", "Message")
        box.value = draft
        return screen("Page: Chat", '[1] searchbox "Search" value="book flights"', *said, '[3] textbox "Message"', els=[search, box])

    def act(env, a):
        env.tree = page("ok") if a["tool"] == "type" else page("", "You: ok")
    env = FakeEnv(page(""), act)
    res, llm = command('say "ok"', ['type 3 "ok"\nkey Enter\n', DONE], env, enough=[0.0])
    assert res.status == "done" and "still in" not in llm.prompts[-1]


# --- a button that undoes what was asked for, or doesn't

@pytest.mark.parametrize("request_", ["turn off mute", "take it off mute", "remove the mute", "disable mute", "undo the mute", "toggle mute", "turn mute off"])
def test_unmute_is_what_was_asked_for(request_):
    assert not _undoes("Unmute", request_)
    env = FakeEnv(screen("Page: Video", '[1] button "Unmute"', els=[el(1, "button", "Unmute")]),
                  lambda env, a: setattr(env, "tree", screen("Page: Video", '[1] button "Mute"', els=[el(1, "button", "Mute")])))
    command(request_, ["click 1\n"] + [DONE] * 3, env)
    assert len(env.done) == 1


def test_turning_something_else_off_does_not_allow_undoing_it():
    assert _undoes("Unmute", "mute the video and turn off the captions")


# --- lists

def test_the_next_one_of_a_compared_list_can_be_opened():
    rows = [{"text": t} for t in ("Alpha $50", "Beta $10", "Gamma $30")]
    els = [el(i, "link", r["text"]) for i, r in enumerate(rows, 1)]
    shop = screen("Page: Shop", *(f'[{e.id}] link "{e.name}"' for e in els), els=els)
    shop.url = "http://shop.test/all"

    class Shop(FakeEnv):
        async def items(self, whole=False):
            return rows
    after = screen("Page: Beta", "Beta $10")
    after.url = "http://shop.test/beta"
    env = Shop(shop, lambda env, a: setattr(env, "tree", after))
    res, _ = command("open the next smallest one", ["click 2\n", "why: x\nclick 2\n", DONE, DONE], env)
    assert res.status == "done"


def test_a_number_from_an_earlier_list_never_means_an_item_of_a_later_one():
    def page(name):
        els = [el(i, "link", f"{name} {i}") for i in (1, 2, 3)]
        t = screen(f"Page: {name}", *(f'[{e.id}] link "{e.name}"' for e in els), els=els)
        t.url = f"http://shop.test/{name}"
        return t

    class Shop(FakeEnv):
        async def items(self, whole=False):
            name = self.tree.url.rsplit("/", 1)[-1]
            return [{"text": f"{name} {i}"} for i in (1, 2, 3)] + [{"text": f"{name} last", "href": f"http://shop.test/{name}/last"}]
    env = Shop(page("lamps"), lambda env, a: setattr(env, "tree", page("chairs")))
    outs = ['each "is the cheapest"\n', "why: x\nnavigate http://shop.test/chairs\n", 'why: x\neach "is the cheapest"\n', "why: x\nclick 1001\n"]
    command("find the cheapest lamp and the cheapest chair", outs + [DONE] * 3, env)
    assert not any(a.get("text") == "http://shop.test/chairs/last" for a in env.done)


# --- keys whose effect never shows

def test_volume_can_be_turned_up_more_than_three_times():
    env = FakeEnv(screen("App: Music", "Song"))
    res, _ = command("turn the volume up five times", ["key volume_up\n"] + ["why: x\nkey volume_up\n"] * 4 + [DONE], env)
    assert len(env.done) == 5 and res.status == "done"


# --- "no, the other one"

def test_a_step_that_failed_is_not_the_one_the_user_calls_wrong():
    mails = screen("Page: Mail", '[1] link "Compiler notes"', '[2] link "Lunch Thursday"',
                   els=[el(1, "link", "Compiler notes"), el(2, "link", "Lunch Thursday")])
    memory = '- "open the newest email" -> did: click "Compiler notes"; click "Lunch Thursday" (failed); said: "Opened."'
    env = FakeEnv(mails)
    command("no, open the newest one", ["click 2\n", DONE, DONE], env, memory=memory, wrong=1.0)
    assert [a["element_id"] for a in env.done] == [2]


# --- the right person

class People(FakeEnv):
    """People to pick from, the conversation with `who` open, a message box and Send (like eval/sites/messages.html)."""
    def __init__(self, *people, who=None, heading=True, items="button"):
        self.people, self.who, self.heading, self.items = people, who or people[0], heading, items
        self.log, self.draft, self.sent = [], "", []
        super().__init__(self.page())

    def page(self):
        self.box, self.button = len(self.people) + 1, len(self.people) + 2
        els = [el(i, self.items, p) for i, p in enumerate(self.people, 1)]
        box = el(self.box, "textbox", "Message")
        box.value = self.draft
        els += [box, el(self.button, "button", "Send")]
        els[-1].bounds = els[-2].bounds = [300, 900, 10, 10]
        return screen("Page: \"Messages\" | chat.test/", *(f'  [{e.id}] {e.role} "{e.name}"' for e in els[:-2]),
                      *([f"# {self.who}"] if self.heading else []), *(f"You: {m}" for m in self.log),
                      f'[{self.box}] textbox "Message" value="{self.draft}"', f'[{self.button}] button "Send"', els=els)

    async def execute(self, a):
        self.done.append(dict(a))
        n = a["element_id"]
        if a["tool"] == "click" and n and n <= len(self.people):
            self.who, self.log = self.people[n - 1], []
        if a["tool"] in ("type", "type_submit"):
            self.draft = a["text"]
        if (a["tool"] in ("type_submit", "key") or a["tool"] == "click" and (n == self.button or a["text"] == "Send")) and self.draft:
            self.sent.append((self.who, self.draft))
            self.log, self.draft = self.log + [self.draft], ""
        self.tree = self.page()
        return NativeResult(True, "ok")


FIVE = ("Omar Reyes", "Priya Shah", "Grace Hopper", "Alan Turing", "Ada Lovelace")   # 6: message, 7: Send
BOTH = "text Priya hello and then text Katherine hello too"
TO_PRIYA = ["click 2\n", 'why: x\ntype 6 "hello"\nclick 7\nclick 5\n']   # and then Ada is opened
END = [DONE] * 6 + ["answer: x\n"]


class Same(Careful):
    """`same`: whether an open conversation may be the one meant under another name."""
    def __init__(self, outputs, same=0.0, **kw):
        super().__init__(outputs, **kw)
        self.same = same

    def yes(self, messages, checkpoint_before=None):
        return self.same if "The open conversation is called" in messages[-1]["content"] else super().yes(messages, checkpoint_before)


def send_to(request, outputs, env, same=0.0, answer=True):
    asked = []

    async def confirm(reason):
        asked.append(reason)
        return answer
    res = asyncio.run(Agent(Same(outputs, same), worker=Worker()).run(request, env, confirm=confirm))
    return res, asked


@pytest.mark.parametrize("again", ['why: x\ntype 6 "hello"\nclick 7\n', 'why: x\ntype_submit 6 "hello"\n',
                                   'why: x\ntype 6 "hello"\nkey Enter\n', 'why: x\ntype 6 "hello"\nclick "Send"\n'])
def test_someone_who_was_not_named_gets_nothing(again):
    env = People(*FIVE)
    res, _ = send_to(BOTH, [*TO_PRIYA, again, again] + END, env)
    assert env.sent == [("Priya Shah", "hello")]
    assert res.status != "done" and "Katherine" in res.speech and "Priya Shah" in res.speech


def test_a_draft_that_is_already_there_is_not_sent_to_the_wrong_person():
    env = People(*FIVE, who="Ada Lovelace")
    env.draft = "hello"
    env.tree = env.page()
    send_to("text Priya hello", ["click 7\n"] + END, env)
    assert env.sent == []


def test_the_same_text_is_not_sent_to_the_same_person_again():
    env = People(*FIVE)
    back = ["why: x\nclick 2\n", 'why: x\ntype 6 "hello"\nclick 7\n']
    res, _ = send_to(BOTH, [*TO_PRIYA, *back, *back] + END, env)
    assert env.sent == [("Priya Shah", "hello")] and res.status != "done" and "Katherine" in res.speech


@pytest.mark.parametrize("request_", ["text Priya hello and Grace hello too", "say hello to Priya and also to Grace", "text Priya and Grace hello"])
def test_the_same_text_can_go_to_everyone_named(request_):
    env = People(*FIVE)
    res, _ = send_to(request_, ["click 2\n", 'why: x\ntype 6 "hello"\nclick 7\n', "why: x\nclick 3\n",
                                'why: x\ntype 6 "hello"\nclick 7\n'] + END, env)
    assert env.sent == [("Priya Shah", "hello"), ("Grace Hopper", "hello")] and res.status == "done"


@pytest.mark.parametrize("request_, who, heading", [
    ("say yes", "Omar Reyes", True),                                  # whoever is open
    ("text Priya yes", "Priya Shah", True),
    ("text Dan yes", "Daniel Kim", True),
    ("tell Priya in Weekend trip yes", "Weekend trip", True),         # a group
    ("text Priya yes", "Priya, Omar & Grace", True),
    ("tell them Omar says yes", "Priya Shah", True),
    ("text Katherine yes", "Omar Reyes", False),                      # the screen doesn't say who is open
    ("ask the assistant what yes means", "Trip ideas", True),
    ("ask Claude to write yes to Omar", "Claude", True),
])
def test_ordinary_messages_are_sent(request_, who, heading):
    env = People(who, "Someone Else", who=who, heading=heading)
    res, asked = send_to(request_, ['type 3 "yes"\nclick 4\n'] + END, env)
    assert env.sent == [(who, "yes")] and res.status == "done"


@pytest.mark.parametrize("request_, who, same", [
    ("text Bill yes", "William Gates", 0.9),       # a nickname
])
def test_who_may_be_meant_is_asked_with_the_name(request_, who, same):
    for answer in (True, False):
        env = People(who, "Someone Else")
        _, asked = send_to(request_, ['type 3 "yes"\nclick 4\n'] + END, env, same=same, answer=answer)
        assert len(asked) == 1 and who in asked[0]
        assert env.sent == ([(who, "yes")] if answer else [])


def test_a_misheard_name_is_asked_about_before_anything_is_typed():
    env = People("Priya Shah", "Someone Else")
    res, asked = send_to("text Preya yes", ['type 3 "yes"\nclick 4\n'] + END, env)
    assert res.speech == "Did you mean Priya Shah?" and not asked and env.sent == []


def test_typing_a_name_to_look_for_them_is_not_a_message():
    env = People(*FIVE, who="Ada Lovelace")
    env.tree.elements[6].name = "Find people"
    send_to("text Katherine hello", ['type 6 "Katherine"\n'] + END, env)
    assert env.done[0]["text"] == "Katherine"


@pytest.mark.parametrize("request_, names", [
    (BOTH, ["Priya", "Katherine"]),
    ("say hello to Priya and also to Katherine", ["Priya", "Katherine"]),
    ("send the summary to Priya, Omar and Grace", ["Priya", "Omar", "Grace"]),
    ("send Omar uh just okay", ["Omar"]), ("Text Hello to Priya", ["Priya"]), ("Message Grace", ["Grace"]),
    ("text Priya that I'm going to Paris", ["Priya"]), ("tell Omar's brother hi", []), ("tell them Omar is coming", []),
    ("ask Claude to write an email to Omar", ["Claude"]), ("say yes", []), ("drag the Write report card to the Done column", []),
])
def test_who_a_message_is_for(request_, names):
    assert asked(request_) == names


def test_what_a_dialog_covers_is_not_called_gone():
    before = 'Page: "News"\n[1] link "Old bridge reopens"\n[2] link "Rain expected"'
    note = screen_change(before, 'Page: "News"\ndialog "Newsletter":\n  [1] button "No thanks"')
    assert "gone" not in note and 'dialog "Newsletter"' in note and "still there behind it" in note
    assert "gone" in screen_change(before, 'Page: "News"\n[1] link "Rain expected"')


def test_the_place_in_the_list_is_told_when_it_was_asked_for_by_place():
    rows = [el(i, "link", n) for i, n in enumerate(("Budget 2025", "Budget 2026 (copy)", "Budget 2026"), 1)]
    for i, r in enumerate(rows):
        r.bounds = (10, 40 * i, 200, 20)
    page = screen("Files", *(f'[{r.id}] link "{r.name}"' for r in rows), els=rows)
    assert _place(page, rows[2]) == "it was number 3 of the 3 on screen, counted from the top"
    step = {"action": {"tool": "click"}, "role": "link", "target": "Budget 2026", "result": "ok; " + _place(page, rows[2])}
    assert "number 3" in prompt.format_step(step)


@pytest.mark.parametrize("request_, sent", [
    ("send this and then ask Grace if she is free", [("Omar Reyes", "see you at noon")]),
    ("send this to Grace", []),
])
def test_a_draft_goes_to_whoever_is_open_when_told_to_send_it(request_, sent):
    env = People(*FIVE, who="Omar Reyes")
    env.draft = "see you at noon"
    env.tree = env.page()
    send_to(request_, ["click 7\n"] + END, env)
    assert env.sent == sent
