"""Dictation, what is kept of what you said, and what never reaches the logs, on the engine's side."""
import asyncio
import json
import threading

import pytest

from test_agent_loop import FakeEnv, FakeLLM, Worker, el, screen
from voxdom.brain import agent as agent_module
from voxdom.brain.agent import Agent
from voxdom.brain.notes import Notes
from voxdom.ipc import server
from voxdom.ipc.server import Engine, read_answer

FIXED = "Let's meet at five, no wait, six on Friday."


class Link:
    def __init__(self, fail=None):
        self.wrote, self.fail = [], fail

    async def request(self, kind, timeout=5.0, **kw):
        assert kind == "insert_text"
        if self.fail:
            raise self.fail
        self.wrote.append(kw["text"])
        return {"ok": True, "detail": ""}


def engine(tmp_path, outputs=(), link=None):
    eng, sent = Engine("x"), []

    async def broadcast(e, cli=None): sent.append(e)
    eng.broadcast, eng.link, eng.llm, eng.worker = broadcast, link, FakeLLM(outputs), Worker()
    eng.agent = Agent(eng.llm, worker=eng.worker)
    eng.agent.notes = Notes(tmp_path / "notes.json")
    return eng, sent


def dictated(sent):
    return [(e["ok"], e["text"], e["detail"]) for e in sent if e["type"] == "dictated"]


def test_dictation_is_always_answered(tmp_path):
    for link, said, want in [(Link(), "um hello", (True, "Hello", "")), (Link(), "um", (False, "", "Didn't hear anything")),
                             (None, "hello", (False, "Hello", "Couldn't write it here")),
                             (Link(asyncio.TimeoutError()), "hello", (False, "Hello", "Couldn't write it here")),
                             (Link(ConnectionError()), "hello", (False, "Hello", "Couldn't write it here"))]:
        eng, sent = engine(tmp_path, link=link)
        asyncio.run(eng._dictate(said))
        assert dictated(sent) == [want]


def test_dictation_doesnt_wait_for_a_busy_model_and_keeps_its_order(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "REWRITE_S", 0.1)
    link, free = Link(), threading.Event()
    eng, sent = engine(tmp_path, ["Let's meet at six on Friday."], link)

    async def go():
        eng.worker.submit(free.wait, 5)      # a command is using the model
        await asyncio.gather(eng._dictate(FIXED), eng._dictate("bye"))
        free.set()
        await eng._dictate(FIXED)            # free again: rewritten
    asyncio.run(go())
    assert link.wrote == [FIXED, "Bye", "Let's meet at six on Friday."] and len(dictated(sent)) == 3


def test_a_failing_model_still_writes_what_was_said(tmp_path):
    link = Link()
    eng, sent = engine(tmp_path, [], link)   # stream raises: nothing left to say
    asyncio.run(eng._dictate(FIXED))
    assert link.wrote == [FIXED] and dictated(sent)[0][0]


def test_dictating_leaves_a_waiting_question_alone(tmp_path):
    eng, _ = engine(tmp_path, link=Link())

    async def go():
        eng.confirm_fut, eng.confirm_reason = asyncio.get_running_loop().create_future(), 'click "Send"'
        await eng._on_message(None, "daemon", {"type": "dictation", "text": "yes, send it"})
        await asyncio.sleep(0.05)
        return eng.confirm_fut.done()
    assert not asyncio.run(go()) and eng.link.wrote == ["Yes, send it"]


def test_words_of_the_page_in_a_question_are_not_an_answer():
    reason = 'click "Archive" for 2 items: "Omar send the report", "Priya"'
    assert read_answer("yes, archive them", reason) == "yes"
    assert read_answer("okay send Omar the report", reason) == "new"


def learned(tmp_path, asked, answer, yes):
    eng, _ = engine(tmp_path)
    eng.llm.yes = yes
    asyncio.run(eng._learn(asked, answer))
    return eng.agent.notes.items


def test_an_answer_is_kept_in_your_words_only(tmp_path):
    asked = {"request": "text Omar hi", "said": "I see Omar Reyes and Omar Soprano. Which one?"}
    assert learned(tmp_path, asked, "Stark", lambda m: 0.2) == []
    assert learned(tmp_path, asked, "Stark", lambda m: 0.9) == ['for "text Omar hi" the user said: "Stark"']


