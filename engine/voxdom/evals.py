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
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parents[2]
SITE = "http://127.0.0.1:8765"


async def _check_any_tab(env, check: str) -> tuple[bool, str]:
    """The check holds in the current tab, or in any other open tab (real sites open new ones)."""
    pages = []
    if env.page is not None:
        pages.append(env.page)
    try:
        for target in await env.browser.page_targets():
            if env.page is None or target["targetId"] != env.page.target_id:
                pages.append(await env.browser.attach(target))
    except Exception:  # noqa: BLE001
        pass
    err = ""
    for page in pages:
        try:
            if bool(await asyncio.wait_for(page.evaluate(check), 5.0)):
                return True, ""
        except Exception as e:  # noqa: BLE001
            err = err or str(e)
    return False, err


async def _via_engine(client, request: str, app: str, confirm) -> tuple[str, str]:
    """One typed command through the running engine; answers its confirmation questions."""
    async for ev in client.ask(request, app=app):
        if ev.get("type") == "confirm_request":
            await client.confirm(await confirm(ev.get("reason", "")))
        elif ev.get("type") == "agent_done":
            return ev.get("status", ""), ev.get("speech", "")
        elif ev.get("type") == "error":
            return "error", ev.get("message", "")
    return "error", "engine closed"


def load_tasks(pattern: str | None) -> list[dict]:
    files = sorted(glob.glob(pattern or str(ROOT / "eval" / "tasks" / "*.yaml")))
    tasks = []
    for f in files:
        tasks += yaml.safe_load(Path(f).read_text())
    return tasks


async def cmd_eval(args) -> int:
    from .brain import agent as brain_agent
    from .brain.agent import Agent
    from .brain.notes import Notes
    from .brain.memory import Memory
    from .brain.llm import DEFAULT_MODEL, MLXWorker
    from .brain.splash import SplashLLM
    from .browser import actions as A
    from .browser.session import BrowserSession

    tasks = load_tasks(args.tasks)
    if args.only:
        keep = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    via = getattr(args, "via_engine", None)
    if via:
        # Send each task to the running Voxdom (its own model, and the daemon's accessibility
        # layer acting in the app `via`), like a typed command. The debug Chrome connection is
        # only used to open the start page and to check the result.
        from .ipc.client import EngineClient
        client = await EngineClient.connect()
        model, agent = f"engine via {via}", None
    else:
        worker = MLXWorker.get()
        model = args.model or DEFAULT_MODEL
        llm = await asyncio.wrap_future(worker.submit(SplashLLM, model))
        agent = Agent(llm, worker=worker)
        # Not the user's own: eval traces don't belong in their logs, nor their notes in an eval.
        home = ROOT / "bench" / "out" / "eval-home"
        brain_agent.LOG_DIR, agent.notes = home / "logs", Notes(home / "notes.json")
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
            url = t["url"] if re.match(r"^(https?|about):", t["url"]) else SITE + t["url"]
            try:
                if url.startswith("about:"):
                    await page.send("Page.navigate", {"url": url})
                else:
                    await A.navigate(page, url)
            except Exception as e:  # noqa: BLE001
                print(f"SKIP  {t['id']:30s} could not open {url}: {e}", flush=True)
                continue
            for title in t.get("tabs") or []:   # more tabs, open behind this one
                await env.browser.cdp.send("Target.createTarget", {
                    "url": f"{SITE}/tab.html?{quote(title)}", "background": True})
            await asyncio.sleep(1.5 if url.startswith("http") and not url.startswith(SITE) else 0.3)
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
                    if via:
                        status, speech = await asyncio.wait_for(_via_engine(client, req, via, confirm), 180)
                        continue
                    r = await asyncio.wait_for(agent.run(req, env, confirm=confirm, memory=memory.text()), 120)
                    memory.remember(req, r.status, r.did, r.speech)
                    status, speech, steps = r.status, r.speech, steps + r.steps
            except asyncio.TimeoutError:
                status = "timeout"
            wall = (time.perf_counter() - t0) * 1000
            ok_check, err = await _check_any_tab(env, t["check"])
            if err and not ok_check:
                speech += f" [check error: {err}]"
            passed = ok_check
            if t.get("tabs"):   # which of them are still open
                left = {x["title"] for x in await env.browser.page_targets()} & set(t["tabs"])
                keep, extra = set(t["tabs_left"]), left - set(t["tabs_left"])
                fine = keep <= left and len(extra) <= t.get("tabs_missed_ok", 0)
                passed = passed and fine
                speech += "" if fine else f" [wrongly closed: {sorted(keep - left)}; still open: {sorted(extra)}]"
            if t.get("tabs_open"):   # that many different pages opened, besides the one it started on
                opened = {x["url"] for x in await env.browser.page_targets()} - {url}
                passed = passed and len(opened) == t["tabs_open"]
                speech += "" if len(opened) == t["tabs_open"] else f" [{len(opened)} new pages open]"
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
            print(f"{mark}  {t['id']:30s} {status:9s} steps={len(steps):2d} {wall/1000:5.1f}s  {speech[:300] if not passed else speech[:60]}", flush=True)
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
