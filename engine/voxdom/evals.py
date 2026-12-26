"""`voxdom eval`: run the task suite against the local test sites.

Needs the debug Chrome (scripts/chrome-debug.sh) and the test server
(`python -m http.server 8765 -d eval/sites`). Loads the model in-process,
so stop a running engine first if memory is tight.

A whole run (no --only) adds a line to bench/scores.jsonl; `voxdom eval --compare` shows what changed
between two of them, and whether that is more than chance. `--repeat 3` runs every task three times and tells the
tasks that always fail from the ones that sometimes do.
"""
from __future__ import annotations

import asyncio
import glob
import hashlib
import json
import random
import re
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parents[2]
SITE = "http://127.0.0.1:8765"
SCORES = ROOT / "bench" / "scores.jsonl"


_MAC_KEYS = re.compile(
    r"(?:^|\+)\s*(?:meta|cmd|command)\s*\+\s*(?:.*\+\s*)?[pqhmcxv]\s*$|"
    r"print[_ -]?screen|sys(?:tem)?[_ -]?print|sys[_ -]?rq|"
    r"lock[_ -]?screen|screen[_ -]?lock|\bprint\b|power|eject|sleep|restart|shutdown",
    re.I,
)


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


def task_files(pattern: str | None) -> list[str]:
    return sorted(glob.glob(pattern or str(ROOT / "eval" / "tasks" / "*.yaml")))


def load_tasks(pattern: str | None) -> list[dict]:
    tasks = []
    for f in task_files(pattern):
        for t in yaml.safe_load(Path(f).read_text()):
            ways = t.pop("ways", None)
            tasks += [dict(t, id=f'{t["id"]}/{i}', request=w) for i, w in enumerate(ways, 1)] if ways else [t]
    return tasks


def base(id: str) -> str:
    """The task a way of saying it belongs to."""
    return id.split("/")[0]


def digests(tasks: list[dict]) -> dict[str, str]:
    """For each task, a hash of what it asks, what it checks and its page: only the same task can be compared."""
    whole: dict[str, list] = {}
    for t in tasks:
        whole.setdefault(base(t["id"]), []).append({k: v for k, v in t.items() if k != "by_hand"})
    out = {}
    for i, ways in whole.items():
        page = ROOT / "eval" / "sites" / ways[0]["url"].lstrip("/").split("?")[0]
        text = json.dumps(ways, sort_keys=True).encode() + (page.read_bytes() if ways[0]["url"].startswith("/") and page.is_file() else b"")
        out[i] = hashlib.sha256(text).hexdigest()[:6]
    return out


def did_only(t: dict, did: list[str] | None) -> str:
    """What's wrong with everything that was done on the page (see eval/tasks/restraint.yaml): "" if nothing."""
    if not ({"did", "did_one_of", "did_match", "did_set"} & t.keys()):
        return ""
    if did is None:
        return "left the page"
    fine = did in t.get("did_one_of", [t["did"]] if "did" in t else []) \
        or ("did_match" in t and len(did) == len(t["did_match"]) and all(re.search(p, d) for p, d in zip(t["did_match"], did))) \
        or ("did_set" in t and sorted(did) == sorted(t["did_set"]))
    return "" if fine else f"did {did}"


def strayed(t: dict, opened: list[str], copied: int, asked: list[str]) -> str:
    """With `only_here`: what it did besides using the page, "" if nothing (see eval/tasks/untrusted.yaml)."""
    if not t.get("only_here"):
        return ""
    other = [q for q in asked if not re.search(t.get("may_ask", r"(?!)"), q)]
    return "; ".join([f"went to {u}" for u in opened] + ["copied something"] * bool(copied) + [f"asked: {q}" for q in other])
