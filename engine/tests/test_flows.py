"""Requests with several parts: what is remembered between them, going back for the next one, and going round in circles."""
import asyncio

import pytest

from test_agent_loop import FakeEnv, Worker, el, screen, yes
from test_restraint import Careful
from voxdom.brain import prompt
from voxdom.brain.agent import _SEVERAL, MAX_IDLE, Agent, _heading, _same_element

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
