"""Mac app windows: what the engine makes of what the daemon reads and reports."""
import asyncio

from test_real_failures import Link, Web
from voxdom.brain.agent import screen_change
from voxdom.native.session import NativeSession

WINDOW = 'App: Notes | Window: "Trips"\n[1] button "New"\n[2] row "Packing list"\n[3] row "Tickets"'


def test_a_sheet_or_popover_hides_nothing():
    for front in ('sheet "Delete note?":', "popover:"):
        after = f'App: Notes | Window: "Trips"\n{front}\n  [1] button "Cancel"\n[2] button "New"'
        change = screen_change(WINDOW, after)
        assert "opened in front of the page" in change and "gone:" not in change


def _in_browser(lines, detail="native"):
    link, web = Link(), Web()
    ask = link.request

    async def request(kind, **kw):
        r = await ask(kind, **kw)
        return dict(r, lines=r["lines"] + lines) if kind == "ax_snapshot" else dict(r, detail=detail) if kind == "ax_action" else r
    link.request = request
    s = NativeSession(link, pid=1, hub=object())

    async def front(): return web
    s._web_in_front = front
    return s, link


def test_numbers_in_the_line_about_hidden_rows_are_this_screens():
    s, _ = _in_browser(["--- 980 more rows in this list (scroll [2], or find) ---"])
    assert "--- 980 more rows in this list (scroll [9], or find) ---" in asyncio.run(s.snapshot()).lines


def test_numbers_in_a_failed_click_are_this_screens():
    s, _ = _in_browser([], 'nothing done: [2] "Intro [2]" is gone from the screen')

    async def go():
        await s.snapshot()
        return await s.execute({"tool": "click", "element_id": 9, "text": None})
    assert asyncio.run(go()).detail == 'nothing done: [9] "Intro [2]" is gone from the screen'


def test_looking_through_a_long_list_gets_the_time_it_needs():
    given = {}

    class Slow:
        async def request(self, kind, timeout=5.0, **kw):
            given[kw["action"]["tool"]] = timeout
            return {"ok": True, "detail": ""}
    s = NativeSession(Slow(), pid=1)

    async def go():
        await s.execute({"tool": "find", "element_id": None, "text": "Omar"})
        await s.execute({"tool": "click", "element_id": 1, "text": None})
    asyncio.run(go())
    assert given["find"] >= 12 > given["click"]
