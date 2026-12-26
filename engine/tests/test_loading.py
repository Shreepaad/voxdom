"""Pages that take seconds to fill: waited for only while the page says so and the request needs what is coming."""
import asyncio

import pytest

from test_agent_loop import FakeEnv, Worker, el, screen, yes
from test_restraint import Careful
from voxdom.brain import agent as A
from voxdom.brain.agent import Agent, _loading

WAITING = screen("Page: Bank", "# Statements", "Loading your statements…")
READY = screen("Page: Bank", "# Statements", 'March statement: [1] button "View"', els=[el(1, "button", "View")])


class Asked(Careful):
    """`needed`: how likely what is still loading is what the request needs."""
    def __init__(self, outputs, needed=1.0, **kw):
        super().__init__(outputs, **kw)
        self.needed, self.asked = needed, 0

    def yes(self, messages, checkpoint_before=None):
        if "still loading something" in messages[-1]["content"]:
            self.asked += 1
            return self.needed
        return super().yes(messages, checkpoint_before)


class Slow(FakeEnv):
    """Ready after so many reads."""
    def __init__(self, reads, first=WAITING):
        super().__init__(first)
        self.left = reads

    async def snapshot(self):
        self.left -= 1
        if self.left <= 0:
            self.tree = READY
        return self.tree


def view_march(env, outputs=("click 1\nsay: Opening it.\n", "why: x\ndone\nsay: Done.\n"), **kw):
    llm = Asked(list(outputs), **kw)
    return asyncio.run(Agent(llm, worker=Worker()).run("view the March statement", env, confirm=yes)), llm


def test_the_model_is_shown_the_page_once_its_content_is_there():
    env = Slow(3)
    res, llm = view_march(env)
    assert "March statement" in llm.prompts[0] and "Loading your" not in llm.prompts[0]
    assert res.status == "done" and [a["tool"] for a in env.done] == ["click"] and llm.asked == 1


def test_what_loads_may_have_nothing_to_do_with_the_request():
    res, llm = view_march(FakeEnv(screen("Page: Bank", 'March statement: [1] button "View"', "Loading more…", els=[el(1, "button", "View")])), needed=0.1)
    assert "Loading more" in llm.prompts[0] and res.status == "done"


def test_a_ready_page_is_not_asked_about():
    _, llm = view_march(FakeEnv(READY))
    assert llm.asked == 0


def test_waiting_has_a_limit_and_is_done_once(monkeypatch):
    monkeypatch.setattr(A, "LOAD_WAIT_S", 0.3)
    _, llm = view_march(FakeEnv(WAITING), ["scroll down\nsay: Looking.\n", "why: x\nanswer\nsay: It's still loading.\n"])
    assert len(llm.prompts) == 2 and llm.asked == 1


@pytest.mark.parametrize("line, loading", [
    ("Loading your statements…", True), ("  Loading...", True), ('[3] button "Loading…"', True), ("Please wait", True),
    ("Loading", True), ("Just a moment…", True), ("Loading dock 4: ask at the desk", False), ("Downloading music is easy…", False),
    ('[2] link "How page loading works"', False), ("Please wait outside until you are called", False),
])
def test_which_lines_say_that_it_is_loading(line, loading):
    assert asyncio.run(_loading(screen("Page: x", line), FakeEnv(None))) == loading


def test_a_spinner_without_words_counts_too():
    env = FakeEnv(None)
    async def spins():
        return True
    env.loading = spins
    assert asyncio.run(_loading(READY, env))