def test_secrets_and_failures_are_not_kept(tmp_path):
    def broken(m): raise RuntimeError("model gone")
    assert learned(tmp_path, {"request": "sign in", "said": "What's the password?"}, "hunter2", lambda m: 1.0) == []
    assert learned(tmp_path, {"request": "sign in", "said": "What's the 6-digit code?"}, "123456", lambda m: 1.0) == []
    assert learned(tmp_path, {"request": "text Omar", "said": "Where?"}, "Messages", broken) == []


@pytest.fixture
def talk(tmp_path):
    eng, said = engine(tmp_path)[0], []

    async def say(t): said.append(t)
    eng._say = say
    return eng, said, lambda r: asyncio.run(eng._conversational(r))


def test_remember_and_forget(talk):
    eng, said, run = talk
    assert run("Remember that Omar is in Messages.") and run("remember my sister is Priya")
    assert run("Hey, can you remember that Omar is in Messages?")
    assert eng.agent.notes.items == ["Omar is in Messages", "my sister is Priya"]
    assert run("please remember that Omar is in Messages") and run("hey, remember my sister is Priya")
    assert run("What do you remember?") and said[-1] == "Omar is in Messages; my sister is Priya"
    for other in ("remember this page", "remember to call Omar", "remember when we met?", "Remember that email from Omar?",
                  "remember that time in Paris", "can you remember what I said?", "Can you remember my sister's birthday?",
                  "could you remember who called"):
        assert not run(other), other
    assert run("remember that my password is hunter2") and "hunter2" not in str(eng.agent.notes.items) + said[-1]
    assert run("forget about Omar") and eng.agent.notes.items == ["my sister is Priya"]
    assert run("forget about the dentist") and said[-1] == "I had nothing saved about that."
    assert not run("Forget that, open Safari")


def test_forget_that_starts_over_and_keeps_the_notes(talk):
    eng, said, run = talk
    eng.agent.notes.add("Omar is in Messages")
    for words in ("forget that", "Forget it.", "forget about it", "forget about that", "start over"):
        eng.memory.remember("open Mail", "done", "", "")
        assert run(words) and said[-1] == "Okay, starting fresh." and eng.memory.text() is None, words
    assert eng.agent.notes.items == ["Omar is in Messages"]


def test_forget_that_also_drops_a_question_it_asked(talk):
    eng, said, _ = talk

    async def make_env(context, target="auto"): return FakeEnv(screen("App: Mail"))
    eng._env = make_env
    eng.memory.remember("text Omar", "ask_user", "", "Which Omar?")
    asyncio.run(eng._run("forget it", None, None, False))
    assert said == ["Okay, starting fresh."] and eng.llm.prompts == []


def read_ahead(tmp_path, selected, wait=0.0, request="reply to it"):
    """What was read early (and whether it was stopped) and the real prompt, for one spoken command."""
    eng, sent = engine(tmp_path, ["done\nsay: ok"])
    ahead, env = [], FakeEnv(screen("App: Mail", '[1] button "Reply"', els=[el(1, "button", "Reply")]))
    eng.llm.prefill_screen = lambda m, checkpoint_before=None, stop=None: ahead.append((m[-1]["content"], stop))

    async def make_env(context, target="auto"): return env
    async def selection():
        early.append(len(ahead) or eng.ahead is not None)
        await asyncio.sleep(wait)
        return selected
    early = []
    eng._env, env.read_selection = make_env, selection
    eng.agent.notes.add("Omar is in Messages")
    eng.memory.remember("open Mail", "done", "", "")

    async def go():
        await eng._ptt_down({})
        await asyncio.sleep(wait + 0.05)
        await eng._ptt_up({"text": request})
        await eng.task if eng.task else None
    asyncio.run(go())
    assert early == [True]                       # it didn't wait for the selected text
    return [(m.split(eng.llm.SENTINEL)[0], stop) for m, stop in ahead], eng.llm.prompts, sent


@pytest.mark.parametrize("selected, wait", [("", 0.0), ("some words", 0.1)])
def test_the_screen_read_ahead_is_how_the_real_prompt_starts(tmp_path, selected, wait):
    ahead, prompts, _ = read_ahead(tmp_path, selected, wait)
    assert len(ahead) == (2 if selected else 1)
    start, stop = ahead[-1]
    assert "Omar is in Messages" in start and "open Mail" in start and selected in start
    assert prompts[0].startswith(start) and prompts[0][len(start):].startswith("reply to it") and not stop.is_set()
    assert all(s.is_set() for _, s in ahead[:-1])       # the one without the selected text was stopped


