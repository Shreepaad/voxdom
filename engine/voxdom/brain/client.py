"""`voxdom ask`: run the agent on a typed request.

With --local the model loads in-process (slow start, good for testing);
otherwise the request goes to a running `voxdom engine` over its socket.
"""
from __future__ import annotations

import asyncio
import json
import sys


def _printer(event: dict) -> None:
    t = event.get("type")
    if t == "action_planned":
        print(f"  → {json.dumps(event['action'])}", flush=True)
    elif t == "action_result":
        print(f"    {'ok' if event['ok'] else 'FAILED'}: {event['detail']}", flush=True)
    elif t == "speech_delta":
        print(event["text"], end="", flush=True)
    elif t == "speech_end":
        print(flush=True)
    elif t == "state" and event.get("state") == "thinking":
        print(f"[step {event.get('step')}]", flush=True)
    elif t == "confirm_request":
        print(f"  ⚠ needs confirmation: {event['reason']}", flush=True)


async def cmd_ask(args) -> int:
    request = " ".join(args.request)
    if args.local:
        return await _ask_local(request, args)
    from ..ipc.client import EngineClient
    try:
        c = await EngineClient.connect()
    except OSError:
        print("engine not running; start it with `voxdom engine` or use --local", file=sys.stderr)
        return 1
    async for event in c.ask(request, auto_confirm=args.yes, target=args.target, app=args.app):
        _printer(event)
        if event.get("type") == "confirm_request" and not args.yes:
            ans = await asyncio.to_thread(input, "    confirm? [y/N] ")
            await c.confirm(ans.strip().lower() in ("y", "yes"))
        if event.get("type") == "agent_done":
            print(f"[{event['status']}] {event.get('speech', '')}")
            break
    await c.close()
    return 0


async def _ask_local(request: str, args) -> int:
    from ..browser.session import BrowserSession
    from .agent import Agent
    from .llm import DEFAULT_MODEL, MLXWorker
    from .splash import SplashLLM

    worker = MLXWorker.get()
    llm = await asyncio.wrap_future(worker.submit(SplashLLM, args.model or DEFAULT_MODEL))
    agent = Agent(llm, worker=worker)
    await agent.warm()
    env = await BrowserSession.connect()

    async def confirm(reason: str) -> bool:
        if args.yes:
            return True
        ans = await asyncio.to_thread(input, f"    confirm {reason}? [y/N] ")
        return ans.strip().lower() in ("y", "yes")

    try:
        r = await agent.run(request, env, emit=_printer, confirm=confirm)
        print(f"[{r.status}] {r.speech}  ({r.timings['total_ms']} ms, {len(r.steps)} steps)")
        for s in r.steps:
            print(f"   step {s.get('step')}: ttft {s.get('ttft_ms')} ms, gen {s.get('gen_ms')} ms, "
                  f"snapshot {s.get('snapshot_ms')} ms, {s.get('prompt_tokens')} tok ({s.get('cached_tokens')} cached)")
    finally:
        await env.close()
    return 0
