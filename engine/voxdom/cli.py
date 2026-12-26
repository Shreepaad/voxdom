"""voxdom command line.

  voxdom dump [--json]             pruned tree of the active Chrome tab
  voxdom do click 12               run one action against the last dump
  voxdom do type 5 "Q3 Results"
  voxdom do key Meta+Alt+M
  voxdom fixture save NAME         save the raw tree for tests
  voxdom ask "add a new slide"     run the agent (needs `voxdom engine` running, or --local)
  voxdom engine                    start the inference engine server
  voxdom eval                      run the eval suite
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path


def _print_tree(tree, as_json: bool) -> None:
    if as_json:
        print(json.dumps(tree.to_json(), indent=1))
        return
    text = tree.text()
    print(text)
    print(f"\n--- {len(tree.elements)} elements · ~{len(text) // 4} tokens · "
          f"fetch {tree.timings.get('fetch_ms')} ms · prune {tree.timings.get('prune_ms')} ms",
          file=sys.stderr)


async def cmd_dump(args) -> int:
    from .browser.session import BrowserSession
    s = await BrowserSession.connect()
    try:
        tree = await s.snapshot()
        s.save_state()
        _print_tree(tree, args.json)
    finally:
        await s.close()
    return 0


async def cmd_do(args) -> int:
    from .browser.actions import ActionError
    from .browser.session import BrowserSession
    from .safety.guard import Guard
    s = await BrowserSession.connect()
    try:
        await s.refresh_page()
        if s.load_state() is None and args.tool in ("click", "type", "select"):
            print("run `voxdom dump` first", file=sys.stderr)
            return 1
        rest = args.args
        action: dict = {"tool": args.tool}
        if args.tool in ("click", "double_click", "select", "type") and rest and rest[0].isdigit():
            action["element_id"] = int(rest[0])
            rest = rest[1:]
        if args.tool == "key":
            action["keys"] = " ".join(rest)
        else:
            action["text"] = " ".join(rest)
        action["clear"] = args.clear
        action["submit"] = args.submit
        verdict = Guard().check(action, s.tree)
        if verdict.needs_confirmation:
            ans = input(f"Confirm: {verdict.reason}? [y/N] ").strip().lower()
            if ans not in ("y", "yes"):
                print("cancelled")
                return 1
        if verdict.blocked:
            print(f"blocked: {verdict.reason}", file=sys.stderr)
            return 1
        t0 = time.perf_counter()
        try:
            r = await s.execute(action)
        except ActionError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(f"{'ok' if r.ok else 'failed'}: {r.detail} ({(time.perf_counter() - t0) * 1000:.0f} ms)")
        return 0 if r.ok else 1
    finally:
        await s.close()


async def cmd_fixture(args) -> int:
    from .browser.cdp import Browser
    from .browser.tree import fetch_raw, save_raw
    b = await Browser.connect()
    try:
        page = await b.active_page()
        raw = await fetch_raw(page)
        out = Path(args.dir) / f"{args.name}.json.gz"
        out.parent.mkdir(parents=True, exist_ok=True)
        save_raw(raw, str(out))
        print(f"saved {out} ({out.stat().st_size // 1024} KB) from {raw['url']}")
    finally:
        await b.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="voxdom", description="Local voice copilot")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("dump", help="print the pruned tree of the active tab")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("do", help="run one action")
    p.add_argument("tool", choices=["click", "double_click", "type", "key", "scroll", "navigate", "back",
                                    "select", "menu_search", "new_tab", "switch_tab"])
    p.add_argument("args", nargs="*")
    p.add_argument("--clear", action="store_true", help="type: clear the field first")
    p.add_argument("--submit", action="store_true", help="type: press Enter afterwards")

    p = sub.add_parser("fixture", help="save the raw tree of the active tab")
    p.add_argument("action", choices=["save"])
    p.add_argument("name")
    p.add_argument("--dir", default=str(Path(__file__).resolve().parent.parent / "tests" / "fixtures"))

    p = sub.add_parser("ask", help="run the agent on a typed request")
    p.add_argument("request", nargs="+")
    p.add_argument("--local", action="store_true", help="load the model in-process instead of using the engine")
    p.add_argument("--model", default=None)
    p.add_argument("--yes", action="store_true", help="auto-confirm guarded actions (testing only)")
    p.add_argument("--app", default=None, help="native: bring this app to the front and act in it")
    p.add_argument("--target", default="auto", choices=["auto", "browser", "native"])

    p = sub.add_parser("engine", help="run the engine server (models stay loaded)")
    p.add_argument("--model", default=None)
    p.add_argument("--no-speech", action="store_true", help="don't speak replies")
    p.add_argument("--no-vision", action="store_true", help="disable the vision fallback")

    p = sub.add_parser("eval", help="run the eval suite")
    p.add_argument("--model", default=None)
    p.add_argument("--tasks", default=None, help="glob of task files")
    p.add_argument("--only", default=None, help="comma-separated task ids")
    p.add_argument("--repeat", type=int, default=1, metavar="N", help="run every task N times, and say which are unsteady")
    p.add_argument("--compare", nargs="*", default=None, metavar="RUN",
                   help="run nothing: show what changed between two runs in bench/scores.jsonl, and whether that is more "
                        "than chance; each a line number, a commit, or results .json files joined by commas (default: the "
                        "last run and the one before it with the same task files)")
    p.add_argument("--via-engine", default=None, metavar="APP",
                   help="send tasks to the running Voxdom, acting in APP through accessibility (e.g. \"Google Chrome\")")

    args = ap.parse_args(argv)
    if args.cmd == "dump":
        return asyncio.run(cmd_dump(args))
    if args.cmd == "do":
        return asyncio.run(cmd_do(args))
    if args.cmd == "fixture":
        return asyncio.run(cmd_fixture(args))
    if args.cmd == "ask":
        from .brain.client import cmd_ask
        return asyncio.run(cmd_ask(args))
    if args.cmd == "engine":
        import os
        # Fully local: never contact the model hub once weights are downloaded.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from .ipc.server import cmd_engine
        return asyncio.run(cmd_engine(args))
    if args.cmd == "eval":
        from .evals import cmd_eval
        return asyncio.run(cmd_eval(args))
    return 1


if __name__ == "__main__":
    sys.exit(main())
