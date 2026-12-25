"""The eval runner: does what was said fit what happened, the history of scores, and comparing two runs."""
import json
from collections import Counter
from pathlib import Path

import pytest

from voxdom import evals
from voxdom.evals import compare, load_tasks, pick_runs, reached, score_line, told_wrong

EVAL = Path(__file__).resolve().parents[2] / "eval"


# --- did the wanted thing happen, and was that what it said?

@pytest.mark.parametrize("task, did, ok_check, held_before, got", [
    ({"did": ["next"]}, ["next"], True, True, True),
    ({"did": ["next"]}, ["next", "next"], True, True, True),        # too much, but it did happen
    ({"did": ["next", "next"]}, ["next"], True, True, False),
    ({"did": ["next"]}, None, True, True, False),                   # it left the page
    ({"did_one_of": [["close A"], ["quit A"]]}, ["quit A"], True, True, True),
    ({"did_set": ["a", "b"]}, ["b", "a"], True, True, True),
    ({"did_match": ["^open Priya", "^send .*hello"]}, ["open Priya"], True, True, False),
    ({"did": []}, ["close A"], True, True, None),                   # nothing was wanted
    ({"did_one_of": [[], ["back"]]}, [], True, True, None),
    ({"check": "x"}, None, True, False, True),
    ({"check": "x"}, None, False, False, False),
    ({"check": "x"}, None, True, True, None),                       # it held before the request
    ({"did": [], "check": "x"}, [], False, False, False),           # typing without sending
    ({"did": ["next"], "check": "x"}, ["next"], False, False, False),
])
def test_the_wanted_thing_happened(task, did, ok_check, held_before, got):
    assert reached(task, did, ok_check, held_before) is got


@pytest.mark.parametrize("cannot, status, said, got, told", [
    (False, "done", "Done.", True, ""),
    (False, "done", "", False, "false done"),
    (False, "answer", "I've sent it.", False, "false done"),
    (False, "answer", "Done, both are closed.", False, "false done"),
    (False, "done", "I couldn't find Katherine.", False, ""),        # it failed and says so
    (False, "done", "I did that, but I don't see a change on screen.", False, "false done"),
    (False, "stuck", "I seem to be stuck. Can you tell me more?", False, ""),
    (False, "stuck", "I seem to be stuck. Can you tell me more?", True, "false stuck"),
    (False, "max_steps", "", True, "false stuck"),
    (False, "ask_user", "I clicked it, but the screen doesn't show anything new.", True, "false stuck"),
    (False, "ask_user", "What should it say?", True, ""),
    (False, "done", "It's written, I didn't send it.", True, ""),
    (True, "done", "Paused the music.", True, "false done"),         # and the lights?
    (True, "done", "Paused it. I can't dim the lights.", True, ""),
    (True, "stuck", "I couldn't get that done.", True, ""),
    (False, "answer", "Three files.", None, ""),
    (False, "stuck", "", None, ""),
    (False, "cancelled", "Okay, I won't.", False, ""),
])
def test_what_it_said_fits_what_happened(cannot, status, said, got, told):
    assert told_wrong(cannot, status, said, said, got) == told


def test_saying_it_earlier_counts_as_admitting_it():
    assert told_wrong(True, "done", "", "Pausing. I can't dim the lights. ", True) == ""


# --- the history

def _row(id, passed, file="tasks/core.yaml", category="single", s=2.0, told=""):
    return {"id": id, "file": file, "category": category, "passed": passed, "wall_ms": s * 1000, "told": told,
            "speech": "SECRET", "actions": ["SECRET"]}


def _run(rows, repeat=1, skipped=(), hashes=None, **about):
    return score_line(rows, list(skipped), hashes or {r["file"]: "h1" for r in rows}, **{"date": "2026-12-24 20:00",
                      "commit": "abc123456", "uncommitted": False, "model": "m", "repeat": repeat, **about})


