"""The loop ends when it's done, doesn't do again what just failed, and knows whether something is playing."""
import asyncio
import re
import time

import pytest

from test_agent_loop import FakeEnv, Worker, el, run, screen
from test_restraint import CLOSE, Careful, Desk, command, yes
from voxdom.brain import prompt
from voxdom.brain.agent import _MAY_PASS, Agent, _is_so, _new_lines, _renumbered, _scroll_reversals, _steps, media_change, screen_change
from voxdom.brain.fastpath import match
from voxdom.native.session import NativeResult

FIND = 'find "Omar"\n'
AGAIN = "why: x\n" + FIND


# --- 1. "was that all?" doesn't wait for the next screen to be read

class SlowReader(Careful):
    """Reading a screen ahead takes long, also when it's stopped."""
    reads = 0

    def prefill_screen(self, messages, checkpoint_before=None, stop=None):
        self.reads += 1
        time.sleep(0.5)
        return 0


class SlowDesk(Desk):
    async def settle(self, kind="full"):
        await asyncio.sleep(0.15)


def closing(request, enough, outs=CLOSE):
    llm, desk = SlowReader(list(outs), enough=enough), SlowDesk("Calendar", "Photos", "Mail")
    t0 = time.perf_counter()
    res = asyncio.run(Agent(llm, worker=Worker()).run(request, desk, confirm=yes))
    return res, llm.reads, time.perf_counter() - t0


def test_the_question_whether_that_was_all_does_not_wait_for_the_next_screen_to_be_read():
    res, reads, took = closing("close this window", [1.0])
    assert res.status == "done" and reads == 0 and took < 0.5


def test_whether_that_was_all_is_asked_while_the_app_settles_and_only_once():
    asked = []

    class Slow(Careful):
        def yes(self, messages, checkpoint_before=None):
            asked.append((messages[-1]["content"], time.perf_counter()))
            return super().yes(messages, checkpoint_before)

        def prefill_screen(self, messages, checkpoint_before=None, stop=None):
            asked.append(("read ahead: " + messages[-1]["content"], time.perf_counter()))
            return 0

    class Settling(SlowDesk):
        async def settle(self, kind="full"):
            await super().settle(kind)
            self.settled = time.perf_counter()

    desk = Settling("Calendar", "Photos", "Mail")
    res = asyncio.run(Agent(Slow(CLOSE, enough=[0.0, 1.0]), worker=Worker()).run("close this window and the next", desk, confirm=yes))
    assert res.status == "done" and desk.windows == ["Mail"]
    kinds = [text.split("\n")[0] for text, _ in asked]
    said = 'The user said: "close this window and the next"'
    # The first answer is no, so the screen is read ahead; without the steps, as what the last one did isn't in them yet.
    assert kinds == [said, "read ahead: Screen:", said] and asked[-1][1] < desk.settled
    assert "Photos window" in asked[1][0] and "Steps so far" not in asked[1][0] and "click [1]" not in asked[1][0]


def test_the_question_is_asked_again_if_the_screen_changed_after_it():
    class Late(SlowDesk):
        async def settle(self, kind="full"):
            await super().settle(kind)
            self.tree = screen('App: Desk | Window: "Sure?"', 'dialog "Close Calendar?":', '  [1] button "Keep"', els=[el(1, "button", "Keep")])

    llm = Careful(["click 1\n", "why: x\ndone\n"], enough=[1.0, 0.0])
    asyncio.run(Agent(llm, worker=Worker()).run("close this window", Late("Calendar", "Photos"), confirm=yes))
    assert len(llm.prompts) == 2 and "Close Calendar?" in llm.prompts[1]


@pytest.mark.parametrize("request_", ["what is behind this window?", "close this window and tell Priya about it"])
def test_the_screen_is_read_ahead_when_that_question_does_not_come_next(request_):
    _, reads, _ = closing(request_, [1.0], [CLOSE[0], "why: x\nanswer: Your photos.\n"])
    assert reads == 1


# --- 2. what just failed isn't done again

class Failing(FakeEnv):
    """Nothing works here, except clicking."""
    def __init__(self, error, tree=None):
        super().__init__(tree or screen("Page: People", '[1] button "Search"', els=[el(1, "button", "Search")]))
        self.error = error

    async def execute(self, a):
        self.done.append(dict(a))
        return NativeResult(a["tool"] == "click", self.error if a["tool"] != "click" else "ok")


NOT_HERE = "'Omar' is not on this page"


