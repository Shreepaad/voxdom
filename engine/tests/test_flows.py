"""Requests with several parts: what is remembered between them, going back for the next one, and going round in circles."""
import asyncio
import re

import pytest

from test_agent_loop import FakeEnv, Worker, el, screen, yes
from test_restraint import Careful
from voxdom.brain import prompt
from voxdom.brain.agent import _COMPARING, _SEVERAL, MAX_IDLE, SCREEN_CHARS, Agent, _describe, _heading, _in_short, _last_part, _same_element
from voxdom.native.session import NativeResult

NAV = [el(1, "button", "Calendar"), el(2, "button", "Messages")]
LINES = ['[1] button "Calendar"', '[2] button "Messages"']
CALENDAR = screen("Page: Hub", *LINES, "# This week", "Dentist, Wednesday 4:15 PM", els=NAV)
MESSAGES = screen("Page: Hub", *LINES, "# Omar", '[3] textbox "Message"', els=[*NAV, el(3, "textbox", "Message")])


class Twice(Careful):
    """`twice`: how likely using something again would do a part twice."""
    def __init__(self, outputs, twice=0.0, **kw):
        super().__init__(outputs, **kw)
        self.twice, self.asked = twice, 0

    def stream(self, messages, first_words=(), prefix="", **kw):
        assert len(first_words) != 1   # the real one can't choose from one
        while prefix.startswith("ask_user") and not self.outputs[0].startswith("ask_user"):
            self.outputs.pop(0)
        return super().stream(messages, first_words=first_words, prefix=prefix, **kw)

    def yes(self, messages, checkpoint_before=None):
        if "again. Would that" in messages[-1]["content"]:
            self.asked += 1
            return self.twice
        return super().yes(messages, checkpoint_before)


def hub():
    """Two pages, and a menu to go from one to the other."""
    def act(env, a):
        if a["tool"] == "click":
            env.tree = {1: CALENDAR, 2: MESSAGES}[a["element_id"]]
    return FakeEnv(screen("Page: Hub", *LINES, "# Welcome", els=NAV), act)


def command(request, outputs, env, **judged):
    llm = Twice(outputs, **judged)
    return asyncio.run(Agent(llm, worker=Worker()).run(request, env, confirm=yes)), llm


def test_a_button_is_found_again_by_its_row_after_another_row_is_gone():
    def todo(*names):
        rows = [(2 * i, n) for i, n in enumerate(names, 1)]
        t = screen("Page: To-do", *[ln for i, n in rows for ln in (n, f'[{i}] button "Done"')], els=[el(i, "button", "Done") for i, _ in rows])
        t.target_id = "page"   # a web page: its nodes are drawn again
        for e in t.elements.values():
            e.backend_id = 100 * len(names) + e.id
        return t
    old, new = todo("Water", "Bank", "Drill"), todo("Bank", "Drill")
    assert _same_element(old, new, 4) == 2 and _same_element(old, new, 6) == 4 and _same_element(old, new, 2) is None


def test_a_note_said_again_is_shown_once():
    _, llm = command("check when the dentist is and message Omar the time",
                     ["click 1\n", "why: Dentist [3] is at 4\nclick 2\n", "why: b\nclick 1\n", "why: Dentist [5] is at 4\nclick 2\n",
                      "why: c\nanswer\nsay: Okay.\n"], hub())
    assert llm.prompts[4].count("your note then: Dentist is at 4") == 1


OUT = ["click 1\n", "why: Dentist is Wednesday 4:15 PM; now Messages\nclick 2\n", "why: sent\nanswer\nsay: Okay.\n"]


def test_what_was_noted_on_an_earlier_page_is_still_there_on_the_next():
    _, llm = command("check when the dentist is and message Omar the time", list(OUT), hub())
    assert "your note then: Dentist is Wednesday 4:15 PM" in llm.prompts[2]


def test_a_request_with_one_part_is_shown_as_before():
    _, llm = command("open my messages", list(OUT), hub())
    assert "your note then" not in llm.prompts[2] and " under " not in llm.prompts[2]


@pytest.mark.parametrize("request_, several", [
    ("send this and then start a new chat", True), ("open Arc, Drift", True), ("add Ember, or Slate if it's sold out", True),
    ("archive this email", False), ("skip this song", False), ("open the cheapest kettle", False), ("open wiki.example.com", False),
])
def test_which_requests_may_have_several_parts(request_, several):
    assert bool(_SEVERAL.search(request_)) == several


def test_heading_an_element_stands_under():
    add = el(4, "button", "Add to cart")
    t = screen("Page: Shop", LINES[0], "# Kettles", "## [9] Drift kettle", '[4] button "Add to cart"', els=[NAV[0], add])
    assert _heading(t, add) == "Drift kettle" and _heading(t, NAV[0]) == "" and _heading(t, None) == ""


