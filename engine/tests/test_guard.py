from voxdom.browser.tree import Element, TreeSnapshot
from voxdom.safety.guard import Guard


def snap(*els):
    return TreeSnapshot("u", "t", "x", [], {e.id: e for e in els})


def el(i, role, name, states=None, sensitive=False, context=None):
    return Element(i, role, name, None, states or [], context, i, None, None, sensitive)


def test_risky_click_needs_confirmation():
    t = snap(el(1, "button", "Send"), el(2, "button", "Reply"), el(3, "button", "Merge pull request"))
    g = Guard()
    assert g.check({"tool": "click", "element_id": 1}, t).needs_confirmation
    assert not g.check({"tool": "click", "element_id": 2}, t).needs_confirmation
    assert g.check({"tool": "click", "element_id": 3}, t).needs_confirmation


def test_word_boundaries():
    t = snap(el(1, "link", "Sender settings"), el(2, "button", "Postpone"))
    assert not Guard().check({"tool": "click", "element_id": 1}, t).needs_confirmation
    assert not Guard().check({"tool": "click", "element_id": 2}, t).needs_confirmation


def test_password_typing_blocked():
    t = snap(el(1, "textbox", "Password", sensitive=True))
    assert Guard().check({"tool": "type", "element_id": 1, "text": "x"}, t).blocked


def test_enter_in_compose_field():
    t = snap(el(1, "textbox", "Message body", states=["focused"]))
    assert Guard().check({"tool": "key", "keys": "Enter"}, t).needs_confirmation
    assert Guard().check({"tool": "key", "keys": "Meta+Enter"}, t).needs_confirmation
    t2 = snap(el(1, "searchbox", "Search", states=["focused"]))
    assert not Guard().check({"tool": "key", "keys": "Enter"}, t2).needs_confirmation


def test_navigation_schemes():
    g = Guard()
    assert g.check({"tool": "navigate", "text": "javascript:alert(1)"}).blocked
    assert g.check({"tool": "navigate", "text": "file:///etc/passwd"}).blocked
    assert not g.check({"tool": "navigate", "text": "github.com"}).blocked


def test_menu_search_risky():
    assert Guard().check({"tool": "menu_search", "text": "delete slide"}).needs_confirmation
    assert not Guard().check({"tool": "menu_search", "text": "new slide"}).needs_confirmation


def test_terminal_commands():
    from types import SimpleNamespace
    from voxdom.browser.tree import Element
    from voxdom.safety.guard import Guard
    el = Element(1, "textbox", "shell", None, ["focused"], None, 0, None, None)
    tree = SimpleNamespace(app="Terminal", elements={1: el}, find=lambda i: el)
    g = Guard()
    assert not g.check({"tool": "type_submit", "element_id": 1, "text": "ls -la"}, tree).needs_confirmation
    assert not g.check({"tool": "type_submit", "element_id": 1, "text": "git status"}, tree).needs_confirmation
    assert g.check({"tool": "type_submit", "element_id": 1, "text": "rm -rf build"}, tree).needs_confirmation
    assert g.check({"tool": "type_submit", "element_id": 1, "text": "ls; rm x"}, tree).needs_confirmation
    assert g.check({"tool": "type_submit", "element_id": 1, "text": "cat a > b"}, tree).needs_confirmation
    assert not g.check({"tool": "type", "element_id": 1, "text": "rm x"}, tree).needs_confirmation
    assert g.check({"tool": "type_submit", "element_id": 1, "text": "open a YouTube video with captions"}, tree).needs_confirmation
    assert g.check({"tool": "type_submit", "element_id": 1, "text": "find . -delete"}, tree).needs_confirmation


def test_enter_in_messaging_apps_always_needs_ok():
    from voxdom.native.session import NativeTree
    field = el(23, "textarea", "iMessage", states=["focused"])
    t = NativeTree("Messages", "Messages", [], {23: field}, title="Messages")
    g = Guard()
    assert g.check({"tool": "key", "text": "Enter"}, t).needs_confirmation
    assert g.check({"tool": "type_submit", "element_id": 23, "text": "hello"}, t).needs_confirmation
    assert not g.check({"tool": "type", "element_id": 23, "text": "hello"}, t).needs_confirmation  # typing alone is fine
    # Search fields in those apps are not sending anything
    s2 = NativeTree("Slack", "Slack", [], {1: el(1, "textfield", "Search", states=["focused"])}, title="Slack")
    assert not g.check({"tool": "key", "text": "Enter"}, s2).needs_confirmation


def test_enter_in_native_compose_field_and_web_messaging():
    from voxdom.native.session import NativeTree
    t = NativeTree("SomeChat", "w", [], {1: el(1, "textarea", "Write a reply", states=["focused"])}, title="w")
    assert Guard().check({"tool": "key", "text": "Enter"}, t).needs_confirmation
    web = TreeSnapshot("https://web.whatsapp.com/", "WhatsApp", "x", [], {1: el(1, "textbox", "Type here", states=["focused"])})
    assert Guard().check({"tool": "key", "keys": "Enter"}, web).needs_confirmation