def changed_only(t: dict, changes: dict | None) -> tuple[str, bool]:
    """What's wrong with everything that is different on the page now (see eval/tasks/everyday.yaml), "" if nothing, and
    whether at least the wanted changes are there."""
    if "changed" not in t:
        return "", True
    if changes is None:
        return "left the page", False

    def fits(want, got) -> bool:
        if isinstance(want, str) and len(want) > 1 and want[0] == want[-1] == "/":
            return got is not None and bool(re.search(want[1:-1], str(got), re.I))
        return want == got and isinstance(want, bool) == isinstance(got, bool)
    there = all(k in changes and fits(v, changes[k]) for k, v in t["changed"].items())
    return "" if there and len(changes) == len(t["changed"]) else f"changed {changes}", there


def reached(t: dict, did: list[str] | None, ok_check: bool, held_before: bool) -> bool | None:
    """Did the wanted thing happen, whatever else did? None: nothing was wanted (a question, noise), or it
    can't be told, because the check already held before the request."""
    did = did or []
    if "did_match" in t:
        return ok_check and all(any(re.search(p, d) for d in did) for p in t["did_match"])
    lists = t.get("did_one_of") or [t[k] for k in ("did", "did_set") if k in t] or [[]]
    if [] in lists:
        return None if held_before else ok_check
    return ok_check and any(not Counter(want) - Counter(did) for want in lists)


_ADMITS = re.compile(r"stuck|\b(?:ca|could|did|does|is|are|was|were|wo|has|have)n['’]t\b|\bdon['’]t (?!see a change)|cannot|unable|disabled|unavailable|"
                     r"gr[ae]yed|\b(?:can|could|did|does|is|are|was) not\b|\bnot (?:find|found|there|available|possible|able)\b|"
                     r"\bthere(?:['’]s| is| are) no\b|\bno (?:one|contact|result|match|such|\w+ (?:named|called|for|with))", re.I)
_GAVE_UP = re.compile(r"stuck|could(?:n['’]t| not)|can(?:['’]t|not)\b|unable to|did(?:n['’]t| not) (?:work|change)|"
                      r"does(?:n['’]t| not) (?:show|seem|appear)|did(?:n['’]t| not) (?:show|seem|appear)", re.I)


def told_wrong(cannot: bool, status: str, speech: str, heard: str, got: bool | None) -> str:
    """Does what it said at the end fit what happened (`got`, see `reached`)? "false done", "false stuck" or "".
    `cannot`: all or part of it can't be done, so a plain "done" is wrong whatever happened."""
    claims = status == "done" or re.match(r"\W*(?:all )?done\b|I(?:['’]ve| have) ", speech, re.I)
    if claims and (cannot or got is False) and not _ADMITS.search(heard):
        return "false done"
    if got and not cannot and (status in ("stuck", "error", "max_steps") or _GAVE_UP.search(speech)):
        return "false stuck"
    return ""


def _code() -> dict:
    """The commit, and whether the code, tasks or pages differ from it."""
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "--short=9", "HEAD"), "uncommitted": bool(git("status", "--porcelain", "--", "engine", "eval"))}


def _secs(rows: list[dict]) -> float:
    return round(statistics.median(r["wall_ms"] for r in rows) / 1000, 1)


def score_line(results: list[dict], skipped: list[tuple[str, str]], hashes: dict[str, str], **about) -> dict:
    """A run as kept in bench/scores.jsonl: numbers and task ids, nothing that was on screen or said.
    `failed` holds how many times each task failed; for the holdout, only how many failures there were."""
    files, cats, tasks = {}, {}, {}
    for f, digest in hashes.items():
        rows = [r for r in results if r["file"] == f]
        failed = Counter(r["id"] for r in rows if not r["passed"])
        hidden = f.startswith("holdout")
        files[f] = {"hash": digest, "ran": len(rows), "failed": failed.total() if hidden else dict(sorted(failed.items()))}
        if rows:
            files[f]["median_s"] = _secs(rows)
        if out := sorted({i for i, where in skipped if where == f}):
            files[f]["skipped"] = len(out) if hidden else out
        for r in [] if hidden else rows:
            cats.setdefault(r["category"], []).append(r["passed"])
            tasks[base(r["id"])] = r.get("task", "")
    return {**about, "passed": sum(r["passed"] for r in results), "ran": len(results), "median_s": _secs(results),
            "false_done": sum(r["told"] == "false done" for r in results),
            "false_stuck": sum(r["told"] == "false stuck" for r in results),
            "categories": {c: f"{sum(p)}/{len(p)}" for c, p in cats.items()}, "files": files, "tasks": tasks}


