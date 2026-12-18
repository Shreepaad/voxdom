"""Whole screen vs earlier screen + changes, and stable element numbers."""
from voxdom.brain import screenview
from voxdom.brain.screenview import ScreenView, diff_lines
from voxdom.native.session import NativeTree
from test_agent_loop import el, run, FakeEnv


def page(*rows, field="", extra_top=None):
    """A big page: a search field, optional new element at the top, then many rows."""
    els, lines, i = [], ['App: Brave Browser | Window: "Inbox"'], 1
    if extra_top:
        els.append(el(i, "button", extra_top)); lines.append(f'[{i}] button "{extra_top}"'); i += 1
    els.append(el(i, "textbox", "Search")); lines.append(f'[{i}] textbox "Search" value="{field}"'); i += 1
    for r in rows:
        lines.append(f"{r}: a message about things " + "lorem ipsum " * 6)
        els.append(el(i, "button", f"Reply {r}")); lines.append(f'[{i}] button "Reply {r}"'); i += 1
    return NativeTree("Brave Browser", "Inbox", lines, {e.id: e for e in els})


ROWS = [f"Person {n}" for n in range(1, 40)]


def test_small_change_shows_changes_only():
    v = ScreenView()
    t1 = page(*ROWS)
    text, changes = v.show(t1)
    assert changes is None and text == t1.text()
    t2 = page(*ROWS, field="lichen")
    text, changes = v.show(t2)
    assert text == t1.text()                         # the screen already read, unchanged
    assert 'now: [1] textbox "Search" value="lichen"' in changes


def test_numbers_stay_stable_when_an_element_is_added_above():
    v = ScreenView()
    t1 = page(*ROWS)
    v.show(t1)
    t2 = page(*ROWS, extra_top="Dismiss")          # every real id below shifts by one
    _, changes = v.show(t2)
    assert f'[{v.next_id - 1}] button "Dismiss"' in changes
    reply5 = next(e for e in t1.elements.values() if e.name == "Reply Person 5")
    real = v.real_id(t2, reply5.id)                 # the model still says the old number...
    assert t2.find(real).name == "Reply Person 5"   # ...and it reaches the same button
    assert real == reply5.id + 1


def test_big_change_or_new_page_shows_the_whole_screen():
    v = ScreenView()
    v.show(page(*ROWS))
    text, changes = v.show(page(*[f"Other {n}" for n in range(1, 40)]))
    assert changes is None and "Other 1" in text
    assert diff_lines("Page: a\nx", "Page: b\nx") is None


def test_small_screens_are_always_whole(monkeypatch):
    v = ScreenView()
    small = NativeTree("Notes", "w", ["[1] button \"A\""], {1: el(1, "button", "A")})
    v.show(small)
    assert v.show(small)[1] is None


def test_agent_clicks_the_right_element_with_shifted_numbers():
    t1 = page(*ROWS)
    reply5 = next(e for e in t1.elements.values() if e.name == "Reply Person 5")

    def change(e, a):
        e.tree = page(*ROWS, extra_top="Dismiss")
    env = FakeEnv(t1, change)
    first = f"click {next(e.id for e in t1.elements.values() if e.name == 'Search')}\n"
    res, llm = run([first, f"why: reply to 5\nclick {reply5.id}\n", "why: x\ndone\n"], env)
    assert "Screen now: the Screen above with these changes" in llm.prompts[1]
    assert res.steps[1]["changes_only"]
    clicked = env.done[1]["element_id"]
    assert env.tree.find(clicked).name == "Reply Person 5"
