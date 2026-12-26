"""What a review found after several branches were merged together."""
import asyncio
import time
from types import SimpleNamespace

from test_agent_loop import FakeEnv, Worker, el, screen, yes
from test_loading import Asked as Loads, Slow
from test_misheard import Talk
from voxdom.brain.agent import Agent
from voxdom.browser import tree as T
from voxdom.browser.extension import ExtensionBrowser
from voxdom.browser.session import BrowserSession

CHAT = ('App: Pigeon | Window: "Elena Marsh"', '[1] textbox "Message"', '[2] button "Send"')
ELS = [el(1, "textbox", "Message"), el(2, "button", "Send")]


def test_after_a_yes_the_apps_own_question_is_not_asked_again_but_the_next_send_is():
    def act(env, a):
        if a.get("element_id") == 2:
            env.tree = screen(CHAT[0], 'dialog "Send?":', '  [3] button "Send now"', els=[el(3, "button", "Send now")])
        if a.get("element_id") == 3:   # on to another Elena
            env.tree = screen('App: Pigeon | Window: "Elena Wood"', '[4] textbox "Message"', '[5] button "Send message"',
                              els=[el(4, "textbox", "Message"), el(5, "button", "Send message")])
    t = Talk(FakeEnv(screen(*CHAT, els=ELS), act))
    t.say("open my chat with Trelina, press send, then send the other draft",
          ["click 2\n", "why: confirm it\nclick 3\n", "why: the other chat\nclick 5\n", "why: x\ndone\n", "why: x\ndone\n"],
          [("Trelina", "Elena")])
    assert [a["element_id"] for a in t.env.done] == [2, 3, 5]
    assert [q for q in t.asked if "Trelina" in q] == ['send this to Elena (I heard "Trelina")'] * 2


def test_what_was_heard_is_still_told_after_waiting_for_the_page():
    llm = Loads(["click 1\nsay: Opening it.\n", "why: x\ndone\nsay: Done.\n"])
    asyncio.run(Agent(llm, worker=Worker()).run("view the statement from Trelina", Slow(3), confirm=yes,
                                                doubtful=[("Trelina", "Elena")]))
    assert "March statement" in llm.prompts[0]
    assert 'heard "Trelina", which sounds like "Elena"' in llm.prompts[0]


class Page:
    """A page with one frame of another site, which never answers."""
    session_id, target_id, url, title = "tab", "t", "", ""

    def __init__(self):
        self.cdp, self.frames, self.tried = self, {"F": "s1"}, 0

    async def active_page(self): return self
    async def page_targets(self): return []
    async def evaluate(self, js): return None
    async def send(self, method, params=None): return {"node": {"frameId": "F"}}

    def within(self, frame_id):
        frame = Page()
        frame.frame_id = frame_id
        return frame


def test_a_frame_that_did_not_answer_is_waited_for_briefly_and_comes_back(monkeypatch):
    page, inner = Page(), []

    async def fetch(p):
        if p is not page:
            page.tried += 1
            if page.tried < 3:   # loading: no answer yet
                await asyncio.sleep(60)
            return {"snapshot": {"strings": []}, "metrics": {"layoutViewport": {}}, "frames": {"F": []}}
        snap = {"strings": ["IFRAME"], "documents": [{"nodes": {"nodeName": [0], "backendNodeId": [7], "attributes": [[]]},
                                                      "layout": {"nodeIndex": [0], "bounds": [[0, 0, 500, 400]]}}]}
        return {"snapshot": snap, "metrics": {"layoutViewport": {"pageX": 0, "pageY": 0, "clientWidth": 800, "clientHeight": 600}}}

    def build(raw, target_id):
        inner.append(len(raw["inner"]))
        return T.TreeSnapshot("", "", target_id, ["Page"], {})

    monkeypatch.setattr(T, "_fetch_one", fetch)
    monkeypatch.setattr(T, "FRAME_WAIT_S", 1.5)
    monkeypatch.setattr(T, "build", build)

    async def reads():
        web, took = BrowserSession(page), []
        for _ in range(3):
            t0 = time.perf_counter()
            await web.snapshot()
            took.append(time.perf_counter() - t0)
        return took
    took = asyncio.run(reads())
    assert took[0] > 1.4 and took[1] < 1, took
    assert inner == [0, 0, 1]


def test_a_stuck_frame_does_not_keep_the_action_from_happening(monkeypatch):
    class Stuck:
        async def watch_frames(self):
            await asyncio.sleep(10)

    class Main:
        async def watch_frames(self):
            pass

        def within(self, frame_id):
            return Stuck() if frame_id else self

    went = []

    async def back(page):
        went.append(page)

    monkeypatch.setattr("voxdom.browser.actions.go_back", back)
    session = BrowserSession.__new__(BrowserSession)
    session.page, session.tree = Main(), SimpleNamespace(frames=["ad"], elements=[])

    async def run():
        await asyncio.wait_for(session._execute({"tool": "back"}), 3)

    asyncio.run(run())
    assert went


def test_an_extension_from_before_these_fixes_is_said_to_be_old():
    class CDP:
        def on(self, *a): pass
    assert ExtensionBrowser(CDP(), "Brave", "0.3.0").outdated
    assert not ExtensionBrowser(CDP(), "Brave", "0.3.1").outdated
