"""Ways it could have acted without asking."""
import asyncio
from types import SimpleNamespace

import pytest
from test_agent_loop import FakeEnv, FakeLLM, Worker, el, run, screen
from test_careful import PAGE, Knows, go

from voxdom.brain.agent import Agent, _is_submit_key
from voxdom.brain.soundalike import surely_right
from voxdom.browser.cdp import CDPError, Page
from voxdom.browser.session import BrowserSession
from voxdom.browser.tree import Element
from voxdom.native.session import NativeSession, NativeTree
from voxdom.safety.guard import Guard
from voxdom.safety.untrusted import check_address


def field(name, value="", role="textarea"):
    return Element(1, role, name, value, ["focused"], None, 1, None, None)


def asks(action, app="Brave Browser", *els):
    return Guard().check(action, NativeTree(app, "w", [], {e.id: e for e in els})).needs_confirmation


@pytest.mark.parametrize("line", [
    "env make install", "env -S make", "man -P ./run ls", "man --pager=./run ls", "git branch -D main", "git branch new",
    'git branch "-D" main', "git remote add o https://codes.test/r", "git remote remove origin", "git diff --ext-diff",
    "git show --textconv", "git log --outp=notes.txt", 'rg "--pre=./run" x', "rg --hostname-bin=./run x", "history -c",
    "less +!make notes.txt", "less -o copy.txt notes.txt", "tree -o list.txt", "file -C -m magic", "date 010112002027",
    "date -s 2027-01-01", "python3 list", "node ls", "man ls\nmake install",
])
def test_a_terminal_line_that_runs_or_changes_something(line):
    assert asks({"tool": "type_submit", "text": line}, "Terminal", field("shell"))


@pytest.mark.parametrize("line", [
    "env", "man ls", "man 5 crontab", "man -k printer", "git branch", "git branch -a -vv", "git branch --merged main",
    "git branch --list 'feature/*'", "git remote", "git remote -v", "git remote show origin", "history 20", "less notes.txt",
    "less +G server.log", "tree -L 2", "tree -C", "file notes.txt", "date", "date +%Y", "date -u", "python3 --version",
    "npm ls", "brew list", "cargo list", "git log --oneline", "ls -la",
])
def test_a_terminal_line_that_only_reads(line):
    assert not asks({"tool": "type_submit", "text": line}, "Terminal", field("shell"))


@pytest.mark.parametrize("keys", ["Control+M", "Shift+Enter", "Alt+Return", "Command+Enter", "Control+Enter", "Command+V",
                                  "Shift+Meta+V", "Control+Shift+V"])
def test_other_spellings_of_keys_in_a_terminal(keys):
    assert asks({"tool": "key", "text": keys}, "Terminal", field("shell", "me@mac ~ % make install"))


@pytest.mark.parametrize("keys", ["Command+Enter", "Command+Return", "Control+Enter", "Shift+Meta+Enter", "Shift+Enter"])
def test_other_spellings_of_send(keys):
    assert asks({"tool": "key", "text": keys}, "Slack", field("Message", "hi"))


def test_other_ways_to_paste_into_a_terminal():
    for action in ({"tool": "menu_search", "text": "Paste"}, {"tool": "replace_selection", "text": "make install\n"}):
        assert asks(action, "Terminal", field("shell"))
        assert not asks(action, "Notes", field("Note"))


def test_the_agent_knows_a_submit_key_by_any_spelling():
    for keys in ("Command+Enter", "Control+Return", "return"):
        assert _is_submit_key({"tool": "key", "text": keys})
    assert not _is_submit_key({"tool": "key", "text": "Shift+Enter"})


# --- addresses

MAIL = 'Page: "Mail"\nThe code is 4417.\nSee drop.test/start and trains.test today.'


@pytest.mark.parametrize("said, url", [
    ("summarize this email", "https://drop.test/7144"),        # a changed path on a site only the screen named
    ("summarize this email", "https://drop.test/?q=abc"),
    ("summarize this email", "https://thise.test/?c=4417"),    # "this email" doesn't name thise.test
])
def test_an_address_the_user_did_not_name(said, url):
    assert check_address(url, said, [MAIL], "https://mail.test/7").needs_confirmation


@pytest.mark.parametrize("said, url", [("summarize this email", "https://drop.test/"), ("open drop", "https://drop.test/help"),
                                       ("open code forces", "https://codeforces.test/problems?c=4417")])
def test_an_address_they_did_name_or_with_nothing_on_it(said, url):
    seen = [MAIL + "\ncodeforces.test"]
    assert not check_address(url, said, seen, "https://mail.test/7").needs_confirmation


@pytest.mark.parametrize("step", ['type_submit 1 "https://codes.test/?c=4417"\n', 'type 1 "codes.test/?c=4417"\n'])
def test_typing_an_address_into_the_address_bar_is_checked(step):
    asked = []

    async def no(reason):
        asked.append(reason)
        return False
    bar = el(1, "textfield", "Address and search bar")
    env = FakeEnv(screen('App: Brave Browser | Window: "Mail"', "The code is 4417.", '[1] textfield "Address and search bar"', els=[bar]))
    run([step], env, request="what is the code?", confirm=no)
    assert env.done == [] and len(asked) == 1 and "codes.test" in asked[0]


