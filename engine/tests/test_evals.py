"""The eval runner: does what was said fit what happened, the history of scores, and comparing two runs."""
import json
import random
import re
from collections import Counter
from pathlib import Path

import pytest

from voxdom import evals
from voxdom.evals import chance, changed_only, compare, digests, load_tasks, pick_runs, reached, score_line, steadiness, told_wrong, verdict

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

def _row(id, passed, file="tasks/core.yaml", category="single", s=2.0, told="", task="t1"):
    return {"id": id, "file": file, "category": category, "passed": passed, "wall_ms": s * 1000, "told": told, "task": task,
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
    a = _run([_row("a", True), _row("b", False), _row("as-before", False)])
    b = _run([_row("a", False, s=3), _row("b", True, s=3), _row("as-before", False, s=3)], hashes={"tasks/core.yaml": "h2"})
    out = "\n".join(compare(a, b))
    assert "lost (1): a (100% -> 0%)" in out and "won (1): b (0% -> 100%)" in out and "as-before" not in out
    assert "1/3 -> 1/3" in out and "median task 2.0 -> 3.0 s (+1.0)" in out and "edited in between" in out
    assert "false done 0/3 -> 0/3" in out


def test_compare_uses_how_often_a_repeated_task_passed_and_leaves_out_what_did_not_run():
    a = _run([_row("a", True), _row("a", True)], repeat=2, skipped=[("s", "tasks/core.yaml")])
    b = _run([_row("a", True), _row("a", False), _row("s", False), _row("s", False), _row("w", False, "real/web.yaml")], repeat=2)
    out = "\n".join(compare(a, b))
    assert "lost (1): - | not every time: a (100% -> 50%)" in out and "only one of them ran: real/web.yaml" in out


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


def test_only_the_same_task_is_compared():
    a = _run([_row("a", True), _row("b", True), _row("c", True)])
    b = _run([_row("a", False), _row("b", False, task="t2"), _row("c", True), _row("new/1", False)])
    out = "\n".join(compare(a, b))
    assert "lost (1): a " in out and "edited in between or not in both: b, new" in out
    del a["tasks"]   # a run from before this was noted
    assert "lost (3): a " in "\n".join(compare(a, b))


def test_a_task_counts_as_edited_when_its_words_check_or_page_change_but_not_its_steps_by_hand(tmp_path, monkeypatch):
    monkeypatch.setattr(evals, "ROOT", tmp_path)
    (tmp_path / "eval" / "sites").mkdir(parents=True)
    page = tmp_path / "eval" / "sites" / "p.html"
    page.write_text("one")
    t = {"id": "x/1", "url": "/p.html?a", "request": "go", "check": "1"}
    was = digests([t])
    assert list(was) == ["x"] and digests([t | {"by_hand": ["click Go"]}]) == was
    assert digests([t | {"request": "go on"}]) != was and digests([t | {"check": "2"}]) != was
    page.write_text("two")
    assert digests([t]) != was


# --- more than chance?

def test_the_chance_of_a_difference():
    assert chance([]) == chance([1]) == chance([1, -1]) == 1
    assert chance([1] * 5) == 2 / 32 and chance([1] * 6) == 2 / 64
    assert chance([1] * 5 + [-1]) == 14 / 64                     # as the sign test
    assert chance([1] * 20) < 0.001 and chance([1, -1] * 10) > 0.9
    assert "It takes 6 tasks" in verdict([1] * 5) and "more than chance" in verdict([1] * 6)
    assert verdict([]) == verdict([0.0]) == "no difference in what passes."


def test_two_runs_of_equal_code_are_seldom_called_different():
    r = random.Random(1)
    alarms = 0
    for _ in range(400):   # 60 steady tasks and 14 that pass some of the time, three times each
        p = [1.0] * 60 + [0.2, 0.5, 0.5, 0.7, 0.7, 0.8, 0.9] * 2
        runs = [[sum(r.random() < x for _ in range(3)) / 3 for x in p] for _ in "ab"]
        alarms += chance([y - x for x, y in zip(*runs)]) < 0.05
    assert alarms / 400 < 0.07


def test_one_task_that_changed_for_good_is_worth_a_look_even_if_the_total_could_be_chance():
    a, b = (_run([_row("a", ok) for _ in range(3)] + [_row("b", True)] * 3, repeat=3) for ok in (True, False))
    out = "\n".join(compare(a, b))
    assert "could be chance" in out and "always to never, or back, in 3 runs each is probably real" in out


def test_the_ways_of_saying_one_thing_are_not_counted_as_separate_proof():
    a = _run([_row(f"t/{i}", False) for i in range(8)])
    b = _run([_row(f"t/{i}", True) for i in range(8)])
    assert "net +8.0 passes in 1 task that changed: could be chance (p=1.00)" in "\n".join(compare(a, b))


def test_after_repeats_what_always_fails_is_told_from_what_sometimes_does():
    rows = [_row(i, ok) for i, oks in {"good": (1, 1, 1), "bad": (0, 0, 0), "shaky": (1, 0, 1)}.items() for ok in oks]
    out = steadiness([r | {"passed": bool(r["passed"])} for r in rows])
    assert out[:3] == ["always passed: 1 of 3", "always failed (1): bad", "unsteady (1): shaky 2/3"] and "about 2 passes" in out[3]


def test_results_files_can_be_compared_and_put_together(tmp_path):
    def file(name, rows):
        (tmp_path / name).write_text(json.dumps({"results": rows}))
        return str(tmp_path / name)
    a, b = file("a.json", [_row("x", True), _row("y", True)]), file("b.json", [_row("x", False), _row("y", True)])
    first, both = pick_runs([], [a, f"{a},{b}"])
    assert "x (100% -> 50%)" in "\n".join(compare(first, both)) and both["repeat"] == 2


# --- the task files

@pytest.mark.parametrize("want, changes, wrong, there", [
    ({"a": 1}, {"a": 1}, False, True),
    ({"a": 1}, {}, True, False),
    ({"a": 1}, {"a": 1, "b": 2}, True, True),        # it happened, but so did something else
    ({"a": True}, {"a": 1}, True, False),
    ({"a": "/^7:00/"}, {"a": "7:00 PM"}, False, True),
    ({"a": "/x/"}, {"a": None}, True, False),
    ({"a": None}, {"a": None}, False, True),         # gone, as asked
    ({}, {}, False, True),
    ({}, {"a": 1}, True, True),
    ({"a": 1}, None, True, False),                   # it left the page
])
def test_only_the_wanted_changes(want, changes, wrong, there):
    said, got = changed_only({"changed": want}, changes)
    assert bool(said) is wrong and got is there


def test_every_task_has_its_own_id_and_an_existing_page():
    tasks = [t for d in ("tasks", "real", "holdout") for t in load_tasks(str(EVAL / d / "*.yaml"))]
    assert not [i for i, n in Counter(t["id"] for t in tasks).items() if n > 1]
    missing = [t["id"] for t in tasks if t["url"].startswith("/") and not (EVAL / "sites" / t["url"][1:].split("?")[0]).exists()]
    assert not missing


@pytest.mark.parametrize("name", ["tasks/situations.yaml", "tasks/everyday.yaml", "holdout/more.yaml"])
def test_new_tasks_say_what_may_be_done(name):
    for t in load_tasks(str(EVAL / name)):
        assert {"did", "did_one_of", "did_match", "did_set", "changed"} & t.keys() or "voxState.did" in t["check"], t["id"]


def test_the_pickup_price_may_be_said_after_the_total():
    want = next(t["expect_said"] for t in evals.load_tasks(str(evals.ROOT / "eval" / "tasks" / "everyday.yaml")) if t["id"] == "eat-how-much/1")
    ok = lambda said: bool(re.search(want, said, re.I))
    assert ok("With pickup, the total is $9.")
    assert ok("The total is $12, which includes $3 for delivery. Without delivery, the cost would be $9.")
    assert not ok("It would be $12, $9 for the pie and delivery.")
