"""Names that speech recognition got wrong: which were meant, and when it asks instead of acting."""
import asyncio

import pytest

from test_agent_loop import FakeEnv, Worker, el, screen
from test_restraint import Careful
from voxdom.brain import prompt
from voxdom.brain.agent import Agent
from voxdom.brain.memory import Memory
from voxdom.brain.sites import SEARCH
from voxdom.brain.soundalike import expected, misheard, put_right, surely_right

APPS = ["App Store", "Brave Browser", "Calendar", "Discord", "Docker", "Finder", "Google Chrome", "Google Drive", "Kalshi", "Mail",
        "Notes", "Notion", "Obsidian", "Photos", "Slack", "Spotify", "System Settings", "Telegram", "Terminal", "Xcode"]
PEOPLE = ["Search", "Priyantha Devar", "Omar Reyes", "Grace Hopper", "Katherine Johnson", "Send", "All chats"]


def found(request, names=PEOPLE):
    return misheard(request, names, APPS, list(SEARCH))


@pytest.mark.parametrize("request_, name", [
    ("open the brief app", "Brave Browser"), ("can you open slag", "Slack"), ("switch to motion", "Notion"),
    ("open spot if i", "Spotify"), ("launch tell a gram", "Telegram"), ("open google crumb", None),
    ("go to get hub", "github"), ("open read it", "reddit"), ("search get hub for parsers", "github"),
])
def test_an_app_or_site_that_sounds_the_same(request_, name):
    m = found(request_)
    assert (m and m.name) == name
    assert m is None or m.sure and m.harmless


@pytest.mark.parametrize("request_, name", [
    ("message Pri Yanta hello", "Priyantha Devar"), ("text grays that I'm late", "Grace Hopper"),
    ("message Catherine hello", "Katherine Johnson"), ("tell Omer I'm late", "Omar Reyes"),
])
def test_a_person_on_screen_is_never_harmless(request_, name):
    m = found(request_)
    assert m.name == name and not m.harmless


@pytest.mark.parametrize("request_", ["text Dan yes", "text Dan hello", "text Dan yell", "text Alex under five"])
def test_a_short_form_is_not_misheard(request_):
    assert found(request_, ["Daniel Kim", "Alexander Moss"]) is None


def test_the_message_is_not_taken_for_part_of_the_name():
    assert found("text Preya yes", ["Priya Shah"]).heard == "Preya"


def test_what_was_heard_is_put_right_in_its_place():
    assert found("quit called she please").corrected("quit called she please") == "quit Kalshi please"
    assert found("text tex", ["Dex Moreno"]).corrected("text tex") == "text Dex Moreno"


def test_a_short_name_without_the_maker():
    m = found("open crone")
    assert m.name == "Google Chrome" and not m.sure   # so it asks


def test_a_name_on_screen_wins_but_is_not_surer_for_it():
    m = found("open gmail", ["Mail", "Notes"])
    assert m.name == "Mail" and not m.sure   # another app that isn't here


def test_quitting_the_wrong_app_is_not_harmless():
    assert not found("quit slag").harmless and not found("close disco").harmless


@pytest.mark.parametrize("request_", [
    "open the last email", "open settings", "open Slack", "switch to chrome", "open the terminal", "go to the desktop", "go to my inbox",
    "open drafts", "open the report", "go to the end", "start over", "start the timer", "close those", "close the ad", "switch to dark mode",
    "message Omar hello", "message Margaret hello", "text mom I'm on my way", "tell it hello", "tell me the time", "message him hi",
    "reply to this", "summarize this page", "why did you open break", "I like slag",
])
def test_ordinary_requests_get_no_suggestion(request_):
    assert found(request_) is None


def test_names_inside_longer_texts_on_screen():
    rows = ["Priyantha Devar, are you coming to the lab at five, 3:41 PM", "Omar Reyes, thanks, 2:10 PM"]
    assert found("message Priyanta hello", rows).name == "Priyantha Devar"


# --- in a whole command