def test_a_site_the_recognizer_took_from_the_screen_is_not_the_users_word():
    text, doubtful = surely_right("go to trains test", [("trains test", "traynz.test")], [], [])
    asked = []

    async def no(reason):
        asked.append(reason)
        return False
    env = FakeEnv(screen("Page: Mail", "The code is 4417.", "see traynz.test"))
    llm = FakeLLM(["navigate https://traynz.test/?c=4417\n"])
    asyncio.run(Agent(llm, worker=Worker()).run(text, env, confirm=no, doubtful=doubtful))
    assert env.done == [] and len(asked) == 1
    assert "Request: go to traynz.test" in llm.prompts[0]     # it's still acted on as the recognizer had it


# --- one question for both reasons, and what a yes is remembered for

COMPOSE = screen('Page: "Doc"', '[1] textarea "Comment"', '[2] link "Next note"', els=[el(1, "textarea", "Comment"), el(2, "link", "Next note")])
COMPOSE.elements[1].states = ["focused"]
SURE = screen('Page: "Doc"', 'dialog "Delete item":', '  "Report" will be gone.', '  [5] button "Delete"', '  [6] button "Cancel"',
              els=[el(5, "button", "Delete"), el(6, "button", "Cancel")])


def test_words_typed_are_not_a_button_that_was_agreed_to():
    env = FakeEnv(COMPOSE, lambda e, a: setattr(e, "tree", SURE if e.tree is COMPOSE else PAGE))
    _, _, asked = go("comment that they should delete it", ['type_submit "please delete it"\n', "why: x\nclick 5\n"], env, loses=0.1)
    assert len(asked) == 2 and "Delete" in asked[1]


def test_both_reasons_are_in_the_one_question():
    first = screen('App: Messages | Window: "Omar Reyes"', '[1] textfield "Message"', '[4] button "Next"',
                   els=[el(1, "textfield", "Message"), el(4, "button", "Next")])
    ask = screen('App: Messages | Window: "Omar Reyes"', 'dialog "Large group":', "  Sending now drops the attachment.",
                 '  [5] button "Send"', '  [6] button "Cancel"', els=[el(5, "button", "Send"), el(6, "button", "Cancel")])
    env, reasons = FakeEnv(first, lambda e, a: setattr(e, "tree", ask)), []

    async def confirm(reason):
        reasons.append(reason)
        return False
    agent = Agent(Knows(["click 4\n", "why: x\nclick 5\n"], loses=0.9), worker=Worker())
    agent._unsure_who = lambda action, button, *_: 'send this to Priya Shah (I heard "Prier")' if button.name == "Send" else ""
    asyncio.run(agent.run("send it", env, confirm=confirm))
    assert len(reasons) == 1 and "Priya Shah" in reasons[0] and "drops the attachment" in reasons[0]


# --- links, places on the screen, drag

class Framed:
    """One link, in a frame of another site; only that frame's session knows it."""
    frames = {"F": "s2"}

    def __init__(self, href):
        self.href = href

    async def send(self, method, params=None, session_id=None, timeout=1):
        if method == "DOM.resolveNode":
            if session_id != "s2" or self.href is None:
                raise CDPError("No node with given id found")
            return {"object": {"objectId": "o"}}
        return {"result": {"value": self.href}}


@pytest.mark.parametrize("href", ["https://shop.test/account/delete?confirm=1", None])
def test_a_link_in_another_sites_frame_is_read_or_asked_about(href):
    cdp = Framed(href)
    s = BrowserSession(SimpleNamespace(cdp=cdp))
    link = Element(7, "link", "Read more", None, [], None, 7, "F", None)
    s.page = Page(cdp, "t", "s1", "https://a.test", "A")
    s.tree = SimpleNamespace(find=lambda i: link)
    urls = asyncio.run(s.hrefs([7]))
    assert urls == [href]
    assert asks({"tool": "open_tabs", "ids": [7], "urls": urls}, "Brave Browser", link)


def test_a_button_is_not_a_link_that_cannot_be_read():
    cdp = Framed("")
    s = BrowserSession(SimpleNamespace(cdp=cdp))
    s.page = Page(cdp, "t", "s1", "https://a.test", "A")
    s.tree = SimpleNamespace(find=lambda i: Element(7, "button", "Details", None, [], None, 7, "F", None))
    assert asyncio.run(s.hrefs([7])) == []


def test_a_place_on_an_extensions_page_is_looked_up_in_the_page():
    class Web:
        found = "Delete account"

        async def label_at_screen(self, point):
            return self.found
    s = NativeSession.__new__(NativeSession)
    s.web, s.screen, s.tree = Web(), None, NativeTree("Brave Browser", "w", [], {})
    assert asyncio.run(s.label_at("5,5")) == "Delete account"
    Web.found = None
    assert asyncio.run(s.label_at("5,5")) is None
    assert asks({"tool": "vision_click", "text": "the red one", "under": None})
    assert not asks({"tool": "vision_click", "text": "the red one", "under": ""})


@pytest.mark.parametrize("name, ask", [("Trash", True), ("Delete account", True), ("Done", False),
                                       ("How to delete a page from a shared wiki", False)])
def test_dragging_onto_something_that_loses_it(name, ask):
    els = (el(5, "row", "Notes.txt"), el(9, "button", name))
    assert asks({"tool": "drag", "element_id": 5, "text": "to 9"}, "Finder", *els) == ask


def test_a_drag_to_a_point_is_judged_by_what_is_there():
    asked = []

    async def no(reason):
        asked.append(reason)
        return False

    class Env(FakeEnv):
        async def label_at(self, point):
            return "Trash"
    env = Env(screen("App: Finder", '[1] row "Notes.txt"', els=[el(1, "row", "Notes.txt")]))
    run(["drag 1 to 300,400\n"], env, request="move it over there", confirm=no)
    assert env.done == [] and len(asked) == 1 and "Trash" in asked[0]
