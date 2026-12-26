"""The Splash version of the model layer, against a stand-in for Splash's server."""
import json
import os
import socketserver
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from voxdom.brain import splash


class Tok:
    """One token per character, but "yes" and "no" are one each (✓ and ✗)."""
    def encode(self, s, add_special_tokens=False):
        return [ord(c) for c in {"yes": "✓", "no": "✗"}.get(s, s)]

    def decode(self, ids):
        return "".join(map(chr, ids)).replace("✓", "yes").replace("✗", "no")

    def apply_chat_template(self, messages, **_):
        return "".join(m["content"] + "\n" for m in messages)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(splash, "APART", 1)   # these texts are short
    seen, answer = [], {"pieces": ["click 1\n", "say: ok"], "likes": "✓", "hold": None}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def address_string(self):
            return ""

        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, "".join(map(chr, b["prompt"]))))
            if answer["hold"]:
                answer["hold"].wait(5)
            self.send_response(200)
            self.end_headers()
            if self.path == "/voxdom/score":
                self.wfile.write(json.dumps({"logits": [3.0 if o == ord(answer["likes"]) else 1.0 for o in b["options"]],
                                             "prompt_tokens": len(b["prompt"]), "cached_tokens": 4}).encode())
                return
            for p in answer["pieces"]:
                self.wfile.write(b"data: " + json.dumps({"choices": [{"text": p}]}).encode() + b"\n\n")
            usage = {"completion_tokens": 9, "prompt_tokens_details": {"cached_tokens": 4}}
            self.wfile.write(b"data: " + json.dumps({"choices": [], "usage": usage}).encode() + b"\n\ndata: [DONE]\n\n")

    path = Path(tempfile.mkdtemp(dir="/tmp")) / "s.sock"
    srv = Server(str(path), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    m = splash.SplashLLM.__new__(splash.SplashLLM)
    m.tokenizer, m.socket, m._heads, m._lock, m.proc = Tok(), path, [], threading.Lock(), None
    yield m, seen, answer
    srv.shutdown()
    srv.server_close()


def ask(text):
    return [{"role": "user", "content": text}]


def test_the_screen_is_read_on_its_own_first_and_only_once(model):
    m, seen, _ = model
    screen = "Screen:\nPage\n[1] button\n\nSteps so far: none\nRequest: "
    m.prefill_screen(ask(screen + m.SENTINEL), checkpoint_before="Steps so far")
    assert [p for p, _ in seen] == ["/voxdom/score"] * 2 and seen[0][1].endswith("[1] button\n\n")
    out, st = m.stream(ask(screen + "click it"), checkpoint_before="Steps so far")
    assert out == "click 1\nsay: ok" and len(seen) == 3 and st.cached_tokens == 4 and st.gen_tokens == 9


def test_yes_gives_the_probability_and_generates_nothing(model):
    m, seen, answer = model
    assert m.yes(ask("done?")) == pytest.approx(0.807, abs=0.001)
    answer["likes"] = "✗"
    assert m.yes(ask("done?")) == pytest.approx(0.193, abs=0.001)
    assert {p for p, _ in seen} == {"/voxdom/score"}
    assert m.yes_each(ask('Tab: "{item}"?'), ["a", "b"]) == [False, False]


def test_a_yes_counts_however_it_is_spelled(model):
    m, _, answer = model
    answer["likes"] = "Y"   # "Yes", where a no would have been "no"
    assert m.yes(ask("done?")) > 0.75 and m.yes_each(ask('Tab: "{item}"?'), ["a"]) == [True]
    answer["likes"] = "N"
    assert m.yes(ask("done?")) < 0.25 and m.yes_each(ask('Tab: "{item}"?'), ["a"]) == [False]


def test_the_first_word_can_be_forced(model):
    m, seen, answer = model
    answer.update(likes="t", pieces=['ype 1 "a"'])
    assert m.stream(ask("x"), first_words=("click", "type"))[0] == 'type 1 "a"'
    assert seen[-1][1] == "x\nt"


def test_a_screen_read_ahead_is_reused_when_earlier_commands_are_shown(model):
    """The request isn't in the read-ahead, and on later steps it stands right after the screen."""
    from voxdom.brain import prompt
    m, seen, _ = model
    history = [{"action": {"tool": "click", "element_id": 1}, "target": "Notes", "result": "ok"}]
    text = lambda request: prompt.user_message(request, "Page: Notes\n[1] button", history, memory='- "hi" -> did: none')
    m.prefill_screen(ask(text(m.SENTINEL)), checkpoint_before=prompt.checkpoints)
    read = [p for _, p in seen]
    seen.clear()
    m.stream(ask(text("open it")), checkpoint_before=prompt.checkpoints)
    screen = text("open it").split(prompt.EARLIER)[0]
    assert screen in read and screen not in [p for _, p in seen]


def test_the_start_every_step_shares_is_asked_for_again_until_that_does_not_help(model):
    m, seen, answer = model
    m.render = lambda messages: "|".join(x["content"] for x in messages)
    instructions = [{"role": "system", "content": "You control this Mac."}]
    m.warm_prefix(instructions)
    real, reads = m._score, []
    m._score = lambda toks, *a: (reads.append(real(toks, *a)), len(toks))
    for _ in range(4):
        m.keep_prefix(instructions)
    assert {p for _, p in seen} == {"You control this Mac.|Screen:\n"} and len(reads) == 4
    m._score = real   # gone each time (4 tokens reused): reading it again after every command costs seconds
    seen.clear()
    for _ in range(4):
        m.keep_prefix(instructions)
    assert len(seen) == 2


def test_what_was_reused_is_known_when_a_step_stops_early(model):
    m, _, answer = model
    text = "Screen:\nPage\n[1] button\n\nSteps so far: none\nRequest: click it"
    m.stream(ask(text), checkpoint_before="Steps so far")
    _, st = m.stream(ask(text), checkpoint_before="Steps so far", on_text=(got := []).append, stop=lambda: bool(got))
    assert st.marks.get("stopped_early") and st.cached_tokens == text.index("Steps so far")


def test_stop_ends_an_answer_and_a_wait(model):
    m, _, answer = model
    stop = threading.Event()
    out, st = m.stream(ask("x"), on_text=lambda _t: stop.set(), stop=stop)
    assert out == "click 1\n" and st.marks["stopped_early"]
    answer["hold"], stop = threading.Event(), threading.Event()
    threading.Timer(0.1, stop.set).start()
    out, st = m.stream(ask("x"), stop=stop)
    assert out == "" and st.marks["stopped_early"] and st.total_ms < 2000
    answer["hold"].set()


def test_the_engine_uses_splash(monkeypatch):
    import asyncio

    from voxdom.ipc import server

    class Fake:
        def __init__(self, model_id):
            pass

        def warm_prefix(self, messages):
            return 0

        def stream(self, messages, max_tokens=0):
            return "", None

    monkeypatch.setattr(server, "SplashLLM", Fake)
    engine = server.Engine("m", speech=False, vision=False)
    asyncio.run(engine.load())
    assert isinstance(engine.llm, Fake) and engine.ready.is_set()


def test_a_missing_splash_says_what_to_run(tmp_path, monkeypatch):
    monkeypatch.setattr(splash, "DIR", tmp_path)
    m = splash.SplashLLM.__new__(splash.SplashLLM)
    with pytest.raises(FileNotFoundError, match="get-splash.sh"):
        m._start_server()
    assert splash._alive(os.getpid())


def test_what_the_model_did_is_counted(model):
    m, _, _ = model
    m.yes(ask("is it?"))
    m.stream(ask("go"))
    assert m.used == {"scores": 1, "answers": 1, "read": len("is it?\n") + len("go\n") - 2 * 4, "written": 9}


def test_a_point_close_to_the_one_before_is_not_read_on_its_own(model, monkeypatch):
    """Each costs a request, and a state that near to the instructions made Splash drop theirs."""
    from voxdom.brain import prompt
    m, seen, _ = model
    monkeypatch.setattr(splash, "APART", 96)
    m._start = m.encode("Screen:\n")
    page = lambda n: prompt.user_message("go", 'Page: "Shop"' + "\n[1] button" * n, [])
    m.stream(ask(page(2)), checkpoint_before=prompt.checkpoints)
    assert [p for p, _ in seen] == ["/v1/completions"]
    seen.clear()
    m.stream(ask(page(20)), checkpoint_before=prompt.checkpoints)
    assert [p for p, _ in seen] == ["/voxdom/score", "/v1/completions"] and seen[0][1].endswith("[1] button\n\n")


def test_a_screen_read_ahead_stops_where_the_steps_begin(model):
    from voxdom.brain import prompt
    m, seen, _ = model
    history = [{"action": {"tool": "click", "element_id": 1}, "target": "Notes", "result": "ok"}]
    screen = 'Page: "Notes"' + "\n[1] button" * 20
    for memory, end in ((None, "[1] button\n\n"), ('- "hi" -> did: none', "did: none\n")):
        whole = lambda request: ask("Screen:\nof an example\nSteps so far: none\n" + prompt.user_message(request, screen, history, memory=memory))
        m.prefill_screen(prompt.before_steps(whole(m.SENTINEL), m.SENTINEL), checkpoint_before=prompt.checkpoints)
        assert whole("go")[0]["content"].startswith(seen[-1][1]) and seen[-1][1].endswith(end)
        assert m.SENTINEL not in "".join(p for _, p in seen) and "1. click" not in "".join(p for _, p in seen)


def test_a_long_text_it_read_is_kept_for_the_next_step(model):
    from voxdom.brain import prompt
    m, seen, _ = model
    step = lambda n: {"action": {"tool": "read"}, "detail": "word " * n, "result": "ok"}
    for n, points in ((50, 1), (400, 2)):
        text = prompt.user_message("sum it up", 'Page: "Paper"\n[1] link', [step(n)])
        marks = prompt.checkpoints(text)
        assert len(marks) == points + 1
        if points == 2:
            assert text[marks[-1]:].startswith("Today: ")


def test_items_are_judged_at_the_same_time_and_stay_in_order(model):
    m, _, _ = model
    at_once, most = [0], [0]

    def yes(toks):
        at_once[0] += 1
        most[0] = max(most[0], at_once[0])
        time.sleep(0.05)
        at_once[0] -= 1
        return 1.0 if ord("b") in toks[-2:] else 0.0
    m._yes = yes
    assert m.yes_each(ask("fits? {item}"), list("abcbaa")) == [False, True, False, True, False, False] and most[0] > 1


def test_the_start_of_a_question_asked_every_time_is_read_once(model):
    m, seen, _ = model
    real, lost = m._score, []
    m._score = lambda toks, *a: (real(toks, *a)[0], 0 if lost else len(toks))
    ask_kind = lambda request: m.choose(ask("Which kind is it? " * 10 + request), ("✓", "✗"), "Which kind is it? " * 10)
    assert ask_kind("open it") == ("✓", pytest.approx(0.88, abs=0.01))
    ask_kind("close it")
    assert [p.count("it?") for _, p in seen] == [10] * 3 and seen[0][1].endswith("it? ")
    lost.append(1)
    ask_kind("why")   # Splash hadn't kept it: read again before the next one
    seen.clear()
    ask_kind("stop")
    assert len(seen) == 2


def test_what_changes_in_the_question_about_a_request_comes_last():
    from voxdom.brain import prompt
    a, b = (prompt.kind_question(r, d)[0]["content"] for r, d in (("open it", ""), ("why", 'click "A"')))
    assert a.startswith(prompt.KIND_START) and b.startswith(prompt.KIND_START)
    assert len(a) - len(prompt.KIND_START) < 100