def test_what_is_not_there_is_not_looked_for_twice_on_the_same_screen():
    env = Failing(NOT_HERE)
    res, llm = run([FIND, AGAIN, "why: x\nclick 1\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["find", "click"]
    assert res.steps[1]["status"] == "repeat" and "it would fail again" in llm.prompts[2]


def test_it_is_looked_for_again_on_another_screen():
    env = Failing(NOT_HERE)
    act = env.execute

    async def execute(a):
        r = await act(a)
        if a["tool"] == "click":
            env.tree = screen("Page: More people", '[1] button "Search"', els=[el(1, "button", "Search")])
        return r
    env.execute = execute
    run([FIND, "why: x\nclick 1\n", AGAIN, "why: x\ndone\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["find", "click", "find"]


@pytest.mark.parametrize("error", ["timed out", "something is in front of it"])
def test_what_may_work_the_next_time_gets_one_more_try(error):
    env = Failing(error)
    run([FIND, AGAIN, AGAIN, "why: x\nclick 1\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["find", "find", "click"]


def test_a_timeout_says_what_it_was_and_gets_another_try():
    env = Failing("")

    async def execute(a):
        env.done.append(dict(a))
        if len(env.done) == 1:
            raise asyncio.TimeoutError
        return NativeResult(True, "ok")
    env.execute = execute
    res, _ = run([FIND, AGAIN, "why: x\ndone\n"], env)
    assert [s["status"] for s in res.steps[:2]] == ["error", "ok"] and res.steps[0]["detail"] == "TimeoutError"


@pytest.mark.parametrize("passes, error", [
    (False, "no element [12] on screen"), (False, '"Omar" is not in this window'), (False, 'no menu item matches "Omar"'),
    (False, "nothing typed: [3] button takes no text; type into a text field (if this opens one, click it first)"),
    (False, "drag needs: drag ID to ID, drag ID to X,Y or drag X,Y to X,Y"),
    (True, '"Omar" is in this window but couldn\'t be scrolled into view'), (True, "TimeoutError"), (True, "could not open Notes"), (True, "find failed: the page went away"),
    (True, 'nothing typed: couldn\'t put the cursor in "Message"'),
])
def test_which_errors_may_be_over_a_moment_later(passes, error):
    assert bool(_MAY_PASS.search(error)) == passes


class Clip(Failing):
    """A page that is never quite the same: a video's time goes on."""
    rows = [f"Comment {i}" for i in range(30)]

    async def snapshot(self):
        self.at = getattr(self, "at", 0) + 1
        return screen("Page: Clip", f"0:{self.at:02d} / 3:12", *self.rows, '[1] button "Search"', els=[el(1, "button", "Search")])


def test_a_clock_on_the_screen_does_not_make_it_another_screen():
    env = Clip(NOT_HERE)
    run([FIND, AGAIN, "why: x\nclick 1\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["find", "click"]


def test_it_is_looked_for_again_once_something_by_that_name_appears():
    env = Clip(NOT_HERE)
    act = env.execute

    async def execute(a):
        env.rows = [*env.rows, "Omar: nice one"]
        return await act(a)
    env.execute = execute
    run([FIND, AGAIN, "why: x\nclick 1\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["find", "find", "click"]


def test_the_same_screen_or_another():
    page = lambda *lines, head="Page: Orders": "\n".join([head, *lines])
    rows = [f"Order {i}" for i in range(20)]
    assert _new_lines(page(*rows), page(*rows)) == set()
    assert _new_lines(page(*rows, "0:01"), page(*rows, "0:02")) == {"0:02"}
    assert _new_lines(page("0:01"), page("0:02")) == {"0:02"}
    assert _new_lines(page("Loading"), page("Priya")) is None
    assert _new_lines(page(*rows), page(*(f"Order {i}" for i in range(20, 40)))) is None   # the next part of a list
    assert _new_lines(page(*rows), page(*rows, head="Page: Orders 2")) is None


def test_the_same_error_with_other_numbers_is_the_same_failure():
    drags = [f"drag 10,20 to {n},40\n" for n in (100, 110, 120)]
    env = Failing("the mouse could not move there")
    res, _ = run([drags[0], "why: x\n" + drags[1], "why: x\n" + drags[2], "why: x\nclick 1\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["drag", "drag", "click"] and res.steps[2]["status"] == "repeat"


def test_another_name_is_another_search():
    env = Failing("")

    async def execute(a):
        env.done.append(dict(a))
        return NativeResult(False, f"{a['text']!r} is not on this page")
    env.execute = execute
    run([f'{"why: x" + chr(10) if n else ""}find "Omar {n}"\n' for n in range(3)] + ["why: x\ndone\n"], env)
    assert [a["text"] for a in env.done] == ["Omar 0", "Omar 1", "Omar 2"]


@pytest.mark.parametrize("error, names_it", [
    ("'Next' is not on this page", False),     # it isn't on page A at all
    ("something is in front of it", True),     # it is, but covered there
])
def test_what_failed_twice_on_one_page_is_used_on_another_that_has_it(error, names_it):
    def page(title, *names):
        return screen(f"Page: {title}", *(f'[{i}] button "{n}"' for i, n in enumerate(names, 1)),
                      els=[el(i, "button", n) for i, n in enumerate(names, 1)])
    env = FakeEnv(page("A", "Menu", *["Next"] * names_it))

    async def execute(a):
        env.done.append(dict(a))
        if a["text"] == "Next":
            return NativeResult(env.tree.text().startswith("Page: B"), error)
        # Page A gets a new line each time, then page B opens.
        env.tree = page("B", "Next", "Menu") if len(env.done) >= 4 else page("A", "Menu", "Other", *["Next"] * names_it)
        return NativeResult(True, "ok")
    env.execute = execute
    nxt = 'why: x\nclick "Next"\n'
    run(['click "Next"\n', "why: x\nclick 1\n", nxt, "why: x\nback\n", nxt, "why: x\ndone\n"], env)
    assert [a["text"] for a in env.done if a["tool"] == "click"].count("Next") == 3


def test_numbers_that_failed_on_one_page_may_work_on_another():
    env = Failing("the mouse could not move there")

    async def execute(a):
        env.done.append(dict(a))
        if a["tool"] == "click":
            env.tree = screen("Page: Board", '[1] button "Search"', els=[el(1, "button", "Search")])
        return NativeResult(a["tool"] == "click", "the mouse could not move there")
    env.execute = execute
    drags = [f"drag 10,20 to {n},40\n" for n in (100, 110, 120)]
    run([drags[0], "why: x\n" + drags[1], "why: x\nclick 1\n", "why: x\n" + drags[2], "why: x\ndone\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["drag", "drag", "click", "drag"]


def test_after_a_refusal_the_same_line_is_written_as_another_tool():
    env = Failing(NOT_HERE)
    res, llm = run([FIND, AGAIN, AGAIN, "click 1\n", "why: x\ndone\n"], env)
    assert [a["tool"] for a in env.done] == ["find", "click"]
    words = llm.first_words[3]
    assert "find" not in words and {"click", "scroll", "ask_user"} <= set(words)
    assert llm.prefixes[3] == "why: x\n"                      # it goes on from its own reasoning
    assert res.steps[2]["rewritten"] and not res.steps[2]["reasoning_cut"]


def test_a_tool_that_starts_with_the_same_word_is_left_out_too():
    """Only the first token is held to the words: "click_point" would let "click" through."""
    page = screen("Page: People", '[1] button "Search"', '[2] button "Close"', els=[el(1, "button", "Search"), el(2, "button", "Close")])
    env = FakeEnv(page)   # a click changes nothing here
    _, llm = run(["click 1\n", "why: x\nclick 1\n"] + ["why: x\ndone\n"] * 3, env)
    env = Failing(NOT_HERE, page)
    _, llm = run(["click 9\n", "why: x\nclick 9\n", "why: x\nclick 9\n", "scroll down\n", "why: x\ndone\n", "why: x\ndone\n"], env)
    assert not any(w.startswith("click") for w in llm.first_words[3]) and "double_click" in llm.first_words[3]


def test_another_element_may_be_used_with_the_refused_tool():
    page = screen("Page: People", '[1] button "Search"', els=[el(1, "button", "Search")])
    env = Failing(NOT_HERE, page)
    _, llm = run(["click 9\n", "why: x\nclick 9\n", "why: x\nclick 1\n", "why: x\ndone\n"], env)
    assert [a["element_id"] for a in env.done] == [1] and not any(llm.first_words[:3])


def test_two_refusals_in_a_row_end_it_and_it_says_what_is_missing():
    env = Failing(NOT_HERE)
    menu = "why: x\nmenu_search \"Omar\"\n"
    res, llm = run(["click 1\n", AGAIN, menu, AGAIN, menu, "ask_user \"I couldn't finish that: Omar isn't on this page.\"\n"],
                   env, request="open the chat with Omar")
    assert [a["tool"] for a in env.done] == ["click", "find", "menu_search"] and len(res.steps) == 6
    assert llm.prefixes[-1].startswith("ask_user") and res.status == "ask_user" and "Omar" in res.speech


def test_every_number_in_a_result_is_the_one_the_model_knows():
    names = [f"Comment {i} by someone with rather a long name, about the stairs" for i in range(40)]
    page = lambda ns: screen("Page: Clip", *(f'[{i}] button "{n}"' for i, n in enumerate(ns, 1)),
                             els=[el(i, "button", n) for i, n in enumerate(ns, 1)])
    env = FakeEnv(page(names))   # then two new ones on top: the model's 3 and 5 are really 5 and 7

    async def execute(a):
        env.done.append(dict(a))
        if len(env.done) == 1:
            env.tree = page(["New one", "New two", *names])
            return NativeResult(True, "ok")
        return NativeResult(False, 'nothing typed: [5] button takes no text; it stayed in [7] button "a [5] b"')
    env.execute = execute
    res, _ = run(["click 9\n", 'why: x\ntype 3 "hi"\n', "why: x\ndone\n", "why: x\ndone\n"], env)
    assert env.done[1]["element_id"] == 5
    assert res.steps[1]["detail"] == 'nothing typed: [3] button takes no text; it stayed in [5] button "a [5] b"'


def test_the_tab_a_failed_search_points_to_has_the_number_the_model_knows():
    hint = "'open roles' is not on this page; tab [{}] \"Open roles [45] (careers.example.com)\" matches: switch_tab [{}]"
    assert _renumbered(hint.format(45, 45), {45: 47}) == hint.format(47, 47)


@pytest.mark.parametrize("said, closed", [("close the video tabs", [2]), ("close the video tabs and windows", [2, 3])])
def test_another_window_is_only_closed_when_windows_were_named(said, closed):
    class Judge(Careful):
        def yes_each(self, messages, items, slot="{item}"):
            return ["Video" in i for i in items]
    els = [el(1, "tab", "Mail"), el(2, "tab", "Video: stairs"), el(3, "window", "Video: boats")]
    env = FakeEnv(screen("Page: Mail", *(f'[{e.id}] {e.role} "{e.name}"' for e in els), els=els))
    asyncio.run(Agent(Judge(["close_tabs 2 3\n", "why: x\ndone\n"], enough=[1.0]), worker=Worker()).run(said, env, confirm=yes))
    assert env.done[0]["ids"] == closed


def test_numbers_are_changed_in_one_go_and_not_in_quotes():
    ids = {3: 7, 7: 9}
    assert _renumbered("from [3] to [7], not [4]", ids) == "from [7] to [9], not [4]"
    assert _renumbered("found 'see [3]'; couldn't use [3], it isn't [7]", ids) == "found 'see [3]'; couldn't use [7], it isn't [9]"


def test_repeats_that_were_asked_for_go_on():
    pages = iter(range(100))
    env = FakeEnv(screen("Page: Deck", '[3] button "New slide"', els=[el(3, "button", "New slide")]), lambda e, a: setattr(
        e, "tree", screen(f"Page: Deck {next(pages)}", '[3] button "New slide"', els=[el(3, "button", "New slide")])))
    run(["click 3\n"] + ["why: x\nclick 3\n"] * 2 + ["why: x\ndone\n"], env, request="add three slides")
    assert len(env.done) == 3


# --- 3. what is playing

def player(media, *names):
    els = [el(i, "button", n) for i, n in enumerate(names, 1)]
    return screen("Page: Clip", *([f"Media: {media}"] if media else []), *(f'[{e.id}] button "{e.name}"' for e in els), els=els)


def test_what_changed_in_a_player_is_said_in_words():
    page = lambda media, title="Clip": f'Page: "{title}"\nMedia: {media}\n[1] button "Play"'
    assert media_change(page("video playing, muted"), page("video paused, muted")) == ["the video is paused now"]
    assert media_change(page("video playing, muted"), page("video playing, sound on, captions on")) == \
        ["its sound is on now", "its captions are on now"]
    assert media_change(page("audio playing, sound on"), page("audio playing, sound on, speed 1.5x")) == ["its speed is 1.5x now"]
    assert media_change(page("video paused, sound on"), page("video paused, sound on")) == []
    # A new page: a video that hasn't started yet isn't one that was paused.
    assert media_change(page("video playing, sound on"), page("video paused, sound on", "Other")) == []
    assert media_change("Page: Home", page("video playing, sound on")) == ["the video is playing now"]
    assert media_change(page("video playing, sound on"), 'Page: "Clip"') == []   # no line: not known


def test_it_comes_first_in_the_result_and_the_question_whether_that_was_all_sees_it():
    note = screen_change(player("video playing, sound on", "Pause").text(), player("video paused, sound on", "Play").text())
    assert note.startswith("the video is paused now; ") and "Media:" not in note
    h = {"action": {"tool": "click", "element_id": 1, "text": None}, "target": "Pause", "role": "button", "result": "ok; " + note}
    assert "-> the video is paused now" in prompt.format_step(h)


def test_pausing_ends_once_the_page_says_so():
    playing, paused = player("video playing, sound on", "Pause"), player("video paused, sound on", "Play")
    env = FakeEnv(playing, lambda e, a: setattr(e, "tree", paused if e.tree is playing else playing))
    res, llm = command("pause the video", ["click 1\n"] + ["why: x\nclick 1\n"] * 3, env, enough=[1.0])
    assert res.status == "done" and len(env.done) == 1 and len(llm.prompts) == 1


@pytest.mark.parametrize("request_, media, action", [
    ("pause the video", "video paused, sound on", "click 1"),
    ("can you please pause this", "video paused, sound on", 'click "Play"'),
    ("pause it", "video paused, sound on", "key PlayPause"),
    ("play the video", "video playing, muted", "click 1"),
    ("mute it", "video playing, muted", "click 2"),
])
def test_what_is_so_already_is_not_pressed(request_, media, action):
    env = FakeEnv(player(media, "Play", "Mute (m)"))
    res, _ = command(request_, [action + "\n", "why: x\ndone\n"], env)
    assert env.done == [] and res.status == "done" and "already the current state" in res.steps[0]["detail"]


@pytest.mark.parametrize("request_, media, name", [
    ("pause the video", "video playing, sound on", "Pause"),              # it isn't yet
    ("pause the video", "", "Play"),                                      # not known
    ("pause the video", "video paused, sound on; video playing, muted", "Pause"),   # one still plays
    ("play the next video", "video playing, sound on", "Play next"),      # something else is meant
    ("play the video and turn on captions", "video playing, sound on", "Play"),
    ("play the video", "video playing, sound on", "Play all from Priya's list of clips"),
    ("play the video", "video playing, sound on", "Search"),
    ("unmute it", "video playing, muted", "Unmute"),
])
def test_other_presses_go_through(request_, media, name):
    assert _is_so({"tool": "click", "element_id": 1, "text": None}, el(1, "button", name), request_, player(media, name)) == ""


def test_the_key_may_be_for_a_music_app_behind_the_page():
    key = {"tool": "key", "element_id": None, "text": "PlayPause"}
    assert _is_so(key, None, "pause the music", player("video paused, sound on")) == ""
    assert _is_so(key, None, "pause the video", player("video paused, sound on"))


# --- 4. controls that are pressed again and again

def test_only_a_short_label_is_a_control_to_press_repeatedly():
    assert all(_steps(el(1, "button", n)) for n in ("Next", "Load more comments", "Skip 10 seconds", "›"))
    assert not any(_steps(el(1, "link", n)) for n in ("How I woke up at five for a month", "Ten more things you can cook in a pan"))
    assert not _steps(None)


def test_a_long_title_or_its_row_does_not_allow_a_second_click():
    for name, row in (("How I woke up at five for a month", ""), ("Reply", "Priya  Catch up on Friday")):
        e = el(1, "link", name)
        e.context = row
        pages = iter(range(100))
        env = FakeEnv(screen("Page: 0", f'[1] link "{name}"', els=[e]),
                      lambda env, a: setattr(env, "tree", screen(f"Page: {next(pages)}", f'[1] link "{name}"', els=[e])))
        run(["click 1\n", "why: x\nclick 1\n", "why: x\ndone\n"], env, request="use this one")
        assert len(env.done) == 1, name


# --- 5 and 6. instant commands, and what the prompt says

@pytest.mark.parametrize("said", ["open Music and play my mix", "quit Notes and Mail", "open Notes, then write hello"])
def test_two_parts_are_not_one_apps_name(said):
    assert match(said) is None


def test_an_app_with_and_inside_a_word_is_still_opened():
    assert match("open Android Studio")["text"] == "Android Studio"


def test_the_end_of_a_page_is_reached_by_scrolling():
    assert match("scroll to the bottom") == {"tool": "scroll", "element_id": None, "text": "bottom"}
    scrolls = [{"action": {"tool": "scroll", "text": t}, "result": "ok"} for t in ("top", "bottom", "up")]
    assert _scroll_reversals(scrolls) == 2


def test_the_prompt_names_them():
    assert re.search(r"^- scroll .*scroll top.*scroll bottom", prompt.SYSTEM, re.M) and "MissionControl" in prompt.SYSTEM