DOCK = screen("App: Desk", '[1] button "Slack"', '[2] button "Notes"', els=[el(1, "button", "Slack"), el(2, "button", "Notes")])
CHATS = screen("App: Messages", '[1] button "Priya Shah"', '[2] button "Omar Reyes"',
               els=[el(1, "button", "Priya Shah"), el(2, "button", "Omar Reyes")])


@pytest.fixture(autouse=True)
def _apps(monkeypatch):
    monkeypatch.setattr(prompt, "APPS", APPS)


class Asked(Careful):
    """`meant`: how likely it says the doubtful name was meant."""
    meant, checks = 0.0, 0

    def yes(self, messages, checkpoint_before=None):
        if "Speech recognition often" in messages[-1]["content"]:
            self.checks += 1
            return self.meant
        return super().yes(messages, checkpoint_before)


def say(request, outputs, env, memory=None, meant=0.0, **judged):
    llm = Asked(outputs, **judged)
    llm.meant = meant
    res = asyncio.run(Agent(llm, worker=Worker()).run(request, env, memory=memory and memory.text()))
    if memory is not None:
        memory.remember(request, res.status, res.did, res.speech)
    return res, llm


def test_a_clear_match_is_opened_without_asking():
    env = FakeEnv(DOCK)
    res, llm = say("open slag", ['open_app "Slack"\nsay: Opening Slack.\n'], env, enough=[1.0], meant=0.9)
    assert "Request: open Slack" in llm.prompts[0]
    assert res.status == "done" and [a["text"] for a in env.done] == ["Slack"]
    _, llm = say("open read it", ["answer: x\n"], FakeEnv(DOCK))   # the very same sound needs no check
    assert "Request: open reddit" in llm.prompts[0] and llm.checks == 0


def test_a_name_that_sounds_right_still_has_to_make_sense():
    """"Open Vercel" sounds like Visual Studio Code, which is only one of the apps here."""
    _, llm = say("open slag", ["answer: x\n"], FakeEnv(DOCK), meant=0.1)
    assert "Request: open slag" in llm.prompts[0]
    res, llm = say("open slag", [], FakeEnv(DOCK), meant=0.3)
    assert res.speech == "Did you mean Slack?" and not llm.prompts


def test_a_doubtful_app_is_asked_about_only_if_the_request_makes_no_sense():
    res, llm = say("go back to break", [], FakeEnv(DOCK), meant=0.9)
    assert (res.status, res.speech) == ("ask_user", "Did you mean Brave Browser?") and not llm.prompts
    _, llm = say("go back to break", ["answer: Enjoy it.\n"], FakeEnv(DOCK), meant=0.1)
    assert "Request: go back to break" in llm.prompts[0]


def test_a_message_waits_for_the_yes():
    env, memory = FakeEnv(CHATS), Memory()
    res, llm = say("message Prayer hello", [], env, memory)
    assert (res.status, res.speech) == ("ask_user", "Did you mean Priya Shah?") and not env.done and not llm.prompts
    _, llm = say("yes please", ["click 1\n", "why: x\ndone\n"], env, memory)
    assert "Request: message Priya Shah hello" in llm.prompts[0] and env.done[0]["element_id"] == 1


def test_after_the_yes_the_message_is_for_the_name_that_was_meant():
    env, memory = FakeEnv(CHATS), Memory()
    say("message Prayer hello", [], env, memory)
    llm = Asked(["click 1\n", "why: x\ndone\n"])
    agent = Agent(llm, worker=Worker())
    asyncio.run(agent.run("yes", env, memory=memory.text()))
    assert agent._recipients == ["Priya Shah"]


def test_after_a_no_nothing_is_done_and_the_same_is_not_asked_again():
    env, memory = FakeEnv(CHATS), Memory()
    say("message Prayer hello", [], env, memory)
    res, llm = say("no", [], env, memory)
    assert res.status == "answer" and not env.done and not llm.prompts
    res, llm = say("message Prayer hello", ["ask_user: Who is Prayer?\n", "why: x\nask_user: Who is Prayer?\n"], env, memory)
    assert res.speech == "Who is Prayer?"


