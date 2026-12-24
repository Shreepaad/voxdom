"""Answering "Should I ...?" by voice, and stopping while it asks."""
import asyncio

import pytest

from test_agent_loop import FakeEnv, FakeLLM, Worker, el, screen
from voxdom.brain.agent import Agent
from voxdom.ipc import server
from voxdom.ipc.server import Engine, read_answer

REASON = 'send "hello" to Ravi in Messages'


@pytest.mark.parametrize("said, meaning", [
    ("Yes.", "yes"), ("okay, do it", "yes"), ("yes please, send it", "yes"), ("Yes, send it to Ravi.", "yes"),
    ("Yes please do.", "yes"), ("Sure thing.", "yes"), ("ok send", "yes"), ("Yep, that's right.", "yes"), ("Go for it!", "yes"),
    ("not ok", "no"), ("Okay, not yet.", "no"), ("no, that's right", "no"), ("do", "unclear"), ("send", "unclear"),
    ("Yes, but only the first.", "new"), ("sure thing, but to Omar", "new"), ("go for it tomorrow", "new"),
    ("no", "no"), ("Don\u2019t send it.", "no"), ("no thanks", "no"), ("cancel that", "no"),
    ("", "unclear"), ("hm", "unclear"),
    ("no, send it to Omar instead", "new"), ("send it to Omar instead", "new"), ("okay but make it Thursday", "new"),
])
def test_what_an_answer_means(said, meaning):
    assert read_answer(said, REASON) == meaning


def test_a_name_in_the_message_is_not_who_its_sent_to():
    assert read_answer("yes, to Priya", 'send "Hi Priya" to Omar in Mail') == "new"
    assert read_answer("yes, to Omar", 'send "Hi Priya" to Omar in Mail') == "yes"


def during_question(monkeypatch, then, timeout=20.0):
    """Run a command up to "Should I click Send?", then do `then`. Returns what was sent, clicked and run."""
    monkeypatch.setattr(server, "CONFIRM_S", timeout)

    async def go():
        eng, sent, asked = Engine("x"), [], []
        env = FakeEnv(screen("App: Mail", els=[el(1, "button", "Send")]))

        async def broadcast(e, cli=None): sent.append(e)
        async def make_env(context, target="auto"): return env
        eng.broadcast, eng._env = broadcast, make_env
        eng.agent = Agent(FakeLLM(["click 1\nsay: Sending."] + ["done\nsay: ok"] * 4), worker=Worker())
        run = eng._run

        async def spy(request, *a, **k):
            asked.append(request)
            await run(request, *a, **k)
        eng._run = spy
        eng.task = asyncio.ensure_future(eng._run("send it", None, None, False))
        while eng.confirm_fut is None:
            await asyncio.sleep(0.01)
        await then(eng)
        await asyncio.sleep(0.1)
        still = eng.confirm_fut is not None
        await eng._cancel()
        return [e["ok"] for e in sent if e["type"] == "confirm_result"], len(env.done), asked, still
    return asyncio.run(go())


def say(text, wait=0.0):
    async def then(eng):
        await eng._ptt_down({})
        await asyncio.sleep(wait)
        await eng._ptt_up({"text": text})
    return then


def test_stopping_closes_the_question(monkeypatch):
    # Without this the app went on swallowing Return and Esc everywhere.
    results, clicks, _, _ = during_question(monkeypatch, lambda eng: eng._cancel())
    assert results == [False] and clicks == 0


def test_silence_keeps_the_question_up(monkeypatch):
    _, clicks, asked, still = during_question(monkeypatch, say(""))
    assert still and clicks == 0 and asked == ["send it"]


def test_a_correction_cancels_and_runs_instead(monkeypatch):
    results, clicks, asked, _ = during_question(monkeypatch, say("send it to Omar instead"))
    assert results == [False] and clicks == 0 and asked == ["send it", "send it to Omar instead"]


def test_a_yes_still_counts_when_time_runs_out_while_saying_it(monkeypatch):
    results, clicks, asked, _ = during_question(monkeypatch, say("Yes.", wait=0.3), timeout=0.1)
    assert results == [True] and clicks == 1 and asked == ["send it"]


def test_no_answer_means_no(monkeypatch):
    async def wait(eng): await asyncio.sleep(0.3)
    results, clicks, _, _ = during_question(monkeypatch, wait, timeout=0.1)
    assert results == [False] and clicks == 0


def shown(*steps):
    """The app's messages about a question it holds back: (shown, seconds to wait after)."""
    async def then(eng):
        for is_shown, wait in steps:
            await eng._on_message(None, "daemon", {"type": "confirm_shown", "shown": is_shown})
            await asyncio.sleep(wait)
    return then


def test_a_question_held_back_while_dictating_waits_and_then_gets_its_full_time(monkeypatch):
    _, clicks, _, still = during_question(monkeypatch, shown((False, 0.4)), timeout=0.2)
    assert still and clicks == 0
    _, _, _, still = during_question(monkeypatch, shown((False, 0.4), (True, 0.0)), timeout=0.2)
    assert still                                                    # its time starts when it's shown
    results, clicks, _, still = during_question(monkeypatch, shown((False, 0.4), (True, 0.3)), timeout=0.2)
    assert results == [False] and clicks == 0 and not still


def test_a_question_is_not_held_back_for_ever(monkeypatch):
    monkeypatch.setattr(server, "HELD_S", 0.2)
    results, clicks, _, still = during_question(monkeypatch, shown((False, 0.15), (False, 0.15)))
    assert results == [False] and clicks == 0 and not still         # saying it again doesn't add time


def test_without_word_from_the_app_a_question_ends_as_before(monkeypatch):
    results, clicks, _, still = during_question(monkeypatch, shown(), timeout=0.05)
    assert results == [False] and clicks == 0 and not still
