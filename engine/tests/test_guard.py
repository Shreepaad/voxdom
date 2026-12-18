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