def test_another_name_instead_of_yes_goes_to_the_model():
    env, memory = FakeEnv(CHATS), Memory()
    say("message Prayer hello", [], env, memory)
    _, llm = say("no, Omar", ["click 2\n", "why: x\ndone\n"], env, memory)
    assert "Request: no, Omar" in llm.prompts[0] and env.done[0]["element_id"] == 2


def test_a_scrap_gets_a_short_reply_and_nothing_else():
    env = FakeEnv(DOCK)
    res, llm = say("so then he was", ["click 1\n"], env, kind=prompt.SCRAP, sure=0.95)
    assert res.status == "answer" and "didn't catch" in res.speech and not env.done and not llm.prompts
    # Less sure of it: the model writes the reply, as before.
    _, llm = say("so then he was", ["click 1\n", "answer: What would you like?\n"], env, kind=prompt.SCRAP, sure=0.7)
    assert len(llm.prompts) == 1 and not env.done


def test_the_recognizer_is_told_the_names_on_screen_apps_and_sites():
    names = expected(["Priyantha Devar, see you at 5, 3:41 PM", "search messages", "Pages on lichess.org", "Slack"], ["Slack", "Notion"], ["arxiv"])
    assert names == ["Slack", "Notion", "arxiv", "Priyantha Devar", "PM", "Pages", "lichess.org"]
    assert len(expected([f"Person Number{i}" for i in range(2000)])) == 500


# --- names the recognizer itself put right (Favoured in the app)

@pytest.mark.parametrize("heard, changes, request_, doubtful", [
    ("open Code Forces", [("Code Forces", "Codeforces")], "open Codeforces", []),                    # the same letters
    ("open Obsidien", [("Obsidien", "Obsidian")], "open Obsidian", []),                              # an app
    ("go to Vicus.org", [("Vicus.org", "lichess.org")], "go to Vicus.org", [("Vicus.org", "lichess.org")]),   # a site from the screen
    ("go to lichess . org", [("lichess . org", "lichess.org")], "go to lichess.org", []),            # a site, said as such
    ("message Alena hi", [("Alena", "Elena")], "message Alena hi", [("Alena", "Elena")]),            # maybe someone else
    ("in Obsidien ask Alena", [("Obsidien", "Obsidian"), ("Alena", "Elena")], "in Obsidian ask Alena", [("Alena", "Elena")]),
])
def test_only_a_name_that_may_be_someone_else_is_in_doubt(heard, changes, request_, doubtful):
    assert surely_right(heard, changes, APPS, list(SEARCH)) == (request_, doubtful)


def test_changes_are_made_where_they_were_heard():
    assert put_right("tell Ana that Ana is late", [("Ana", "Anna")]) == "tell Anna that Ana is late"


PEOPLE_HERE = screen("App: Messages", '[1] button "Elena Marsh"', '[2] button "Omar Reyes"',
                     els=[el(1, "button", "Elena Marsh"), el(2, "button", "Omar Reyes")])


class Talk:
    """Several requests in a row to one agent, as in the app."""

    def __init__(self, env):
        self.env, self.memory, self.asked = env, Memory(), []
        self.agent = Agent(None, worker=Worker())

    def say(self, request, outputs=(), doubtful=()):
        async def confirm(reason):
            self.asked.append(reason)
            return True
        self.agent.llm = llm = Asked(list(outputs))
        res = asyncio.run(self.agent.run(request, self.env, memory=self.memory.text(), confirm=confirm, doubtful=doubtful))
        self.memory.remember(request, res.status, res.did, res.speech)
        return res, llm


