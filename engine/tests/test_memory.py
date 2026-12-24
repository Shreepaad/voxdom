import time

from voxdom.brain import prompt
from voxdom.ipc.server import Engine as Server


def make():
    from voxdom.brain.memory import Memory
    s = Server.__new__(Server)
    s.memory = Memory()
    return s


def test_memory_text():
    s = make()
    assert s.memory.text() is None
    s.memory.remember("summarize the abstract", "answer", "look \"summarize\"", "It shows positivity is undecidable.")
    s.memory.remember("text Omar hello", "ask_user", "open_app \"Messages\"", "Which Omar?")
    s.memory.remember("open chess.com", "error", "navigate \"https://www.chess.com\" (failed)", "That didn't work.")
    t = s.memory.text()
    assert t.splitlines()[0].startswith('- "summarize the abstract" -> did: look')
    assert 'answered: "It shows positivity is undecidable."' in t
    assert 'asked: "Which Omar?"' in t
    assert t.endswith("(did not finish)")
    assert s.memory.text() == t  # stable: the screen pre-read and the real run see the same text


def test_memory_expires_and_is_bounded():
    s = make()
    for i in range(10):
        s.memory.remember(f"req {i}", "done", "", "")
    assert len(s.memory.items) == s.memory.TURNS
    s.memory.items[0]["t"] = time.time() - s.memory.SECONDS - 1
    assert "req 4" not in s.memory.text()


def test_memory_goes_between_the_screen_and_the_request():
    msg = prompt.user_message("send that to Omar", "App: Messages", [], memory='- "summarize it"; answered: "X"')
    assert msg.index("Screen:") < msg.index("Earlier in this conversation") < msg.index("Request:")


def test_format_did():
    h = [{"action": {"tool": "click", "element_id": 3, "text": None}, "target": "Reply", "result": "ok"},
         {"action": {"tool": "type", "element_id": 4, "text": "hi"}, "result": "error: no element"}]
    assert prompt.format_did(h) == 'click "Reply"; type "hi" (failed)'


def test_conversation_commands():
    import asyncio
    s = make()
    said = []

    async def say(t):
        said.append(t)

    async def broadcast(m):
        pass
    s._say, s.broadcast = say, broadcast
    run = lambda r: asyncio.run(s._conversational(r))
    assert not run("open Safari")
    assert run("What can you do?") and "summarize" in said[-1]
    assert run("Repeat that.") and said[-1] == "I haven't said anything yet."
    s.memory.remember("summarize it", "answer", "read", "It proves positivity is undecidable.")
    assert run("what did you say") and said[-1] == "It proves positivity is undecidable."
    assert run("Start over.") and s.memory.text() is None


def test_reading_is_saved_after_the_screens_unchanging_top():
    from voxdom.brain import prompt
    screen = "App: Messages | Window: \"Omar\"\nMenus: File, Edit\nShortcuts: New Message Meta+N\nFocused: [6]\n[6] textfield \"Message\""
    text = prompt.user_message("hi", screen, [])
    pts = prompt.checkpoints(text)
    assert len(pts) == 2
    assert text[:pts[0]].endswith("Shortcuts: New Message Meta+N\n")   # Focused: changes, so it's after
    assert text[pts[1]:].startswith(prompt.CHECKPOINT)
    assert prompt.checkpoints("no screen here") == []
