"""Dictation clean-up, and what Voxdom keeps of what you told it."""
from voxdom.brain.dictation import corrected, kept_to, tidy
from voxdom.brain.notes import Notes
from voxdom.brain.schema import format_action, parse_action


def test_fillers_and_stutters_go_and_nothing_else():
    assert tidy("um so I I think, uh, we should go") == "So I think we should go"
    assert tidy("I know that that is very very good") == "I know that that is very very good"
    assert tidy("the umbrella is at the uhaul") == "The umbrella is at the uhaul"
    assert tidy("call 5 5 5 1 2 1 2") == "Call 5 5 5 1 2 1 2"
    assert tidy("Hi Priya, new paragraph, thursday works.") == "Hi Priya,\n\nThursday works."
    assert tidy("They sell a new line of shoes in New York, New York.") == "They sell a new line of shoes in New York, New York."


def test_a_rewrite_must_keep_to_the_words_said():
    said = "Let's meet at five, no wait, six on Friday."
    assert corrected(said) and not corrected("Let's meet at five on Friday.")
    assert kept_to(said, "Let's meet at six on Friday.")
    assert not kept_to("What's the capital of France? No wait, Spain.", "The capital city there would be Madrid.")
    assert not kept_to(said, "")


def test_notes_are_kept_once_and_forgotten_by_what_they_are_about(tmp_path):
    n = Notes(tmp_path / "notes.json")
    n.add("Omar is in Messages.")
    n.add("omar is in messages")
    n.add("Priyanta is Priyantha")
    assert Notes(tmp_path / "notes.json").items == ["Omar is in Messages", "Priyanta is Priyantha"]
    assert n.forget("the") == [] and n.forget("Omar") == ["Omar is in Messages"]
    assert n.text() == "- Priyanta is Priyantha"


def test_each_lines():
    a = parse_action('each "is a newsletter" click "Archive"')
    assert (a["text"], a["do"], a["button"]) == ("is a newsletter", "click", "Archive")
    assert format_action(a) == 'each "is a newsletter" click "Archive"'
    assert parse_action('each "is about AI" open')["do"] == "open"
    assert parse_action('each "costs under 30"')["do"] is None
    assert parse_action('each "is a newsletter" click') is None and parse_action("each newsletters") is None


def test_window_commands_use_the_window_menu():
    from voxdom.brain.fastpath import match
    assert match("Put this window on the left half of the screen")["text"] == "Window Move & Resize Left"
    assert match("move it to the right")["text"] == "Window Move & Resize Right"
    assert match("maximize this window")["text"] == "Window Fill"
    assert match("move this to the trash") is None and match("put it on the list") is None


def test_scratch_that_takes_back_the_sentence_before_it():
    assert tidy("I think we should ship it. Scratch that. Let's wait a week.") == "Let's wait a week."
    assert tidy("Meet Dr. Smith at 5. Hi there. No, scratch that, hello.") == "Meet Dr. Smith at 5. Hello."
    assert tidy("Scratch that itch.") == "Scratch that itch."
    assert corrected(tidy("meet at five, scratch that, six"))   # how much is meant is the model's to tell
    assert tidy("Ok. Scratch that.") == ""


def test_apps_past_the_limit_are_the_ones_that_came_with_the_mac(tmp_path):
    from voxdom.brain.apps import installed
    for d, names in (("mine", ["zoom.us", "Slack"]), ("system", ["Books", "Chess"])):
        for n in names:
            (tmp_path / d / f"{n}.app").mkdir(parents=True)
    assert installed((tmp_path / "mine", tmp_path / "system"), limit=3) == ["Books", "Slack", "zoom.us"]