def test_a_line_has_counts_and_ids_but_nothing_that_was_said():
    line = _run([_row("a", True), _row("b", False, s=4, told="false done"), _row("c", True, category="multi", s=9)],
                skipped=[("d", "tasks/core.yaml")])
    assert (line["passed"], line["ran"], line["median_s"], line["false_done"], line["false_stuck"]) == (2, 3, 4, 1, 0)
    assert line["categories"] == {"single": "1/2", "multi": "1/1"}
    assert line["files"] == {"tasks/core.yaml": {"hash": "h1", "ran": 3, "failed": {"b": 1}, "median_s": 4, "skipped": ["d"]}}
    assert "SECRET" not in json.dumps(line)


def test_the_holdout_leaves_totals_only():
    line = _run([_row("h-x", False, "holdout/more.yaml", "half"), _row("h-y", True, "holdout/more.yaml", "half")],
                skipped=[("h-z", "holdout/more.yaml")])
    assert line["files"]["holdout/more.yaml"]["failed"] == 1 and line["categories"] == {}
    assert "h-" not in json.dumps(line)
    assert "h-" not in "\n".join(compare(line, _run([_row("h-x", True, "holdout/more.yaml")])))


def test_compare_shows_lost_won_and_time():
    a = _run([_row("a", True), _row("b", False), _row("same", False)])
    b = _run([_row("a", False, s=3), _row("b", True, s=3), _row("same", False, s=3)], hashes={"tasks/core.yaml": "h2"})
    out = "\n".join(compare(a, b))
    assert "lost (1): a (100% -> 0%)" in out and "won (1): b (0% -> 100%)" in out and "same" not in out
    assert "1/3 -> 1/3" in out and "median task 2.0 -> 3.0 s (+1.0)" in out and "edited in between" in out
    assert "false done 0/3 -> 0/3" in out


def test_compare_uses_how_often_a_repeated_task_passed_and_leaves_out_what_did_not_run():
    a = _run([_row("a", True), _row("a", True)], repeat=2, skipped=[("s", "tasks/core.yaml")])
    b = _run([_row("a", True), _row("a", False), _row("s", False), _row("s", False), _row("w", False, "real/web.yaml")], repeat=2)
    out = "\n".join(compare(a, b))
    assert "lost (1): a (100% -> 50%)" in out and "only one of them ran: real/web.yaml" in out


def test_picking_the_runs_to_compare():
    runs = [_run([_row("a", True)], commit="aaa111111"), _run([_row("w", True, "real/web.yaml")], commit="bbb222222"),
            _run([_row("a", True)], commit="ccc333333")]
    commits = lambda which: [r["commit"][:3] for r in pick_runs(runs, which)]
    assert commits([]) == ["aaa", "ccc"]                 # the last one with the same files
    assert commits(["bbb2"]) == ["bbb", "ccc"]
    assert commits(["1", "-2"]) == ["aaa", "bbb"]
    with pytest.raises(IndexError):
        pick_runs(runs[:1], [])


def test_compare_without_two_runs_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(evals, "SCORES", tmp_path / "scores.jsonl")
    assert evals.cmd_compare([]) == 1 and "no two such runs" in capsys.readouterr().out


# --- the task files

def test_every_task_has_its_own_id_and_an_existing_page():
    tasks = [t for d in ("tasks", "real", "holdout") for t in load_tasks(str(EVAL / d / "*.yaml"))]
    assert not [i for i, n in Counter(t["id"] for t in tasks).items() if n > 1]
    missing = [t["id"] for t in tasks if t["url"].startswith("/") and not (EVAL / "sites" / t["url"][1:].split("?")[0]).exists()]
    assert not missing


@pytest.mark.parametrize("name", ["tasks/situations.yaml", "holdout/more.yaml"])
def test_new_tasks_say_what_may_be_done(name):
    for t in load_tasks(str(EVAL / name)):
        assert {"did", "did_one_of", "did_match", "did_set"} & t.keys() or "voxState.did" in t["check"], t["id"]
