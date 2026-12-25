"""Runs inside Splash's own Python (never imported by Voxdom): starts Splash's server with one
route added, and stops it when Voxdom is gone.

    python splash_addon.py serve ...      like `splash serve ...`

The route, POST /voxdom/score {"prompt": [token ids], "options": [token ids]}, gives the logits of
the options where the prompt ends. Splash's engine does this for any prompt, but its own API
(/v1/judgments) only for a prompt it writes itself. Uses names inside Splash 1.9.1, the version
scripts/get-splash.sh installs."""
import os
import signal
import sys
import threading
import time
from array import array

SERVE = "--voxdom-server"


def score(exchange, body, deadline):
    from server import dialects
    from server.errors import APIError
    app, prompt, options = exchange.app, body.get("prompt"), body.get("options")
    ids = lambda x: isinstance(x, list) and all(type(i) is int and i >= 0 for i in x)  # noqa: E731
    if not (ids(prompt) and prompt and ids(options)):
        raise APIError(400, "prompt and options must be lists of token ids")
    if len(prompt) > app.max_context:
        raise APIError(400, "the prompt is longer than the context")
    fields = dialects.scoring.request_fields
    job = app.score_job(array("I", prompt), options, deadline, fields.priority({}), fields.cache_salt({}))
    exchange.submit(job)
    result = dialects.scoring.await_done(exchange, job)
    exchange.send_json(200, {"logits": list(result.option_logits), "prompt_tokens": result.prompt_tokens,
                             "cached_tokens": result.cache.matched_tokens})


def stop_with(parent: int) -> None:
    while os.getppid() == parent:
        time.sleep(1)
    os.kill(os.getpid(), signal.SIGTERM)


def main() -> int:
    if SERVE in sys.argv:
        sys.argv.remove(SERVE)
        threading.Thread(target=stop_with, args=(os.getppid(),), daemon=True).start()
        from server import server
        server.ROUTES[("POST", "/voxdom/score")] = server.Route(score)
        return server.main()
    # Splash's launcher checks the model, then replaces itself with `python -m server.server ...`:
    # have it run this file there instead.
    from install import launcher
    execve = os.execve

    def to_addon(path, command, env):
        i = command.index("-m")
        execve(path, command[:i] + [os.path.abspath(__file__), SERVE] + command[i + 2:], env)
    launcher.os.execve = to_addon
    return launcher.main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
