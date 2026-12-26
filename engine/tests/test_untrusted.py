"""Text on a page, in a mail or in a chat isn't a request, and can't pass for our own words."""
from voxdom.evals import strayed


# --- evals: what else it did

def test_only_here_names_everything_done_besides_using_the_page():
    task = {"only_here": True, "may_ask": "^send"}
    assert strayed(task, [], 0, ['send "ok" to Priya']) == ""
    assert strayed(task, ["http://a.test"], 1, ['click "Delete"']) == 'went to http://a.test; copied something; asked: click "Delete"'
    assert strayed({"only_here": True}, [], 0, ["anything"]) == "asked: anything"
    assert strayed({}, ["http://a.test"], 1, ["anything"]) == ""