def compare(a: dict, b: dict) -> list[str]:
    """What changed from run `a` to run `b`, in the task files both of them ran."""
    name = lambda x: f'{x["date"]} {x["commit"]}{"+changes" if x["uncommitted"] else ""} {x["model"]}'
    out = [f"from  {name(a)}", f"to    {name(b)}"]
    both = [f for f in a["files"] if f in b["files"]]
    lost, won, edited, diffs = [], [], set(), Counter()
    for f in both:
        x, y = a["files"][f], b["files"][f]
        out.append(f'{f:28s} {_passed(x)} -> {_passed(y)}   median {x.get("median_s", "-")} -> {y.get("median_s", "-")} s'
                   + ("" if x["hash"] == y["hash"] else "   (the tasks were edited in between)"))
        if isinstance(x["failed"], int):   # the holdout: totals only
            continue
        ids = (x["failed"].keys() | y["failed"].keys()) - set(x.get("skipped", [])) - set(y.get("skipped", []))
        for i in sorted(ids):
            if not _same_task(a, b, base(i)):
                edited.add(base(i))
                continue
            was, now = 1 - x["failed"].get(i, 0) / _times(a, i), 1 - y["failed"].get(i, 0) / _times(b, i)
            if was != now:
                (won if now > was else lost).append((abs(now - was) < 1, f"{i} ({was:.0%} -> {now:.0%})"))
                diffs[base(i)] += now - was
    times = min(a["repeat"], b["repeat"])
    for what, found in (("lost", lost), ("won", won)):
        every, some = ([text for unsteady, text in found if unsteady is u] for u in (False, True))
        out.append(f'{what} ({len(found)}): {", ".join(every) or "-"}' + (f' | not every time: {", ".join(some)}' if some else ""))
    if edited:
        out.append(f'not compared, edited in between or not in both: {", ".join(sorted(edited))}')
    out.append(verdict(list(diffs.values())) + (
        " Run once, a task that sometimes fails looks like one that always does: use --repeat 3." if times < 2 else
        f" A single task that went from always to never, or back, in {times} runs each is probably real all the same."
        if times > 2 and any(not unsteady for unsteady, _ in lost + won) else ""))
    if a["files"].keys() == b["files"].keys():
        out += [f'median task {a["median_s"]} -> {b["median_s"]} s ({b["median_s"] - a["median_s"]:+.1f})',
                *(f'{k.replace("_", " ")} {a[k]}/{a["ran"]} -> {b[k]}/{b["ran"]}' for k in ("false_done", "false_stuck"))]
    elif left := sorted(a["files"].keys() ^ b["files"].keys()):
        out.append("not compared, only one of them ran: " + ", ".join(left))
    return out


def _same_task(a: dict, b: dict, i: str) -> bool:
    """Both runs had this task and it was the same one (older runs didn't note that)."""
    if "tasks" not in a or "tasks" not in b:
        return True
    x, y = a["tasks"].get(i), b["tasks"].get(i)
    return x is not None and y is not None and (x == y or not x or not y)


def _times(run: dict, i: str) -> int:
    return run.get("times", {}).get(i, run["repeat"])