def test_reading_ahead_stops_when_nothing_comes_of_it(tmp_path):
    for request in ("", "never mind", "scroll down"):
        ahead, prompts, _ = read_ahead(tmp_path, "", request=request)
        assert ahead[-1][1].is_set() and not prompts, request


@pytest.mark.parametrize("fails", [False, True])
def test_the_app_alone_gets_the_names_on_screen(tmp_path, caplog, fails):
    caplog.set_level("DEBUG")
    eng, sent = engine(tmp_path)
    got = []

    class App:
        async def send(self, m):
            got.append(m)
            if fails: raise OSError
    env = FakeEnv(screen("App: Messages", "Thandiwe Okoro, see you at 5", els=[el(1, "row", "Priyantha Devar")]))
    async def make_env(context, target="auto"): return env
    async def selection(): return ""
    eng._env, env.read_selection, eng.daemon = make_env, selection, App()
    eng.llm.prefill_screen = lambda *a, **k: None

    async def go():
        await eng._ptt_down({})
        return await eng.prefetch
    assert asyncio.run(go())[1] is env.tree     # the screen is there even if it couldn't be sent
    names = got[0]["names"]
    assert got[0]["type"] == "names" and {"Thandiwe Okoro", "Priyantha Devar", "leetcode"} <= set(names)
    assert not any("names" in e for e in sent) and "Thandiwe" not in caplog.text


def test_a_name_the_app_put_in_is_asked_about_and_not_saved(tmp_path, caplog, monkeypatch):
    caplog.set_level("DEBUG")
    monkeypatch.setattr(agent_module, "LOG_DIR", tmp_path)
    eng, sent = engine(tmp_path, ["done\nsay: ok"] * 2)
    env = FakeEnv(screen("App: Messages", '[1] button "Elena Marsh"', els=[el(1, "button", "Elena Marsh")]))
    async def make_env(context, target="auto"): return env
    async def selection(): return ""
    eng._env, env.read_selection, eng.llm.prefill_screen = make_env, selection, lambda *a, **k: None
    changed = {"text": "message Trelina hi", "changes": [["Trelina", "Elena"]]}

    async def go(**up):
        await eng._ptt_down({})
        await eng._ptt_up({"text": "message Elena hi", **up})
        await eng.task
        return [e for e in sent if e["type"] == "agent_done"][-1:], eng.memory.last

    _, last = asyncio.run(go(heard=changed))
    assert (last["request"], last["said"]) == ("message Trelina hi", "Did you mean Elena?") and not eng.llm.prompts
    logs = "".join(p.read_text() for p in tmp_path.glob("traces-*.jsonl"))
    assert "Trelina" in logs and "Elena" not in logs + caplog.text      # it's from the screen
    eng, sent = engine(tmp_path, ["done\nsay: ok"] * 2)                  # an older app, and one that sends nonsense
    eng._env, eng.llm.prefill_screen = make_env, lambda *a, **k: None
    for up in ({}, {"heard": None}, {"heard": {"text": "x", "changes": [["a"]]}}):
        assert asyncio.run(go(**up))[1]["request"] == "message Elena hi"


def test_nothing_said_or_shown_reaches_the_logs(tmp_path, caplog):
    caplog.set_level("DEBUG")
    eng, _ = engine(tmp_path, link=Link())
    eng.agent.notes.add("zebra note")

    class Env(FakeEnv):
        async def execute(self, a):
            raise RuntimeError("zebra on screen " * 20)

    shown = "zebra page"
    async def broken(*a, **k): raise RuntimeError(shown)
    async def make_env(context, target="auto"): return Env(screen("App: Mail"))
    eng.agent.run, eng._env = broken, make_env
    asyncio.run(eng._dictate("zebra words, no wait, zebra text"))
    asyncio.run(eng._run("open Safari", None, None, False))
    logs = "".join(p.read_text() for p in tmp_path.glob("traces-*.jsonl"))
    assert json.loads(logs)["status"] == "error" and "zebra" not in logs + caplog.text
    assert "agent failed: RuntimeError" in caplog.text and "instant command failed (open_app)" in caplog.text