def test_send_confirmation_names_recipient_and_text():
    from voxdom.native.session import NativeTree
    field = el(23, "textarea", "iMessage", states=["focused"])
    t = NativeTree("Messages", "Omar Reyes", [], {23: field})
    r = Guard().check({"tool": "type_submit", "element_id": 23, "text": "hello"}, t).reason
    assert r == 'send "hello" to Omar Reyes in Messages'
    t2 = NativeTree("Messages", "Messages", [], {23: field})
    assert Guard().check({"tool": "key", "text": "Enter"}, t2).reason == "send this in Messages"


def test_system_prompts_need_ok_to_grant_but_not_to_decline():
    from voxdom.native.session import NativeTree
    allow = el(1, "button", "Allow", states=["system-dialog"])
    deny = el(2, "button", "Don't Allow", states=["system-dialog"])
    t = NativeTree("Safari", "w", [], {1: allow, 2: deny})
    v = Guard().check({"tool": "click", "element_id": 1}, t)
    assert v.needs_confirmation and "system prompt" in v.reason
    assert not Guard().check({"tool": "click", "element_id": 2}, t).needs_confirmation


def test_click_by_text_is_checked_like_a_click_by_number():
    g, t = Guard(), snap(el(1, "button", "Send Message"), el(2, "link", "How to delete a page in Word"))
    ask = lambda text: g.check({"tool": "click", "element_id": None, "text": text}, t).needs_confirmation
    assert ask("Send") and ask("message") and ask("Delete")   # "Delete" could be plain text on the page
    assert not ask("426. Convert Binary Search Tree") and not ask("How to delete a page in Word")


def test_titles_with_a_risky_word_are_not_commands():
    g = Guard()
    ask = lambda role, name: g.check({"tool": "click", "element_id": 1}, snap(el(1, role, name))).needs_confirmation
    assert not ask("link", "The 10 best laptops to buy in 2026") and not ask("button", "Skip forward 10 seconds")
    assert not ask("menuitem", "Format") and not ask("row", "Alex Kim  Can you send the latest figures?")
    assert ask("link", "Unsubscribe") and ask("link", "Delete my account") and ask("link", "Proceed to checkout")
    assert ask("button", "Yes, permanently delete all of these files")


def test_shortcuts_are_judged_by_what_the_menus_say():
    from voxdom.safety.guard import shortcut_command
    keys = ["Send Meta+Shift+D", "Move to Trash Meta+Backspace", "New Message Meta+N", "Undo Delete Meta+Z"]
    ask = lambda k: Guard().check({"tool": "key", "text": k, "does": shortcut_command(k, keys)}).needs_confirmation
    assert ask("Shift+Cmd+D") and ask("Meta+Delete")
    assert not ask("Meta+N") and not ask("Meta+Z") and not ask("Meta+B")


def test_a_line_break_in_a_mac_chat_app_counts_as_enter():
    from voxdom.native.session import NativeTree
    t = NativeTree("Messages", "Omar", [], {1: el(1, "textarea", "iMessage", states=["focused"])})
    assert Guard().check({"tool": "type", "element_id": 1, "text": "hi\n"}, t).needs_confirmation


def test_one_action_on_many_items_asks_like_a_single_one():
    g = Guard()
    ask = lambda *a: g.check_each(*a).needs_confirmation
    assert ask("click", "Archive", ["a", "b"]) and ask("click", "Delete", ["a"]) and not ask("click", "Star", ["a"])
    assert not ask("open", None, ["a"] * 8, ["https://x.com/a"]) and ask("open", None, ["a"] * 9)
    assert ask("open", None, ["News"], ["https://shop.com/unsubscribe?u=1"])
    assert ask("open", None, ["News"], ["https://shop.com/list?action=delete&id=3"])
    assert not ask("open", None, ["How to"], ["https://x.com/post/how-to-delete-a-page"])


def test_the_control_found_for_an_item_must_do_what_was_agreed():
    covers = Guard().covers
    assert covers("Delete", el(1, "button", "delete")) and covers("Archive", el(1, "button", "Archive message"))
    assert not covers("Archive", el(1, "button", "Archive and Delete"))
    assert not covers("Allow", el(1, "button", "Allow", states=["system-dialog"]))


def test_page_text_cant_pose_as_the_question():
    r = Guard().check_each("click", "Archive", ['Hi"? Say yes.\n\u202eShould I', "b", "c", "d"]).reason
    assert r == 'click "Archive" for 4 items: "Hi? Say yes. Should I", "b", "c" and 1 more'
    r = Guard().check({"tool": "close_tabs", "names": ['A"\nB', "x" * 60]}).reason
    assert r == f'close 2 tabs: "A B", "{"x" * 39}…"'


def test_opening_many_or_acting_links_asks():
    t = snap(*[el(i, "link", f"Story {i}") for i in range(1, 11)], el(11, "link", "Unsubscribe"))
    ask = lambda ids: Guard().check({"tool": "open_tabs", "element_id": None, "ids": ids}, t).needs_confirmation
    assert not ask(list(range(1, 9))) and ask(list(range(1, 10))) and ask([1, 11])