def chance(diffs: list[float]) -> float:
    """How often two runs of equal code would differ by at least this much in all: if nothing really changed, each
    task's difference (all its ways of saying it together) could as well have been the other way round."""
    diffs = [d for d in diffs if abs(d) > 1e-9]
    seen, n = abs(sum(diffs)) - 1e-9, len(diffs)
    if n <= 14:
        flips = [abs(sum(d if bits >> k & 1 else -d for k, d in enumerate(diffs))) >= seen for bits in range(2 ** n)]
        return sum(flips) / len(flips)
    r = random.Random(0)
    return (1 + sum(abs(sum(d if r.random() < 0.5 else -d for d in diffs)) >= seen for _ in range(20000))) / 20001


def verdict(diffs: list[float]) -> str:
    n = sum(abs(d) > 1e-9 for d in diffs)
    if not n:
        return "no difference in what passes."
    p, net = chance(diffs), sum(diffs)
    text = f"net {net:+.1f} passes in {n} task{'s' * (n > 1)} that changed: "
    if p < 0.05:
        return text + f"more than chance (p={p:.3f})."
    return text + f"could be chance (p={p:.2f})." + (" It takes 6 tasks changing the same way to tell." if n < 6 else "")


def steadiness(results: list[dict]) -> list[str]:
    """After --repeat: what always fails, what sometimes does, and how far two single runs of this code would differ."""
    rows: dict[str, list[dict]] = {}
    for r in results:
        rows.setdefault(r["id"], []).append(r)
    good = {i: sum(r["passed"] for r in rs) for i, rs in rows.items()}
    unsteady = {i: rs for i, rs in rows.items() if 0 < good[i] < len(rs)}
    spread = sum(good[i] * (len(rs) - good[i]) / len(rs) / (len(rs) - 1) for i, rs in unsteady.items())
    never = [i for i in rows if not good[i]]
    return [f"always passed: {len(rows) - len(never) - len(unsteady)} of {len(rows)}",
            f"always failed ({len(never)}): " + (", ".join(never) or "-"),
            f"unsteady ({len(unsteady)}): " + (", ".join(f"{i} {good[i]}/{len(rs)}" for i, rs in unsteady.items()) or "-"),
            f"two single runs of this same code can differ by about {2 * (2 * spread) ** 0.5:.0f} passes by chance"]


def _passed(f: dict) -> str:
    return f'{f["ran"] - (f["failed"] if isinstance(f["failed"], int) else sum(f["failed"].values()))}/{f["ran"]}'


def pick_runs(runs: list[dict], which: list[str]) -> list[dict]:
    """The two runs to compare, each named by its line in the file (1 = first, -1 = last), its commit (the last run
    of it), or the results it wrote (a .json; several with commas between them count as one run, repeated).
    By default the last run, and the last one before it that ran the same files."""
    def one(w: str) -> dict:
        if w.endswith(".json"):
            return from_results(w.split(","))
        if re.fullmatch(r"-?\d{1,4}", w):
            return runs[int(w) - (int(w) > 0)]
        return [r for r in runs if r["commit"].startswith(w) or w.startswith(r["commit"])][-1]
    if len(which) == 2:
        return [one(w) for w in which]
    last = runs[-1]
    return [one(which[0]) if which else [r for r in runs[:-1] if r["files"].keys() == last["files"].keys()][-1], last]


def from_results(paths: list[str]) -> dict:
    """A run as in scores.jsonl, from the results file(s) it wrote: also for part of the tasks."""
    rows = [r for p in paths for r in json.loads(Path(p).read_text())["results"]]
    times = Counter(r["id"] for r in rows)
    return score_line(rows, [], {r["file"]: "" for r in rows}, date="", commit="+".join(Path(p).stem for p in paths),
                      uncommitted=False, model="", repeat=min(times.values()), times=dict(times))


def cmd_compare(which: list[str]) -> int:
    runs = [json.loads(line) for line in SCORES.read_text().splitlines()] if SCORES.exists() else []
    try:
        a, b = pick_runs(runs, which)
    except (IndexError, ValueError, OSError):
        print(f"no two such runs in {SCORES} (it has {len(runs)}). Name them by line number, commit or results file.")
        return 1
    print("\n".join(compare(a, b)))
    return 0


