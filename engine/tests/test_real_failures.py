"""Replays of real voice commands that went wrong (traces of 2026-12-18 and -20)."""
import asyncio

from test_agent_loop import FakeEnv, FakeLLM, el, run, yes

from voxdom.brain.agent import Agent
from voxdom.brain.soundalike import sounds_like
from voxdom.browser.tree import Element, TreeSnapshot
from voxdom.native.session import BrowserWindow, NativeResult, NativeSession, NativeTree


def app(name, *lines, els=(), apps=()):
    return NativeTree(name, "w", [f'App: {name} | Window: "w"', *lines], {e.id: e for e in els}, apps=list(apps))


def field(i, role, name, value=None, states=()):
    return Element(i, role, name, value, list(states), None, i, None, [0, 20 * i, 10, 10])


RUNNING = ["Brave Browser", "Google Chrome", "Messages", "Microsoft Excel", "Microsoft Word", "WhatsApp"]


def quit_(request, target, front="Brave Browser"):
    a = Agent.__new__(Agent)
    a._request = a._request_words = request
    return a._other_app({"tool": "quit_app", "text": target}, app(front, apps=RUNNING))


def test_quitting_an_app_the_user_didnt_name():
    kind, why = quit_("Okay, interesting. Can you quit Chrome for me?", "Brave Browser")
    assert kind == "error" and "Google Chrome" in why
    assert quit_("quit chrome", "Google Chrome") is None
    assert quit_("quit chrome", "Chrome") is None
    assert quit_("quit chrome", None)[0] == "error"                    # no name = the app in front
    assert quit_("close microsoft word", "Microsoft Excel")[0] == "error"
    assert quit_("quit what's app", "WhatsApp") is None
    assert quit_("close this", None) == ("confirm", "quit Brave Browser")


def messages(value):
    return app("Messages", '[4] button (no label)', '[5] textarea "Message"',
               els=[el(4, "button", ""), field(5, "textarea", "Message", value)])


def test_a_button_that_doesnt_send_is_not_taken_for_sending():
    # "Go to iMessages and then message Omar hello": clicked the emoji button, said "Sent".
    def act(env, a):
        if a["tool"] == "type":
            env.tree = messages("Hello there")
        elif a["tool"] == "key":
            env.tree = app("Messages", "Hello there", '[5] textarea "Message"', els=[field(5, "textarea", "Message", "")])
    env = FakeEnv(messages(""), act)
    res, llm = run(['type 5 "Hello there"\n', "why: x\nclick 4\n", "why: x\nclick 4\n", "why: x\nkey Enter\n",
                    'why: x\ntype 5 "Hello there"\n', "why: x\ndone\n"], env, request="message Omar hello there", confirm=yes)
    assert "[4] has no label" in llm.prompts[2] and [a["tool"] for a in env.done] == ["type", "click", "key"]
    assert 'the typed text is still in the textarea "Message"' in llm.prompts[3]
    assert "not sent again" in llm.prompts[5] and res.status == "done"     # it did go out, once


def test_done_is_held_once_when_enter_didnt_send():
    env = FakeEnv(messages(""), lambda e, a: setattr(e, "tree", messages("Hello there")))
    res, llm = run(['type 5 "Hello there"\nkey Enter\n', "why: x\ndone\nsay: Sent it.\n", "why: x\ndone\nsay: Left as a draft.\n"],
                   env, request="message Omar hello there", confirm=yes)
    assert "not accepted" in llm.prompts[2] and res.speech == "Left as a draft."


def test_filling_a_form_isnt_held():
    def act(env, a):
        env.tree = app("X", els=[field(1, "textbox", "Name", "Ada Lovelace"), field(2, "checkbox", "News", None, ["checked"])])
    env = FakeEnv(app("X", els=[field(1, "textbox", "Name"), field(2, "checkbox", "News")]), act)
    res, llm = run(['type 1 "Ada Lovelace"\n', "why: x\nclick 2\n", "why: x\ndone\n"], env, request="fill in Ada Lovelace, tick news")
    assert res.status == "done" and len(llm.prompts) == 3 and "still in" not in llm.prompts[2]


def test_done_is_checked_against_the_screen_before_it_is_said(monkeypatch):
    # "Can you play this game for me?" -> one click, then "The game is playing itself automatically."
    answers, said = [0.02], []
    monkeypatch.setattr(FakeLLM, "yes", lambda self, m, checkpoint_before=None: answers.pop(0), raising=False)
    env = FakeEnv(app("Chess", "0:57", els=[el(3, "button", "Resign")]))
    res, llm = run(['find "board"\n', "why: x\nscroll down\n", "why: x\ndone\nsay: It plays itself.\n",
                    "why: x\ndone\nsay: I made one move.\n"], env, emit=said.append)
    assert "not accepted: the screen doesn't show" in llm.prompts[3] and answers == []   # asked once
    assert "".join(e["text"] for e in said if e["type"] == "speech_delta") == "I made one move."
    assert res.speech == "I made one move."


