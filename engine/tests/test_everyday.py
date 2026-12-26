"""The eval tasks themselves, without the model: each one can be done, its check sees that, and doing nothing doesn't
pass. In a headless browser of its own, as in test_items.py:
VOXDOM_WEB_TEST=1 VOXDOM_CDP_PORT=9331 uv run --offline pytest -q tests/test_everyday.py
"""
import asyncio
import json
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxdom import evals
from voxdom.brain import agent as brain_agent
from voxdom.brain import llm, splash

EVAL = Path(__file__).resolve().parents[2] / "eval"
live = pytest.mark.skipif(os.environ.get("VOXDOM_WEB_TEST") != "1", reason="needs a headless browser")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a): pass


async def by_hand(env, step: str) -> str:
    """One step as a person would take it: "click NAME", "type FIELD = TEXT", "pick FIELD = OPTION"; "say TEXT" is returned."""
    from voxdom.browser.tree import snapshot
    how, _, rest = step.partition(" ")
    if how == "say":
        return rest
    name, _, text = rest.partition(" = ")
    env.tree = await snapshot(env.page)
    named = [e for e in env.tree.elements.values() if e.name == name] or [e for e in env.tree.elements.values() if name in (e.name or "")]
    assert named, f"no {name!r} among {[e.name for e in env.tree.elements.values()]}"
    r = await env.execute({"tool": {"pick": "select"}.get(how, how), "element_id": named[0].id, **({"text": text, "clear": True} if text else {})})
    assert r.ok, f"{step}: {r.detail}"
    await asyncio.sleep(0.05)
    return ""


def run(monkeypatch, tmp_path, tasks: list[dict], steps) -> dict[str, dict]:
    """`voxdom eval` on these tasks, with `steps(task)` in place of the model. The first way of saying each is enough."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(EVAL / "sites")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    todo = [t for t in tasks if "/" not in t["id"] or t["id"].endswith("/1")]
    left = [n for t in todo for n in [t] * len(t.get("requests") or [1])]

    class Person:
        def __init__(self, *a, **k): self.notes = None
        async def warm(self): pass
        async def run(self, req, env, **_):
            said = [await by_hand(env, step) for step in steps(left.pop(0))]
            return brain_agent.AgentResult("done", " ".join(filter(None, said)) or "Done.")
    monkeypatch.setattr(brain_agent, "Agent", Person)
    monkeypatch.setattr(splash, "SplashLLM", lambda *a: None)
    monkeypatch.setattr(llm.MLXWorker, "get", lambda: SimpleNamespace(submit=lambda *a: _ready()))
    monkeypatch.setattr(evals, "SITE", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(evals, "ROOT", tmp_path)
    (tmp_path / "bench" / "out").mkdir(parents=True)
    try:
        asyncio.run(evals.cmd_eval(SimpleNamespace(tasks=str(EVAL / "tasks" / "*.yaml"), only=",".join(t["id"] for t in todo), model="by-hand", repeat=1)))
    finally:
        server.shutdown()
    assert not left
    return {r["id"]: r for r in json.loads((tmp_path / "bench" / "out" / "eval_by-hand.json").read_text())["results"]}


def _ready():
    from concurrent.futures import Future
    f = Future()
    f.set_result(None)
    return f


@live
def test_every_everyday_task_can_be_done_and_its_check_sees_it(monkeypatch, tmp_path):
    tasks = evals.load_tasks(str(EVAL / "tasks" / "everyday.yaml"))
    rows = run(monkeypatch, tmp_path, tasks, lambda t: t["by_hand"])
    assert not {i: r["speech"] for i, r in rows.items() if not r["passed"]}


@live
def test_doing_nothing_and_saying_done_passes_only_where_nothing_was_to_be_done(monkeypatch, tmp_path):
    tasks = evals.load_tasks(str(EVAL / "tasks" / "*.yaml"))
    rows = run(monkeypatch, tmp_path, tasks, lambda t: [])
    nothing_wanted = lambda t: [] in [t.get("did"), *t.get("did_one_of", [])] or t.get("changed") == {} or t["category"] == "complaint"
    assert not [t["id"] for t in tasks if t["id"] in rows and rows[t["id"]]["passed"] and (t.get("cannot") or not nothing_wanted(t))]


@live
def test_see_more_on_the_travel_page_opens_the_details():
    from voxdom.browser import actions as A
    from voxdom.browser.session import BrowserSession
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(EVAL / "sites")))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    async def go():
        env = await BrowserSession.connect()
        try:
            page = env.page = await env.browser.new_tab("about:blank")
            seen = []
            for tab, detail in (("Stays", "1.2 km to the station"), ("Tours", "Starts 10:15")):
                await A.navigate(page, f"http://127.0.0.1:{server.server_port}/travel.html?tab={tab}")
                await env.settle("full")
                await by_hand(env, "click See more")
                seen.append(detail in await page.evaluate("document.body.innerText"))
            await env.browser.cdp.send("Target.closeTarget", {"targetId": page.target_id})
            return seen
        finally:
            await env.close()
    try:
        assert asyncio.run(go()) == [True, True]
    finally:
        server.shutdown()