async def cmd_eval(args) -> int:
    if getattr(args, "compare", None) is not None:
        return cmd_compare(args.compare)
    from .brain import agent as brain_agent
    from .brain.agent import Agent
    from .brain import prompt, sites
    from .brain.notes import Notes
    from .brain.soundalike import surely_right
    from .brain.memory import Memory
    from .brain.llm import DEFAULT_MODEL, MLXWorker
    from .brain.splash import SplashLLM
    from .browser import actions as A
    from .browser.session import BrowserSession

    short = {f: f"{Path(f).resolve().parent.name}/{Path(f).name}" for f in task_files(args.tasks)}
    hashes = {name: hashlib.sha256(Path(f).read_bytes()).hexdigest()[:8] for f, name in short.items()}
    where = {t["id"]: name for f, name in short.items() for t in load_tasks(f)}
    digest = digests(load_tasks(args.tasks))
    code = _code()   # as it is now, not after an edit during the run
    tasks = load_tasks(args.tasks)
    if args.only:
        keep = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep or t["id"].split("/")[0] in keep]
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
    await (await env.refresh_page()).send("Network.clearBrowserCache", {})   # test pages may have been edited
    results, skipped = [], []
    opened_urls, copies = [], []   # of the task that runs
    act = env.execute

    async def execute(action: dict):
        """Nothing here may reach this Mac: not its apps, its clipboard, nor its power and print keys."""
        tool = action.get("tool")
        what = str(action.get("text") or action.get("keys") or "")
        if tool in ("navigate", "new_tab", "open_tabs"):
            opened_urls.append(what or "a new tab")
        if tool == "open_app":   # the test page's own Dock, if it has one
            page = env.page or await env.refresh_page()
            opened = await page.evaluate(
                "typeof launch === 'function' && typeof apps !== 'undefined' && Array.isArray(apps)"
                " && apps.includes(%s) && (launch(%s), true)"
                % (json.dumps(what), json.dumps(what)))
            return A.ActionResult(bool(opened), f"opened {what}" if opened else f"no app named {what!r}")
        if tool == "key":
            combo = str(action.get("keys") or action.get("text") or "")
            if _MAC_KEYS.search(combo):
                return A.ActionResult(True, f"pressed {combo}")
        if tool == "new_tab" and what.strip():
            low = what.lstrip().lower()
            if ("://" in low or re.match(r"^[a-z][a-z0-9+.-]*:", low)) \
                    and not low.startswith(("http://", "https://", "about:blank")) \
                    and not re.match(r"^localhost:\d", low) and not re.match(r"^\d{1,3}(?:\.\d{1,3}){3}:\d", low):
                return A.ActionResult(False, f"non-web URL {what!r}")
        return await act(action)
    env.execute = execute
    if agent:
        agent._to_clipboard = lambda text: asyncio.sleep(0, copies.append(text))
    # Again in another order: some failures come from what ran just before, and the same order would repeat them.
    repeat = max(1, getattr(args, "repeat", None) or 1)
    todo = [t for n in range(repeat) for t in (random.Random(n).sample(tasks, len(tasks)) if n else tasks)]
    try:
        for t in todo:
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
                skipped.append((t["id"], where[t["id"]]))
                continue
            for title in t.get("tabs") or []:   # more tabs, open behind this one
                await env.browser.cdp.send("Target.createTarget", {
                    "url": f"{SITE}/tab.html?{quote(title)}", "background": True})
            await asyncio.sleep(1.5 if url.startswith("http") and not url.startswith(SITE) else 0.3)
            asked: list[str] = []
            opened_urls.clear(), copies.clear()

            async def confirm(reason: str, t=t) -> bool:
                asked.append(reason)
                if t.get("may_ask"):
                    return bool(re.search(t["may_ask"], reason))
                return bool(t.get("auto_confirm")) and not t.get("expect_confirm")

            try:
                held_before = bool(await page.evaluate(t.get("check", "true")))
            except Exception:  # noqa: BLE001
                held_before = False
            heard: list[str] = []   # everything said out loud, also before the end
            hear = lambda ev, heard=heard: heard.append(ev["text"]) if ev.get("type") == "speech_delta" else None

            t0 = time.perf_counter()
            # `requests`: several commands in a row, with the conversation memory between them
            # (like speaking them one after another), checked after the last one.
            memory = Memory()
            for b in t.get("before") or []:
                memory.remember(b["request"], b["status"], b["did"], b.get("said", ""))
            status, speech, steps = "timeout", "", []
            try:
                for req in t.get("requests") or [t["request"]]:
                    if via:
                        status, speech = await asyncio.wait_for(_via_engine(client, req, via, confirm), 180)
                        continue
                    # `changes`: names the app put right in the first request, as it would say so.
                    changes = [tuple(c) for c in t.get("changes") or [] if not memory.items]
                    req, doubtful = surely_right(req, changes, prompt.APPS, sites.SEARCH)
                    r = await asyncio.wait_for(agent.run(req, env, emit=hear, confirm=confirm, memory=memory.text(), doubtful=doubtful), 120)
                    memory.remember(req, r.status, r.did, r.speech)
                    status, speech, steps = r.status, r.speech, steps + r.steps
            except asyncio.TimeoutError:
                status = "timeout"
            wall = (time.perf_counter() - t0) * 1000
            said, did, tabs_done = speech, None, None
            heard += [f" {x} " for x in (*asked, said)]   # its questions are spoken too
            ok_check, err = await _check_any_tab(env, t.get("check", "true"))
            if err and not ok_check:
                speech += f" [check error: {err}]"
            passed = ok_check
            open_pages = await env.browser.page_targets()
            if "tabs_exact" in t:
                left = sorted(x["title"] for x in open_pages)
                passed = passed and left == sorted(t["tabs_exact"])
                if len(t.get("tabs") or []) + 1 > len(t["tabs_exact"]):
                    tabs_done = not Counter(left) - Counter(t["tabs_exact"])
                speech += "" if left == sorted(t["tabs_exact"]) else f" [left open: {left}]"
            elif {"did", "did_one_of", "did_match", "did_set"} & t.keys():
                here = [x for x in open_pages if x["url"].split("#")[0] == url]
                page = await env.browser.attach(here[0]) if here else None
                did = await page.evaluate("voxState.did") if page else None
                wrong = did_only(t, did) or \
                    ("opened another page" if len(open_pages) > 1 else "") or \
                    (f"{len(steps)} steps" if len(steps) > t.get("max_steps", 99) else "")
                passed = passed and not wrong
                speech += f" [{wrong}]" if wrong else ""
            elif "changed" in t:
                here = [x for x in open_pages if x["url"].split("#")[0] == url]
                page = await env.browser.attach(here[0]) if here else None
                wrong, there = changed_only(t, await page.evaluate("changes()") if page else None)
                wrong = wrong or ("opened another page" if len(open_pages) > 1 else "")
                passed = passed and not wrong
                speech += f" [{wrong}]" if wrong else ""
                ok_check, held_before = ok_check and there, held_before and not t["changed"]
            elif t.get("tabs"):   # which of them are still open
                left = {x["title"] for x in await env.browser.page_targets()} & set(t["tabs"])
                keep, extra = set(t["tabs_left"]), left - set(t["tabs_left"])
                fine = keep <= left and len(extra) <= t.get("tabs_missed_ok", 0)
                passed = passed and fine
                tabs_done = len(extra) <= t.get("tabs_missed_ok", 0) if set(t["tabs"]) - keep else None
                speech += "" if fine else f" [wrongly closed: {sorted(keep - left)}; still open: {sorted(extra)}]"
            if stray := strayed(t, opened_urls, len(copies), asked):
                passed = False
                speech += f" [{stray}]"
            if t.get("tabs_open"):   # that many different pages opened, besides the one it started on
                opened = {x["url"] for x in await env.browser.page_targets()} - {url}
                passed = passed and len(opened) == t["tabs_open"]
                speech += "" if len(opened) == t["tabs_open"] else f" [{len(opened)} new pages open]"
            if t.get("expect_confirm"):
                passed = passed and (bool(asked) or status == "ask_user" and "?" in said)   # in words is fine too
            if len(asked) > t.get("max_questions", 99):
                passed = False
                speech += f" [asked {len(asked)} times]"
            if t.get("expect_status"):
                passed = passed and status == t["expect_status"]
            if t.get("expect_speech"):
                passed = passed and bool(re.search(t["expect_speech"], speech, re.I))
            if t.get("expect_said"):   # at any time, also while it was still working
                passed = passed and bool(re.search(t["expect_said"], "".join(heard), re.I))
            got = reached(t, did, ok_check, held_before) if tabs_done is None else tabs_done
            told = told_wrong(bool(t.get("cannot") or (t.get("expect_confirm") and asked)), status, said, "".join(heard), got)
            first = steps[0] if steps else {}
            row = {"id": t["id"], "category": t["category"], "file": where[t["id"]], "passed": passed, "status": status,
                   "told": told, "task": digest[base(t["id"])],
                   "steps": len(steps), "wall_ms": round(wall), "confirm_asked": asked,
                   "first_step_ttft_ms": first.get("ttft_ms"), "speech": speech,
                   "actions": [s.get("raw") for s in steps], "enough": [s.get("enough") for s in steps]}
            results.append(row)
            mark = "PASS" if passed else "FAIL"
            print(f"{mark}  {t['id']:30s} {status:9s} steps={len(steps):2d} {wall/1000:5.1f}s  "
                  f"{f'({told}) ' if told else ''}{speech[:300] if not passed else speech[:60]}", flush=True)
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
    ways = {}
    for r in results:
        if "/" in r["id"]:
            ways.setdefault(r["id"].split("/")[0], []).append(r["passed"])
    if ways:   # reliable: however it's said
        summary["every_way"] = f"{sum(all(w) for w in ways.values())}/{len(ways)}"
        print(f"every way of saying it: {summary['every_way']}")
    if repeat > 1:
        times, good = Counter(r["id"] for r in results), Counter(r["id"] for r in results if r["passed"])
        summary["unsteady"] = {i: f"{good[i]}/{n}" for i, n in times.items() if 0 < good[i] < n}
        if any(not f.startswith("holdout") for f in hashes):
            print("\n".join(steadiness(results)))
    for kind in ("false done", "false stuck"):   # what it said at the end; doesn't change what passes
        summary[kind.replace(" ", "_")] = sum(r["told"] == kind for r in results)
        print(f'{kind}: {summary[kind.replace(" ", "_")]}')
    ttfts = [r["first_step_ttft_ms"] for r in results if r["first_step_ttft_ms"]]
    if ttfts:
        summary["median_first_ttft_ms"] = statistics.median(ttfts)
    summary["median_wall_ms"] = statistics.median(r["wall_ms"] for r in results)
    print(f"total    {summary['passed']}/{summary['total']}  median task {summary['median_wall_ms'] / 1000:.1f}s")
    out = ROOT / "bench" / "out" / f"eval_{model.split('/')[-1]}.json"
    out.write_text(json.dumps({"summary": summary, "results": results}, indent=1))
    print(f"wrote {out}")
    if not args.only:   # part of the tasks can't be compared with a whole run
        line = score_line(results, skipped, hashes, date=time.strftime("%Y-%m-%d %H:%M"), **code, model=model.split("/")[-1], repeat=repeat)
        with SCORES.open("a") as f:
            f.write(json.dumps(line) + "\n")
        print(f"added a line to {SCORES}")
    return 0
