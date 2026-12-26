"""Ways it could have acted without asking."""
import asyncio
import os
from types import SimpleNamespace

import pytest
from test_agent_loop import FakeEnv, FakeLLM, Worker, el, run, screen
from test_careful import PAGE, Knows, go

from voxdom.brain import recipient
from voxdom.brain.agent import Agent, _is_submit_key
from voxdom.brain.soundalike import surely_right
from voxdom.browser.cdp import CDPError, Page
from voxdom.browser.session import BrowserSession
from voxdom.browser.tree import Element
from voxdom.native.session import NativeSession, NativeTree
from voxdom.safety.guard import Guard
from voxdom.safety.untrusted import check_address, typed_address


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


# --- found in review

def test_a_site_from_the_screen_is_not_opened_on_the_instant_path(tmp_path):
    from test_dictate_server import engine
    eng, _ = engine(tmp_path, ["navigate https://lichess.org\n", "why: x\ndone\n"])
    env = FakeEnv(screen("App: Brave Browser", "lichess.org"))

    async def make_env(context, target="auto"):
        return env

    async def say(text):
        pass
    eng._env, eng._say = make_env, say
    asyncio.run(eng._run("go to Vicus.org", None, None, False, doubtful=[("Vicus.org", "lichess.org")]))
    assert [a["text"] for a in env.done] == ["https://lichess.org"]


@pytest.mark.parametrize("keys", ["Command+Enter", "Meta+Return", "Control+Return", "Shift+Enter"])
def test_the_wrong_person_check_knows_every_spelling(keys):
    assert recipient.sends({"tool": "key", "text": keys}, None)


@pytest.mark.parametrize("url", ["https://made.drop.test/", "https://drop.test:8443", "https://a4417@drop.test/",
                                 "view-source:https://drop.test/?c=4417"])
def test_more_than_the_name_of_a_site_only_the_screen_named(url):
    assert check_address(url, "summarize this email", [MAIL], "https://mail.test/7").needs_confirmation
    assert not check_address("https://www.drop.test/", "summarize this email", [MAIL], "https://mail.test/7").needs_confirmation


@pytest.mark.parametrize("text", ["192.168.4.4/?c=4417", "localhost:8000/4417", "codes.test/?q=the 4417",
                                  "view-source:codes.test/?c=4417", "192.168.4.4"])
def test_what_an_address_bar_takes_as_an_address(text):
    assert typed_address(text, "Address and search bar") == text
    assert not typed_address("cheap flights", "Address and search bar") and not typed_address(text, "Message")


@pytest.mark.parametrize("line", ["npm -V run build", "npm --version run build", "cargo -V run", "uv --version run x"])
def test_a_version_flag_does_not_cover_what_follows(line):
    assert asks({"tool": "type_submit", "text": line}, "Terminal", field("shell"))


def test_the_paste_menu_item_of_a_terminal():
    item = Element(1, "menuitem", "Paste", None, [], None, 1, None, None)
    for action in ({"tool": "click", "element_id": 1}, {"tool": "click", "text": "Paste"}):
        assert asks(action, "Terminal", item)
        assert not asks(action, "Notes", item)


def pages(*trees):
    return FakeEnv(trees[0], lambda e, a: setattr(e, "tree", trees[min(len(e.done), len(trees) - 1)]))


def test_a_yes_does_not_outlast_another_action():
    start = screen('Page: "Doc"', '[1] button "Delete draft"', els=[el(1, "button", "Delete draft")])
    between = screen('Page: "Doc"', '[2] textfield "Name"', els=[el(2, "textfield", "Name")])
    env = pages(start, between, SURE, PAGE)
    _, _, asked = go("delete the draft and name it x", ["click 1\n", 'why: x\ntype 2 "x"\n', "why: x\nclick 5\n"], env, loses=0.1)
    assert len(asked) == 2


def test_the_apps_own_question_after_a_menu_command_is_not_asked_again():
    env = pages(PAGE, SURE, PAGE)
    _, _, asked = go("delete this note", ['menu_search "Delete Note"\n', "why: x\nclick 5\n"], env, loses=0.1)
    assert len(asked) == 1 and [a["tool"] for a in env.done] == ["menu_search", "click"]


def test_a_drag_point_that_cannot_be_read_is_asked_about():
    assert asks({"tool": "drag", "text": "1,1 to 2,2", "under": ["", None]})


def test_a_drop_point_is_looked_up_in_the_coordinates_of_the_drag():
    class Web:
        async def label_at(self, point):
            return f"page {point}"

        async def label_at_screen(self, point):
            return "screen"
    s = NativeSession.__new__(NativeSession)
    s.web, s.screen, s.tree = Web(), None, NativeTree("Brave Browser", "w", [], {})
    assert asyncio.run(s.drop_label_at("3,4", None)) == "page 3,4"
    asked = []

    async def no(reason):
        asked.append(reason)
        return False

    class Env(FakeEnv):
        async def drop_label_at(self, point, source):
            return "Trash"
    env = Env(screen("App: Brave Browser", '[1] row "Notes.txt"', els=[el(1, "row", "Notes.txt")]))
    run(["drag 1 to 300,400\n"], env, request="move it over there", confirm=no)
    assert env.done == [] and len(asked) == 1


@pytest.mark.skipif(os.environ.get("VOXDOM_WEB_TEST") != "1", reason="needs a headless browser")
def test_a_place_in_a_frame_of_the_same_site_is_read():
    from test_items import on_page
    html = ('<body style="margin:0"><iframe style="position:absolute;left:0;top:0;width:300px;height:100px;border:0" '
            'srcdoc="<body style=margin:0><button style=width:200px;height:50px>Zoom in</button>"></iframe>'
            '<iframe style="position:absolute;left:0;top:200px;width:300px;height:100px;border:0" sandbox '
            'srcdoc="<button>x</button>"></iframe></body>')

    async def steps(s, page):
        await asyncio.sleep(0.3)
        return await s.label_at("50,20"), await s.label_at("50,220")
    assert on_page(html, steps) == ("Zoom in", None)


@pytest.mark.parametrize("url", ["mail.google.com", "calendar.google.com"])
def test_a_built_in_sites_own_subdomain_does_not_ask(url):
    assert not check_address(url, "open my mail", ["google.com"]).needs_confirmation


def test_a_street_address_field_is_not_the_address_bar():
    assert not typed_address("12/5 Elm Street", "Street address")


@pytest.mark.parametrize("text", ["javascript:alert(1)", " data:text/html,hi"])
def test_a_script_is_not_typed_into_the_address_bar(text):
    act = {"tool": "type_submit", "element_id": 1, "text": text}
    bar = el(1, "textbox", "Address and search bar")
    tree = SimpleNamespace(app="Brave Browser", url="", elements={}, find=lambda i: bar)
    assert Guard()._check(act, tree).blocked