@pytest.mark.parametrize("twice, went_back", [(0.1, True), (0.9, False)])
def test_going_back_for_the_next_part_unless_that_does_a_part_twice(twice, went_back):
    env = hub()
    command("check when the dentist is and message Omar the time",
            ["click 1\n", "why: a\nclick 2\n", "why: b\nclick 1\n", "why: c\nanswer\nsay: Okay.\n"], env, twice=twice)
    assert [a["element_id"] for a in env.done] == ([1, 2, 1] if went_back else [1, 2])


def test_one_part_is_never_asked_about_doing_it_twice():
    env = hub()
    _, llm = command("open my calendar", ["click 1\n", "why: a\nclick 2\n", "why: b\nclick 1\n", "why: c\nanswer\nsay: Okay.\n"], env)
    assert llm.asked == 0 and [a["element_id"] for a in env.done] == [1, 2]


def test_two_pages_in_turns_get_a_warning_and_then_it_has_to_say_so():
    turns = [f"why: x\nclick {1 + i % 2}\n" for i in range(20)]
    res, llm = command("check when the dentist is and message Omar the time", turns + ["ask_user \"I couldn't finish that: I didn't message Omar. Shall I?\"\n"], hub())
    # Two new pages, then only ones it had seen.
    assert len(llm.prompts) == 2 + MAX_IDLE + 1
    assert "goes round in circles" in llm.prompts[2 + MAX_IDLE // 2] and "goes round in circles" not in llm.prompts[1 + MAX_IDLE // 2]
    assert llm.prefixes[-1].startswith("ask_user") and not any(p.startswith("ask_user") for p in llm.prefixes[:-1])
    assert res.status == "ask_user" and "didn't message Omar" in res.speech


def test_new_screens_every_time_are_not_circles():
    def act(env, a):
        n = len(env.done)
        env.tree = screen("Page: List", '[1] button "Next"', f"Item {n}", els=[el(1, "button", "Next")])
    env = FakeEnv(screen("Page: List", '[1] button "Next"', els=[el(1, "button", "Next")]), act)
    res, llm = command("press next ten times and then stop", ["why: x\nclick 1\n"] * 10 + ["why: x\nanswer\nsay: Okay.\n"], env)
    assert len(env.done) == 10 and not any("circles" in p for p in llm.prompts)


def test_a_missing_part_is_not_called_done_when_it_keeps_repeating_another():
    env = hub()
    res, llm = command("check when the dentist is and message Omar the time",
                       ["click 1\n", "why: a\nclick 2\n", "why: b\nclick 1\n", "why: b\nclick 1\n", "ask_user \"I couldn't finish that: I didn't message Omar.\"\n"],
                       env, twice=0.9)
    assert res.status == "ask_user" and res.speech == "I couldn't finish that: I didn't message Omar."


@pytest.mark.parametrize("request_, done_early", [("check the dentist and tell Omar the time", False), ("open the calendar, then my messages", True)])
def test_opening_a_chat_is_not_telling_someone(request_, done_early):
    res, llm = command(request_, list(OUT), hub(), enough=[0.0, 0.9])
    assert (len(llm.prompts) == 2 and res.status == "done") == done_early


def test_a_note_about_the_screen_in_front_is_not_shown():
    _, llm = command("check when the dentist is and message Omar the time",
                     ["click 1\n", "why: Dentist is at 4\nclick 1\n", "why: b\nclick 2\n", "why: c\nanswer\nsay: Okay.\n"], hub())
    assert "Dentist is at 4" not in llm.prompts[2] and "your note then: Dentist is at 4" in llm.prompts[3]


def test_a_number_from_another_screen_is_not_shown():
    """[10] was Details in the shop; on the kettle's page it was Add to cart, and "click 10" bought it."""
    step = {"action": {"tool": "click", "element_id": 10}, "target": "Details", "result": "ok"}
    assert "[10]" in prompt.format_history([step])
    shown = prompt.format_history([step | {"elsewhere": True}])
    assert "[10]" not in shown and '"Details"' in shown


PRICES = [el(3, "button", "Arc kettle"), el(4, "button", "Drift kettle")]
SHOP = screen("Page: Hub", *LINES, "# Kettles", '[3] button "Arc kettle"', "$49", '[4] button "Drift kettle"', "$27", els=[*NAV, *PRICES])
ARC = screen("Page: Hub", *LINES, "# Arc kettle", "Warranty: 2 years", '[3] button "Add to cart"', els=[*NAV, el(3, "button", "Add to cart")])


def shop(fails=False):
    def act(env, a):
        if a["tool"] == "click" and a["element_id"] is not None:
            env.tree = {1: CALENDAR, 2: SHOP, 3: ARC}[a["element_id"]]
    class Env(FakeEnv):
        async def execute(self, a):
            r = await super().execute(a)
            return NativeResult(False, f"{a['text']!r} is not on this page") if a["element_id"] is None else r
    return Env(screen("Page: Hub", *LINES, "# Welcome", "Open until 6", els=NAV), act)


def test_what_earlier_screens_said_is_shown_until_it_is_in_front_again():
    _, llm = command("compare the warranty of the Arc and Drift kettle", ["click 2\n", "why: a\nclick 3\n", "why: b\nclick 2\n", "why: c\nanswer\nsay: Okay.\n"], shop())
    other = [p.split("Other screens")[1].split("Request:")[0] if "Other screens" in p else "" for p in llm.prompts]
    assert "Kettles" not in other[1] and "at first, Welcome: Open until 6" in other[1]
    assert 'after step 1, Kettles: "Arc kettle" / $49 / "Drift kettle" / $27' in other[2] and "Messages" not in other[2]
    assert "Arc kettle: Warranty: 2 years" in other[3] and "$27" not in other[3]


def test_other_screens_are_only_kept_for_several_parts():
    _, llm = command("open the Arc kettle", ["click 2\n", "why: a\nclick 3\n", "why: b\nanswer\nsay: Okay.\n"], shop())
    assert not any("Other screens" in p for p in llm.prompts)


def test_it_is_told_where_something_was():
    _, llm = command("compare the Arc kettle and the Drift kettle",
                     ["click 2\n", "why: a\nclick 3\n", 'why: b\nclick "Drift kettle (in: $27)"\n', "why: c\nanswer\nsay: Okay.\n"], shop())
    assert '"Drift kettle" was on the screen that step 1 opened: go back there for it' in llm.prompts[3]


def test_a_long_screen_is_kept_in_short_with_what_the_request_is_about():
    lines = [f"Something else entirely, number {i}" for i in range(100)]
    lines[70] = "Warranty: 2 years"
    text = _in_short(lines, "compare the warranty")
    assert "Warranty: 2 years" in text and len(text) <= SCREEN_CHARS


def test_the_text_below_a_button_is_not_taken_for_the_next_one():
    assert _describe(SHOP, 4) == "Drift kettle"
    done = screen("Page: To-do", "Water", '[1] button "Done"', "Bank", '[2] button "Done"', els=[el(1, "button", "Done"), el(2, "button", "Done")])
    assert _describe(done, 2) == "Done (in: Bank)"


def test_actions_that_were_not_run_are_named():
    _, llm = command("open the Arc and the Drift kettle", ["click 2\n", "why: a\nclick 3\nclick 4\nsay: Opening.\n", "why: b\nanswer\nsay: Okay.\n"], shop())
    assert 'the screen changed; 1 extra action(s) not run ("Drift kettle"), plan them again' in llm.prompts[2]


@pytest.mark.parametrize("request_, last", [
    ("sign me up and then change my branch to North", "change my branch to North"), ("finish the first two, delete the last one, and add buy stamps", "add buy stamps"),
    ("renew it, then return the other one, thanks", "return the other one"), ("open the calendar.", ""), ("add Ember, or Slate if it's sold out", ""), ("no, the newest one", ""), ("okay, close it and open Mail", "open Mail"),
])
def test_the_last_part_of_a_request(request_, last):
    assert _last_part(request_) == last


class Parts(Twice):
    """`last`: how sure it is, each time, that the last part was done."""
    def __init__(self, outputs, last=(1.0,), **kw):
        super().__init__(outputs, **kw)
        self.last, self.parts = list(last), 0

    def yes(self, messages, checkpoint_before=None):
        if "last part of what the user asked for" in messages[-1]["content"]:
            self.parts += 1
            return self.last.pop(0) if len(self.last) > 1 else self.last[0]
        return super().yes(messages, checkpoint_before)


def parts(request, outputs, **judged):
    llm, env = Parts(outputs, **judged), hub()
    return asyncio.run(Agent(llm, worker=Worker()).run(request, env, confirm=yes)), llm, env


@pytest.mark.parametrize("last, clicks", [((0.02, 0.9), [1, 2]), ((0.9,), [1])])
def test_it_does_not_stop_before_the_last_part(last, clicks):
    res, _, env = parts("open the calendar and then the messages", ["click 1\n", "why: a\nclick 2\n"], enough=[0.9, 0.9], last=last)
    assert res.status == "done" and [a["element_id"] for a in env.done] == clicks


def test_done_is_not_accepted_once_while_the_last_part_is_missing():
    res, llm, env = parts("open the calendar and then the messages", ["click 1\n", "why: a\ndone\nsay: Done.\n", "why: b\nclick 2\n", "why: c\ndone\nsay: Done.\n"],
                          enough=[0.1, 0.1], last=(0.02,))
    assert 'this part of the request isn\'t done yet: "the messages"' in llm.prompts[2]
    assert res.status == "done" and [a["element_id"] for a in env.done] == [1, 2] and llm.parts == 1


def test_one_part_is_not_asked_about_a_last_part():
    _, llm, _ = parts("open the calendar", ["click 1\n", "why: a\ndone\nsay: Done.\n"], enough=[0.9])
    assert llm.parts == 0


def rooms(way_back='[3] button "All rooms"', labels=("Details", "Details"), site=()):
    """A list whose items open on a page of their own, with a button back."""
    els = [el(i, "button", n) for i, n in enumerate(labels, 3)]
    listed = screen("Page: Hub", *LINES, *site, "# Rooms", *[x for e, r in zip(els, ("Oak", "Elm")) for x in (r, f'[{e.id}] button "{e.name}"')], els=[*NAV, *els])
    back = re.search(r'"(.*)"', way_back)[1]
    own = lambda n, seats: screen("Page: Hub", *LINES, *site, way_back, f"# {n}", f"{seats} seats", '[4] button "Book"', els=[*NAV, el(3, "button", back), el(4, "button", "Book")])

    def act(env, a):
        if env.tree is listed and a["tool"] == "click" and a["element_id"] in (3, 4):
            env.tree = own(*(("Oak", 8), ("Elm", 14))[a["element_id"] - 3])
        elif a["element_id"] == 3 and back == "All rooms":
            env.tree = listed

    class Env(FakeEnv):
        async def execute(self, a):
            r = await super().execute(a)
            return NativeResult(False, "these aren't links") if a["tool"] == "open_tabs" else r
    return Env(listed, act)


@pytest.mark.parametrize("asks", ["click 3\nclick 4\nsay: Looking.\n", "open_tabs 3 4\nsay: Looking.\n"])
@pytest.mark.parametrize("site", [(), ("# The same on every page",)])
def test_things_to_compare_are_opened_one_after_the_other(asks, site):
    env = rooms(site=site)
    _, llm = command("compare the seats of the Oak and Elm rooms and book the one with the most", [asks, "why: x\nanswer\nsay: Elm.\n"], env)
    assert [a["element_id"] for a in env.done if a["tool"] == "click"] == [3, 3, 4]
    assert "14 seats" in llm.prompts[1].split("Steps so far")[0] and "Oak: " in llm.prompts[1] and "8 seats" in llm.prompts[1]


def test_without_a_way_back_nothing_else_is_pressed():
    env = rooms(way_back='[3] button "Report a problem"')
    _, llm = command("compare the seats of the Oak and Elm rooms", ["click 3\nclick 4\nsay: Looking.\n", "why: x\nanswer\nsay: Okay.\n"], env)
    assert [a["element_id"] for a in env.done] == [3] and "1 extra action(s) not run" in llm.prompts[1]


def test_buttons_that_do_something_are_not_pressed_instead_of_opened():
    env = rooms(labels=("Reserve", "Reserve"))
    command("compare the seats of the Oak and Elm rooms", ["open_tabs 3 4\nsay: Looking.\n", "why: x\nanswer\nsay: Okay.\n"], env)
    assert not [a for a in env.done if a["tool"] == "click"]


@pytest.mark.parametrize("request_, compares", [
    ("compare Arc and Drift", True), ("put the lightest in my cart", True), ("reserve whichever has the fewest pages", True),
    ("open the Arc and the Drift kettle", False), ("add a request for guest access", False), ("save the rest and the latest test", False),
])
def test_which_requests_compare(request_, compares):
    assert bool(_COMPARING.search(request_)) == compares


def test_labels_that_other_pages_have_too_are_kept_but_not_the_menu():
    env = rooms()
    _, llm = command("compare the seats of the Oak and Elm rooms", ["click 3\nclick 4\nsay: Looking.\n", "why: x\nanswer\nsay: Okay.\n"], env)
    other = llm.prompts[1].split("Other screens")[1]
    assert '"Book"' in other and "Messages" not in other


@pytest.mark.parametrize("texts, held", [(["Oak Details", "Elm Details", "Yew Details"], False), (["Oak 8 seats Details", "Elm 14 seats Details", "Yew 9 seats Details"], True)])
def test_a_list_of_names_alone_is_not_given_to_compare(texts, held):
    env = rooms()
    async def items(whole=False):
        return [{"text": t, "href": ""} for t in texts]
    env.items = items
    res, _ = command("book the biggest of the Oak and Elm rooms", ["click 3\nsay: Looking.\n", "why: x\nanswer\nsay: Okay.\n"], env)
    assert (res.steps[0]["status"] == "repeat") == held