class NotFound(FakeEnv):
    async def execute(self, a):
        self.done.append(dict(a))
        return NativeResult(a["tool"] != "find", '"Priya" is not in this window')


def test_searches_before_asking():
    said = []
    env = NotFound(app("Messages", '[1] searchfield "Search"', els=[field(1, "searchfield", "Search")]))
    res, llm = run(['find "Priya"\n', "why: x\nask_user\nsay: Who is Priya?\n", 'why: x\ntype 1 "Priya"\n',
                    "why: x\nask_user\nsay: Which Priya?\n"], env, request="message Priya hi", emit=said.append)
    assert "[1] searchfield on this screen can search" in llm.prompts[2]
    spoken = "".join(e["text"] for e in said if e["type"] == "speech_delta")
    assert "Who is Priya" not in spoken and res.speech == "Which Priya?"


def test_done_after_nothing_worked_is_held():
    env = NotFound(app("Messages", "Omar"))
    res, llm = run(['find "Priya"\n', "why: x\ndone\nsay: Done.\n", "why: x\nask_user\nsay: I can't find Priya.\n"], env)
    assert "every step so far failed" in llm.prompts[2] and res.status == "ask_user"


def test_names_that_sound_the_same():
    names = ["Priyantha Devar", "Omar Reyes", "Music", "GitHub"]
    for heard in ("Priyanta", "Breanta", "Pri Yanta"):
        assert sounds_like(f"Can you message {heard} hello?", names) == [(heard, "Priyantha Devar")]
    assert sounds_like("open geethub", names) == [("geethub", "GitHub")]
    assert sounds_like("Can you message Omar hello and close all the tabs", names) == []   # English, or on screen
    assert sounds_like("message Priyantha", names) == []


class Link:
    def __init__(self):
        self.sent, self.fail = [], False

    async def request(self, kind, timeout=5.0, **kw):
        self.sent.append((kind, kw))
        if kind == "ax_snapshot":
            return {"app": "Brave Browser", "window": "Inbox", "pid": 9, "apps": RUNNING,
                    "lines": ['App: Brave Browser | Window: "Inbox"', '[1] tab "Inbox" (selected)', '  [2] tab "Intro to AI"',
                              "Focused: [1]"],
                    "elements": {str(i): {"id": i, "role": "tab", "name": n} for i, n in ((1, "Inbox"), (2, "Intro to AI"))}}
        return {"ok": True, "detail": "native"}


class Web:
    def __init__(self):
        self.done = []

    async def snapshot(self):
        return TreeSnapshot("https://x.com/", "Inbox", "t", ['Page: "Inbox" | x.com/', "Tabs: 1. Inbox", "cited in [1]", '[7] button "Reply"'],
                            {7: el(7, "button", "Reply")})

    async def execute(self, a):
        self.done.append(a)
        return NativeResult(a.get("text") != "Bookmark", "web")

    async def refresh_page(self): ...
    async def settle(self, kind): self.done.append({"tool": "settle"})
    async def screen_rect(self, e): return "page rect"


def test_the_browsers_own_window_is_part_of_the_screen():
    link, web = Link(), Web()
    s = NativeSession(link, pid=1, hub=object())
    async def front(): return web
    s._web_in_front = front

    async def go():
        t = await s.snapshot()
        assert isinstance(t, BrowserWindow) and t.front_app == "Brave Browser"
        assert '  [9] tab "Intro to AI"' in t.lines and "Focused: [8]" in t.lines
        assert "cited in [1]" in t.lines and not any(ln.startswith("Tabs:") for ln in t.lines)
        assert link.sent[-1][1]["skip_url"] == "https://x.com/"
        r = await s.execute({"tool": "click", "element_id": 9, "text": None})          # a tab
        assert r.detail == "native" and link.sent[-1][1]["action"]["element_id"] == 2
        assert await s.screen_rect(t.find(9)) is None and await s.screen_rect(t.find(7)) == "page rect"
        await s.settle()
        assert ("ax_settle" in [k for k, _ in link.sent]) and web.done[-1]["tool"] == "settle"
        await s.snapshot()
        assert (await s.execute({"tool": "click", "element_id": 7, "text": None})).detail == "web"
        assert link.sent[-1][0] == "action_begins"
        assert (await s.execute({"tool": "menu_search", "element_id": None, "text": "Bookmark"})).detail == "native"
    asyncio.run(go())


def test_a_page_alone_when_the_window_cant_be_read():
    link, web = Link(), Web()
    async def broken(kind, **kw): return {"error": "no permission"}
    link.request = broken
    s = NativeSession(link, pid=1, hub=object())
    async def front(): return web
    s._web_in_front = front
    assert isinstance(asyncio.run(s.snapshot()), TreeSnapshot)