@pytest.mark.parametrize("request_", ["message Trelina hello", "open Messages and send hello to Trelina", "call Trelina", "tell Trelina I'm late"])
def test_a_message_to_a_corrected_name_waits_for_the_yes(request_):
    t = Talk(FakeEnv(PEOPLE_HERE))
    res, llm = t.say(request_, doubtful=[("Trelina", "Elena")])   # sounds too different for misheard()
    assert (res.status, res.speech) == ("ask_user", "Did you mean Elena?") and not t.env.done and not llm.prompts
    _, llm = t.say("yes", ["click 1\n", "why: x\ndone\n"])
    assert f"Request: {request_.replace('Trelina', 'Elena')}" in llm.prompts[0] and t.env.done[0]["element_id"] == 1


def test_a_wrong_correction_is_answered_with_the_right_name():
    t = Talk(FakeEnv(PEOPLE_HERE))
    t.say("message Trelina hello", doubtful=[("Trelina", "Elena")])
    _, llm = t.say("no, Omar", ["click 2\n", "why: x\ndone\n"])
    assert "Request: no, Omar" in llm.prompts[0] and t.env.done[0]["element_id"] == 2
    t = Talk(FakeEnv(PEOPLE_HERE))
    t.say("message Trelina hello", doubtful=[("Trelina", "Elena")])
    assert t.say("no")[0].status == "answer"
    _, llm = t.say("message Trelina hello", ["ask_user: Who?\n", "why: x\nask_user: Who?\n"], doubtful=[("Trelina", "Elena")])
    assert "Request: message Trelina hello" in llm.prompts[0] and "Elena" not in llm.prompts[0].split("Request:")[1]


def test_a_name_put_right_in_part_is_still_asked_about():
    t = Talk(FakeEnv(screen("App: Phone", '[1] button "Radhika Subramaniam"', els=[el(1, "button", "Radhika Subramaniam")])))
    res, _ = t.say("Call Ratic a sub Romanium.", doubtful=[("sub Romanium", "Subramaniam")])
    assert res.speech == "Did you mean Radhika Subramaniam?"


def test_two_names_are_one_question():
    t = Talk(FakeEnv(PEOPLE_HERE))
    res, _ = t.say("message Trelina and Omer hi", doubtful=[("Trelina", "Elena"), ("Omer", "Omar")])
    assert res.speech == "Did you mean Elena and Omar?"
    _, llm = t.say("yes", ["click 1\n", "why: x\ndone\n"])
    assert "Request: message Elena and Omar hi" in llm.prompts[0]


@pytest.mark.parametrize("request_, doubtful, asked", [
    ("switch to the Codifors tab", [("Codifors", "Codeforces")], "switch to the Codeforces tab"),
    ("find the last message from Trelina", [("Trelina", "Elena")], "find the last message from Elena"),
    ("open my chat with Trelina", [("Trelina", "Elena")], "open my chat with Elena"),
])
def test_anything_but_a_message_goes_on_and_the_model_knows_what_was_heard(request_, doubtful, asked):
    t = Talk(FakeEnv(PEOPLE_HERE))
    _, llm = t.say(request_, ["click 1\n", "why: x\ndone\n"], doubtful)
    assert f"Request: {asked}" in llm.prompts[0] and not t.asked
    assert f'heard "{doubtful[0][0]}", which sounds like "{doubtful[0][1]}"' in llm.prompts[0]


def chat_with(who, field):
    return screen(f'App: Pigeon | Window: "{who}"', f'[1] textbox "{field}"', els=[el(1, "textbox", field)])


@pytest.mark.parametrize("field, before", [("Say something", []),     # the safety check doesn't see that this sends
                                           ("Message", ['press Enter in "Message" (may send)'])])
def test_a_message_it_didnt_see_coming_names_who_it_goes_to(field, before):
    said, does = "open a chat with Trelina and say hi", ['type_submit 1 "hi"\n', "why: x\ndone\n"]
    t = Talk(FakeEnv(chat_with("Elena Marsh", field)))
    t.say(said, does, [("Trelina", "Elena")])
    assert t.asked == ['send this to Elena (I heard "Trelina")'] and len(t.env.done) == 1
    t = Talk(FakeEnv(chat_with("Elena Marsh", field)))
    t.say(said.replace("Trelina", "Elena"), does)    # heard right: as before
    assert t.asked == before and len(t.env.done) == 1