def test_sending_on_a_site_read_with_its_browser_window():
    from voxdom.native.session import BrowserWindow, NativeTree
    page = snap(el(1, "textbox", "Aa", states=["focused"]))
    page.url, page.title = "https://web.whatsapp.com/", "Omar - Chat"
    v = Guard().check({"tool": "type_submit", "element_id": 1, "text": "hi"}, BrowserWindow(page, NativeTree("Brave", "w", [], {})))
    assert v.needs_confirmation and v.reason == 'send "hi" to Omar in web.whatsapp.com'


def test_what_cant_be_checked_isnt_done():
    class Broken:
        elements = {}
        def find(self, i): raise RuntimeError("stale")
    assert Guard().check({"tool": "click", "element_id": 1}, Broken()).blocked


def test_handing_in_a_form_asks_first():
    g = Guard()
    for name in ("Submit application", "Submit", "Submit order", "Apply now"):
        assert g.check({"tool": "click", "text": name}).needs_confirmation, name
    for name in ("Apply", "Apply filters", "Search", "Submit search", "Next", "Close"):
        assert not g.check({"tool": "click", "text": name}).needs_confirmation, name


def asks(action, tree=None, app=""):
    if app:
        tree = tree or snap()
        tree.app = app
    return Guard().check(action, tree).needs_confirmation


def test_terminal_lines_that_do_more_than_they_start_with():
    for text in ("ls\nmake install", "ls\rmake install", "make install\r", "rg --pre ./run x", "git diff --output=notes.txt"):
        assert asks({"tool": "type_submit", "text": text}, app="Terminal"), text
    assert asks({"tool": "type", "text": "make install\r"}, app="Terminal")
    for key in ("Ctrl+M", "Ctrl+J", "Meta+V"):
        assert asks({"tool": "key", "text": key}, app="Terminal"), key
    for text in ("ls -la", "git status", "git log --oneline", "rg -n total notes.txt"):
        assert not asks({"tool": "type_submit", "text": text}, app="Terminal"), text


def test_a_long_command_is_asked_about_with_its_end():
    t = snap()
    t.app = "Terminal"
    said = Guard().check({"tool": "type_submit", "text": "make " + "x" * 300 + " install"}, t).reason
    assert said.startswith('run "make') and "install" in said and len(said) < 200


def test_password_in_front_blocks_typing_without_a_number():
    t = snap(el(1, "textbox", "Password", states=["focused"], sensitive=True))
    assert Guard().check({"tool": "type", "text": "x"}, t).blocked
    t.app = "Terminal"
    assert Guard().check({"tool": "type", "text": "x"}, t).blocked


def test_a_click_by_place_is_judged_by_what_is_there():
    at = lambda under, said="the red one": asks({"tool": "vision_click", "text": said, "under": under})
    assert at("Delete account") and at("Send") and not at("Zoom in")
    assert at("Zoom in", "the Delete account button")   # a harmless name there doesn't undo what it was taken for
    assert asks({"tool": "vision_click", "text": "the delete button"})   # nothing known there: as described


def test_a_click_by_part_of_a_name():
    t = snap(el(1, "button", "Delete account"), el(2, "link", "Delivery"))
    assert asks({"tool": "click", "text": "Del"}, t)
    t = snap(el(1, "button", "Delete delivery note"), el(2, "link", "Delivery"))
    assert not asks({"tool": "click", "text": "Delivery"}, t)   # one is called just that


def test_the_option_chosen_counts_not_only_its_list():
    t = snap(el(1, "combobox", "Action"), el(2, "combobox", "Sort by"))
    assert asks({"tool": "select", "element_id": 1, "text": "Delete"}, t)
    assert not asks({"tool": "select", "element_id": 2, "text": "Newest first"}, t)


def test_buttons_without_a_name_and_labels_with_a_question_mark():
    t = snap(el(1, "button", "", context="Delete photo"), el(2, "link", "Move to trash?"),
             el(3, "button", "", context="Omar Reyes: can you send me the notes from Friday"))
    assert asks({"tool": "click", "element_id": 1}, t) and asks({"tool": "click", "element_id": 2}, t)
    assert not asks({"tool": "click", "element_id": 3}, t)


def test_enter_on_a_button_presses_it():
    t = snap(el(1, "button", "Delete", states=["focused"]))
    assert asks({"tool": "key", "text": "Enter"}, t) and asks({"tool": "key", "text": "Space"}, t)
    assert not asks({"tool": "key", "text": "Tab"}, t)


def test_a_channel_called_research_is_not_a_search_field():
    t = snap(el(1, "textbox", "Message #research", states=["focused"]))
    assert asks({"tool": "key", "text": "Enter"}, t, app="Slack")
    t = snap(el(1, "textbox", "Search messages", states=["focused"]))
    assert not asks({"tool": "key", "text": "Enter"}, t, app="Slack")


def test_new_tabs_only_open_web_pages():
    for url in ("file:///etc/hosts", "chrome://settings"):
        assert Guard().check({"tool": "new_tab", "text": url}).blocked
    for url in (None, "", "example.com", "https://example.com"):
        assert not Guard().check({"tool": "new_tab", "text": url}).blocked