def ran(tmp_path, request, tree=None, env_error=None, guard_error=False):
    """Everything one spoken or typed command sent, what it did, and whether the model was asked."""
    eng, sent = engine(tmp_path, ["done\nsay: ok"] * 4)
    env, said = FakeEnv(tree or screen("App: Mail")), []

    async def make_env(context, target="auto"):
        if env_error:
            raise env_error
        return env
    async def say(t): said.append(t)
    def crash(*a): raise ValueError("broken rule")
    eng._env, eng._say = make_env, say
    if guard_error:
        eng.agent.guard._check = crash
    asyncio.run(eng._run(request, None, None, False))
    assert {"type": "state", "state": "idle"} in sent
    return env.done, len(eng.llm.prompts), said, sent


def test_an_instant_quit_is_checked_like_the_agents(tmp_path):
    tree = screen("App: Brave Browser")
    tree.apps = ["Brave Browser", "Google Chrome", "Notes"]
    done, asked, _, _ = ran(tmp_path, "quit Notes", tree)
    assert [a["tool"] for a in done] == ["quit_app"] and not asked

    def other(self, action, tree): return "confirm", "quit it"
    with pytest.MonkeyPatch.context() as m:
        m.setattr(Agent, "_other_app", other)
        done, asked, _, _ = ran(tmp_path, "quit Notes", tree)
    assert not done and asked


def test_a_broken_safety_check_stops_the_action_and_the_command_still_ends(tmp_path):
    done, asked, _, _ = ran(tmp_path, "open Notes", guard_error=True)
    assert not done and asked


@pytest.mark.parametrize("words", ["Never mind.", "stop", "Cancel", "Alright, never mind.", "No, never mind",
                                   "actually never mind", "Cancel that.", "stop it"])
def test_nothing_to_stop_ends_quietly(tmp_path, words):
    done, asked, said, sent = ran(tmp_path, words)
    assert not done and not asked and not said and {e["type"] for e in sent} == {"state"}


def test_never_mind_drops_the_question_it_asked_but_cancel_may_answer_it(tmp_path):
    for words, asked in (("never mind", 0), ("no, never mind", 0), ("cancel that", 0), ("cancel", 1)):
        eng, _ = engine(tmp_path, ["done\nsay: ok"])
        async def make_env(context, target="auto"): return FakeEnv(screen("App: Clock"))
        eng._env, eng.llm.yes = make_env, lambda m, **k: 0.0
        eng.memory.remember("the timer", "ask_user", "", "Cancel or pause it?")
        asyncio.run(eng._run(words, None, None, False))
        assert len(eng.llm.prompts) == asked and eng.memory.last["status"] != "ask_user", words


def test_an_old_extension_is_mentioned_once(tmp_path):
    from types import SimpleNamespace
    from voxdom.browser.extension import VERSION, ExtensionBrowser
    brave = lambda v: ExtensionBrowser(SimpleNamespace(on=lambda *a: None), "Brave", v)
    old = lambda v: brave(v).outdated
    assert old("") and old("0.1.0") and not old(VERSION) and not old("0.10.0")
    eng, _ = engine(tmp_path)
    said = []
    async def say(t): said.append(t)
    async def go(status):
        eng.memory.remember("x", status, "", "")
        await eng._mention_old_extension()
    eng._say, eng.extensions = say, SimpleNamespace(browsers=[brave(VERSION)], too_old="")
    asyncio.run(go("done"))
    eng.extensions.browsers.append(brave(""))
    asyncio.run(go("ask_user"))                  # not on top of a question
    assert said == []
    asyncio.run(go("done"))
    asyncio.run(go("done"))
    assert len(said) == 1 and "brave://extensions" in said[0]
    # One that can't connect at all: also after a command that failed, which may be why.
    said.clear()
    eng.told_old, eng.extensions = False, SimpleNamespace(browsers=[], too_old="Brave")
    asyncio.run(go("ask_user"))
    assert said == []
    asyncio.run(go("stuck"))
    asyncio.run(go("done"))
    assert len(said) == 1 and "no longer works" in said[0] and "brave://extensions" in said[0]


def test_the_extensions_version_is_the_one_expected():
    from pathlib import Path
    from voxdom.browser.extension import VERSION
    assert json.loads((Path(__file__).parents[2] / "extension/manifest.json").read_text())["version"] == VERSION


def test_a_timeout_is_said_in_words(tmp_path):
    _, _, said, sent = ran(tmp_path, "open Notes", env_error=asyncio.TimeoutError())
    assert said == ["Sorry, I can't see the screen."] and sent[0]["message"] == "I can't see the screen"
