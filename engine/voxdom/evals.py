"""`voxdom eval`: run the task suite against the local test sites.

Needs the debug Chrome (scripts/chrome-debug.sh) and the test server
(`python -m http.server 8765 -d eval/sites`). Loads the model in-process,
so stop a running engine first if memory is tight.
"""
from __future__ import annotations

import asyncio
import glob
import json
import re
import statistics
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SITE = "http://127.0.0.1:8765"


def load_tasks(pattern: str | None) -> list[dict]:
    files = sorted(glob.glob(pattern or str(ROOT / "eval" / "tasks" / "*.yaml")))
    tasks = []
    for f in files:
        tasks += yaml.safe_load(Path(f).read_text())
    return tasks


async def cmd_eval(args) -> int:
    from .brain.agent import Agent
    from .brain.memory import Memory
    from .brain.llm import DEFAULT_MODEL, LLM, MLXWorker
    from .browser import actions as A
    from .browser.session import BrowserSession

    tasks = load_tasks(args.tasks)
    if args.only:
        keep = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    worker = MLXWorker.get()
    model = args.model or DEFAULT_MODEL
    llm = await asyncio.wrap_future(worker.submit(LLM, model))
    agent = Agent(llm, worker=worker, max_steps=10)
    await agent.warm()
    env = await BrowserSession.connect()
    results = []
    try:
        for t in tasks:
            # Each task starts with a single tab: a tab opened or switched to by an earlier
            # task must not leak into the next one.
            targets = await env.browser.page_targets()
            for extra in targets[1:]:
                await env.browser.cdp.send("Target.closeTarget", {"targetId": extra["targetId"]})
            if targets:
                await env.browser.activate(await env.browser.attach(targets[0]))
            page = await env.refresh_page()
            await A.navigate(page, SITE + t["url"])
            await asyncio.sleep(0.3)
            asked: list[str] = []

            async def confirm(reason: str, t=t) -> bool:
                asked.append(reason)
                return bool(t.get("auto_confirm")) and not t.get("expect_confirm")

            t0 = time.perf_counter()
            # `requests`: several commands in a row, with the conversation memory between them
            # (like speaking them one after another), checked after the last one.
            memory = Memory()
            status, speech, steps = "timeout", "", []
            try:
                for req in t.get("requests") or [t["request"]]:
                    r = await asyncio.wait_for(agent.run(req, env, confirm=confirm, memory=memory.text()), 120)
                    memory.remember(req, r.status, r.did, r.speech)
                    status, speech, steps = r.status, r.speech, steps + r.steps
            except asyncio.TimeoutError:
                status = "timeout"
            wall = (time.perf_counter() - t0) * 1000
            try:
                ok_check = bool(await env.page.evaluate(t["check"]))
            except Exception as e:  # noqa: BLE001
                ok_check = False
                speech += f" [check error: {e}]"
            passed = ok_check
            if t.get("expect_confirm"):
                passed = passed and bool(asked)
            if t.get("expect_status"):
                passed = passed and status == t["expect_status"]
            if t.get("expect_speech"):
                passed = passed and bool(re.search(t["expect_speech"], speech, re.I))
            first = steps[0] if steps else {}
            row = {"id": t["id"], "category": t["category"], "passed": passed, "status": status,
                   "steps": len(steps), "wall_ms": round(wall), "confirm_asked": asked,
                   "first_step_ttft_ms": first.get("ttft_ms"), "speech": speech,
                   "actions": [s.get("raw") for s in steps]}
            results.append(row)
            mark = "PASS" if passed else "FAIL"
            print(f"{mark}  {t['id']:30s} {status:9s} steps={len(steps):2d} {wall/1000:5.1f}s  {speech[:60]}", flush=True)
    finally:
        await env.close()

    print()
    cats: dict[str, list[dict]] = {}
    for r in results:
        cats.setdefault(r["category"], []).append(r)
    summary = {"model": model, "total": len(results), "passed": sum(r["passed"] for r in results)}
    for c, rs in cats.items():
        summary[c] = f"{sum(r['passed'] for r in rs)}/{len(rs)}"
        print(f"{c:8s} {summary[c]}")
    ttfts = [r["first_step_ttft_ms"] for r in results if r["first_step_ttft_ms"]]
    if ttfts:
        summary["median_first_ttft_ms"] = statistics.median(ttfts)
    summary["median_wall_ms"] = statistics.median(r["wall_ms"] for r in results)
    print(f"total    {summary['passed']}/{summary['total']}  median task {summary['median_wall_ms'] / 1000:.1f}s")
    out = ROOT / "bench" / "out" / f"eval_{model.split('/')[-1]}.json"
    out.write_text(json.dumps({"summary": summary, "results": results}, indent=1))
    print(f"wrote {out}")
    return 0
