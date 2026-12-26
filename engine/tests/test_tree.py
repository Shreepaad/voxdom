"""Pruning/serialization tests against saved real trees."""
import re


def names(t, role=None):
    return [e.name for e in t.elements.values() if role is None or e.role == role]


def test_form_fields_and_states(tree):
    t = tree("site_form")
    assert names(t, "textbox")[:3] == ["First name", "Last name", "Email"]
    pw = next(e for e in t.elements.values() if e.name == "Password")
    assert pw.sensitive and "password" in pw.states
    sel = next(e for e in t.elements.values() if e.name == "Country")
    assert sel.options[:3] == ["Choose…", "United States", "India"]
    # visually hidden checkbox is still offered
    assert "Subscribe to newsletter" in names(t, "checkbox")
    free = next(e for e in t.elements.values() if e.name == "Free")
    assert "checked" in free.states
    # label lines are not repeated above their fields
    assert "First name" not in [ln.strip() for ln in t.lines]


def test_inbox_duplicates_are_disambiguated_by_nearby_text(tree):
    t = tree("site_inbox")
    text = t.text()
    assert names(t, "button").count("Reply") == 3
    # each Reply follows its message line
    i_alex = text.index("Alex Kim")
    i_priya = text.index("Priya Shah")
    first_reply = text.index('button "Reply"')
    assert i_alex < first_reply < i_priya
    # hidden compose dialog is not shown
    assert "Send" not in names(t)


def test_editor_sections(tree):
    t = tree("site_editor")
    text = t.text()
    assert 'menubar "Menu bar":' in text
    assert 'toolbar "Toolbar":' in text
    # closed menus are hidden
    assert "Move to trash" not in names(t)
    assert set(["File", "Insert", "View"]) <= set(names(t, "menuitem"))


def test_long_list_is_culled_with_scroll_hint(tree):
    t = tree("site_longlist")
    assert len(t.elements) < 60
    assert int(re.search(r"(\d+) more (?:interactive )?elements below", t.text())[1]) > 100


def test_iframe_content_is_included(tree):
    t = tree("site_frames")
    assert "Save settings" in names(t, "button")
    assert "Email notifications" in names(t, "checkbox")


def test_wikipedia_budget_and_inline_links(tree):
    t = tree("wikipedia")
    text = t.text()
    assert len(text) // 4 < 1100
    assert '"Universal design"' in text
    # citation links are dropped
    assert not any(n.startswith("[") and n.endswith("]") for n in names(t, "link"))


def test_github_budget(tree):
    t = tree("github_repo")
    assert len(t.text()) // 4 < 1300
    assert any("Issues" in n for n in names(t, "link"))


def test_ids_are_sequential_and_lines_reference_known_ids(tree):
    import re
    for name in ["site_form", "site_inbox", "wikipedia", "github_repo"]:
        t = tree(name)
        assert sorted(t.elements) == list(range(1, len(t.elements) + 1))
        for m in re.finditer(r"\[(\d+)\]", t.text()):
            n = int(m.group(1))
            if n <= len(t.elements) + 5:
                assert n in t.elements, (name, n)


def test_long_field_text_keeps_start_and_end():
    from voxdom.browser.tree import _field_text
    msg = "Hi Omar, " + "lorem ipsum " * 60 + "see you at six"
    out = _field_text(msg)
    assert out.startswith("Hi Omar,") and out.endswith("see you at six") and len(out) < 320


def test_scrolled_page_keeps_its_text(tree):
    # Wikipedia's <body> box is one window tall; past it, the whole page used to be culled
    # (an empty screen with "179 more interactive elements above").
    t = tree("wikipedia_scrolled")
    text = t.text()
    assert "Alonzo Church" in text and "### Timeline" in text
    assert len(t.elements) > 20


def test_a_popup_leaves_out_what_is_behind_it(tree):
    # Marked as hidden from screen readers, and it makes the page behind it hidden too: this was an empty screen.
    t = tree("web_popup")
    assert "Agree" in names(t, "button") and "Terms and privacy" in t.text() and "Story 1" not in t.text()


def test_an_app_box_one_window_tall_keeps_what_sticks_out_of_it(tree):
    seen = names(tree("web_app_box"))
    assert seen[0] == "Cart" and seen[-1] == "Part 59" and "Part 1" not in seen


def test_frames_on_a_sharp_screen(tree):
    t = tree("web_sharp_frames")
    at = {e.name: e.bounds for e in t.elements.values()}
    assert list(at) == ["Buy", "Far down", "Accept all", "Email", "Region"]
    assert 60 <= at["Far down"][1] < 160 and 550 < at["Accept all"][1] < 790 and at["Accept all"][0] == 100


def test_a_frame_from_another_site_is_in_its_place(tree):
    t = tree("web_other_site_frame")
    assert names(t) == ["Buy", "Accept all", "Email", "Region"] and "We value your privacy" in t.text()
    assert len({e.frame_id for e in t.elements.values()}) == 2 and t.elements[2].bounds[0] >= 100
