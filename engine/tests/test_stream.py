from voxdom.brain.schema import format_output, parse_action
from voxdom.brain.stream import StreamParser


def run(text, size=3):
    p = StreamParser()
    events = []
    for i in range(0, len(text), size):
        events += p.feed(text[i:i + size])
    return p, events


def test_action_fires_when_its_line_ends():
    p, events = run('why: Reply is [5].\nclick 5\nsay: Opening a "reply" now.')
    assert events[0] == ("action", {"tool": "click", "element_id": 5, "text": None})
    assert "".join(v for k, v in events if k == "speech") == 'Opening a "reply" now.'
    f = p.final()
    assert f["thought"] == "Reply is [5]." and f["speech"] == 'Opening a "reply" now.' and f["then"] == []


def test_batch_and_cut_off_speech():
    p, events = run('type 1 "Ada"\ntype 2 "Love \\"lace\\""\nclick 6\nsay: Filling in')
    assert [k for k, _ in events][0] == "action"
    assert p.speech_started
    f = p.final()
    assert f["text"] == "Ada"
    assert [(t["tool"], t["element_id"], t["text"]) for t in f["then"]] == [("type", 2, 'Love "lace"'), ("click", 6, None)]
    assert f["speech"] == "Filling in"


def test_bare_and_quoted_args():
    assert parse_action("key Meta+B") == {"tool": "key", "element_id": None, "text": "Meta+B"}
    assert parse_action("scroll down") == {"tool": "scroll", "element_id": None, "text": "down"}
    assert parse_action("scroll 12 up") == {"tool": "scroll", "element_id": 12, "text": "up"}
    assert parse_action('type "hello"') == {"tool": "type", "element_id": None, "text": "hello"}
    assert parse_action("click [7]") == {"tool": "click", "element_id": 7, "text": None}
    assert parse_action("navigate https://example.com/a b") is not None
    assert parse_action("say: hi") is None and parse_action("Sure! I will click it") is None


def test_round_trip_and_done():
    step = {"thought": "", "tool": "done", "element_id": None, "text": None, "speech": "Added a slide."}
    p, _ = run(format_output(step) + "\n")
    assert p.complete and p.final()["tool"] == "done" and p.final()["speech"] == "Added a slide."


def test_last_line_without_newline():
    p, _ = run("scroll down")
    assert p.final()["tool"] == "scroll"


def test_copied_placeholder_words_are_ignored():
    assert parse_action('navigate URL "https://www.chess.com"') == {"tool": "navigate", "element_id": None, "text": "https://www.chess.com"}
    assert parse_action('navigate "https://www.chess.com"')["text"] == "https://www.chess.com"
    assert parse_action("click ID 7") == {"tool": "click", "element_id": 7, "text": None}
    assert parse_action("key COMBO Meta+B")["text"] == "Meta+B"
    # real text that merely starts with a capital word is left alone
    assert parse_action('type 3 "URL shortener"')["text"] == "URL shortener"
    assert parse_action('find "ID card"')["text"] == "ID card"


def test_text_spanning_several_lines():
    p, events = run('why: Doc is empty.\ntype 84 "Grass\n\nGrass is everywhere.\nIt grows."\nsay: Writing it.\n')
    f = p.final()
    assert f["tool"] == "type" and f["element_id"] == 84
    assert f["text"] == "Grass\n\nGrass is everywhere.\nIt grows."
    assert f["speech"] == "Writing it."
    # escaped line breaks work too
    assert parse_action('type 3 "a\\nb"')["text"] == "a\nb"
