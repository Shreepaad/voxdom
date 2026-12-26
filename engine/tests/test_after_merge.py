"""What a review found after several branches were merged together."""
import asyncio

from test_agent_loop import FakeEnv, Worker, el, screen, yes
from test_loading import Asked as Loads, Slow
from test_misheard import Talk
from voxdom.brain.agent import Agent
from voxdom.browser import tree as T
from voxdom.browser.extension import ExtensionBrowser
from voxdom.browser.session import BrowserSession

CHAT = ('App: Pigeon | Window: "Elena Marsh"', '[1] textbox "Message"', '[2] button "Send"')
ELS = [el(1, "textbox", "Message"), el(2, "button", "Send")]


def test_after_the_yes_to_a_name_the_apps_own_question_does_not_ask_it_again():
    def act(env, a):
        if a.get("element_id") == 2:
            env.tree = screen(*CHAT[:1], 'dialog "Send?":', '  [3] button "Send now"', els=[el(3, "button", "Send now")])
    t = Talk(FakeEnv(screen(*CHAT, els=ELS), act))
    t.say("open my chat with Trelina and press send", ["click 2\n", "why: confirm it\nclick 3\n", "why: x\ndone\n"],
          [("Trelina", "Elena")])
    assert [a["element_id"] for a in t.env.done] == [2, 3]
    assert [q for q in t.asked if "Trelina" in q] == ['send this to Elena (I heard "Trelina")']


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


def test_a_frame_that_does_not_answer_is_waited_for_once(monkeypatch):
    page = Page()

    async def fetch(p):
        if p is not page:
            page.tried += 1
            await asyncio.sleep(60)
        snap = {"strings": ["IFRAME"], "documents": [{"nodes": {"nodeName": [0], "backendNodeId": [7], "attributes": [[]]},
                                                      "layout": {"nodeIndex": [0], "bounds": [[0, 0, 500, 400]]}}]}
        return {"snapshot": snap, "metrics": {"layoutViewport": {"pageX": 0, "pageY": 0, "clientWidth": 800, "clientHeight": 600}}}

    monkeypatch.setattr(T, "_fetch_one", fetch)
    monkeypatch.setattr(T, "FRAME_WAIT_S", 0.05, raising=False)
    monkeypatch.setattr(T, "build", lambda raw, target_id: T.TreeSnapshot("", "", target_id, ["Page"], {}))

    async def twice():
        web = BrowserSession(page)
        await web.snapshot()
        await web.snapshot()
    asyncio.run(twice())
    assert page.tried == 1


def test_an_extension_from_before_these_fixes_is_said_to_be_old():
    class CDP:
        def on(self, *a): pass
    assert ExtensionBrowser(CDP(), "Brave", "0.3.0").outdated
    assert not ExtensionBrowser(CDP(), "Brave", "0.3.1").outdated
