"""The Splash version of the model layer, against a stand-in for Splash's server."""
import json
import os
import socketserver
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from voxdom.brain import llm as L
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
def model():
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
    assert m.yes(ask("done?")) == pytest.approx(0.881, abs=0.001)
    answer["likes"] = "✗"
    assert m.yes(ask("done?")) == pytest.approx(0.119, abs=0.001)
    assert {p for p, _ in seen} == {"/voxdom/score"}
    assert m.yes_each(ask('Tab: "{item}"?'), ["a", "b"]) == [False, False]


def test_the_first_word_can_be_forced(model):
    m, seen, answer = model
    answer.update(likes="t", pieces=['ype 1 "a"'])
    assert m.stream(ask("x"), first_words=("click", "type"))[0] == 'type 1 "a"'
    assert seen[-1][1] == "x\nt"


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


def test_splash_only_runs_when_asked_for(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXDOM_HOME", str(tmp_path))
    monkeypatch.delenv("VOXDOM_LLM", raising=False)
    assert L.engine_name() == "mlx"
    (tmp_path / "config.json").write_text('{"llm": "splash"}')
    assert L.engine_name() == "splash"
    monkeypatch.setenv("VOXDOM_LLM", "mlx")
    assert L.engine_name() == "mlx"
    assert splash._alive(os.getpid())


def test_mlx_takes_over_if_splash_cannot_start(monkeypatch):
    import asyncio

    from voxdom.ipc import server

    class Mlx:
        def __init__(self, model_id):
            self.model_id = model_id

        def warm_prefix(self, messages):
            return 0

        def stream(self, messages, max_tokens=0):
            return "", None

    def broken(model_id):
        raise FileNotFoundError("Splash isn't downloaded")

    monkeypatch.setattr(server, "load_llm", broken)
    monkeypatch.setattr(server, "LLM", Mlx)
    engine = server.Engine("m", speech=False, vision=False)
    asyncio.run(engine.load())
    assert isinstance(engine.llm, Mlx) and engine.ready.is_set()
