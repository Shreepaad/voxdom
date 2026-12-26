"""Lists, menus and sliders on small pages in a headless browser. It needs one of its own:
VOXDOM_CDP_PORT=9331 VOXDOM_CHROME_PROFILE=/some/empty/dir ../scripts/chrome-debug.sh --headless
VOXDOM_WEB_TEST=1 VOXDOM_CDP_PORT=9331 uv run --offline pytest -q tests/test_items.py
"""
import asyncio
import json
import os

import pytest

from voxdom.browser import actions as A
from voxdom.browser.session import BrowserSession

live = pytest.mark.skipif(os.environ.get("VOXDOM_WEB_TEST") != "1", reason="needs a headless browser")


def on_page(html: str, steps):
    async def go():
        s = await BrowserSession.connect()
        try:
            page = s.page = await s.browser.new_tab("about:blank")
            await page.evaluate(f"document.open(); document.write({json.dumps(html)}); document.close()")
            try:
                return await steps(s, page)
            finally:
                await s.browser.cdp.send("Target.closeTarget", {"targetId": page.target_id})
        finally:
            await s.close()
    return asyncio.run(go())


async def click_named(s, page, name, tool="click", **more):
    from voxdom.browser.tree import snapshot
    s.tree = await snapshot(page)
    el = next(e for e in s.tree.elements.values() if e.name == name)
    return await s.execute({"tool": tool, "element_id": el.id, **more})


@live
def test_what_tells_elements_apart_and_what_state_they_are_in():
    html = """<body><header><button>Settings</button></header><div aria-label="Video Player"><button>Settings</button></div>
    <table><tr><th aria-sort=descending><button>Age</button></th><th><button>Name</button></th></tr></table>
    <div onclick="1" style="width:200px;height:10px"><span tabindex=0 class="ui-slider-handle" style="display:block;width:20px;height:20px"></span></div>"""

    async def steps(s, page):
        from voxdom.browser.tree import snapshot
        return list((await snapshot(page)).elements.values())
    els = on_page(html, steps)
    assert [e.context for e in els if e.name == "Settings"] == ["page header", "Video Player"]
    assert [(e.name, "sorted descending" in e.states) for e in els if e.name in ("Age", "Name")] == [("Age", True), ("Name", False)]
    assert [e.name for e in els if e.role == "handle"] == ["slider handle"]


@live
def test_a_list_inside_page_sections():
    video = '<div class="v" style="height:200px"><a href="https://x.test/{0}">Video number {0} with a long title</a>' \
            '<a href="https://x.test/{0}">Video number {0} again</a><a href="https://x.test/c">Channel</a><a href="https://x.test/c">Channel</a></div>'
    html = '<div><div class="s"><p>An advert with quite some text to it</p></div><div class="s"><div>' \
        + "".join(video.format(i) for i in range(12)) + '</div></div><div class="s">People also watched these things</div></div>'

    async def steps(s, page):
        return await s.items()
    got = on_page(html, steps)
    assert len(got) == 12 and got[3]["href"] == "https://x.test/3"


ROWS = """<ul id=l></ul><script>
for (let i = 0; i < 6; i++) { const li = document.createElement("li"); li.style = "height:40px;transition:all .3s;overflow:hidden";
  li.innerHTML = `<a href="https://x.test/${i}">Message ${i} about something</a> <span>${i + 1} minutes ago</span> <button>Archive</button>`;
  li.querySelector("button").onclick = () => { window.log = (window.log || "") + i; li.style.height = 0; setTimeout(() => li.remove(), 300); };
  l.append(li); }</script>"""


@live
def test_each_item_is_the_right_one_while_rows_move_and_change():
    async def steps(s, page):
        rows = [r["text"] for r in await s.items()]
        first = await s.click_in(rows[0], "Archive")
        await page.evaluate("document.querySelectorAll('span').forEach(x => x.textContent = 'an hour ago')")
        rest = [await s.click_in(r, "Archive") for r in rows[1:4]]
        await asyncio.sleep(0.4)
        again = await s.click_in(rows[0], "Archive")
        return first, rest, again, await page.evaluate("window.log")
    first, rest, again, log = on_page(ROWS, steps)
    assert first.ok and all(r.ok for r in rest) and log == "0123"
    assert not again.ok and "no longer in the list" in again.detail


@live
def test_opposite_buttons_are_not_mixed_up():
    html = "<ul>" + "".join(f"<li>Person number {i} <button onclick='window.hit=this.innerText'>{b}</button></li>"
                            for i, b in enumerate(["Unfollow", "Follow", "Dislike", "Like this", "取消关注", "Undo like", "Archive all", "Archive message", "Mark all as read"])) + "</ul>"

    async def steps(s, page):
        rows = [r["text"] for r in await s.items()]
        out = [(await s.click_in(rows[i], b)).ok for i, b in enumerate(["Follow", "Follow", "Like", "Like", "关注", "Like", "Archive", "Archive", "Read"])]
        out.append((await s.click_in(rows[6], "Archive all")).ok)
        await page.evaluate("document.querySelectorAll('li')[1].remove(); window.hit = null")
        return out, (await A.click_text(page, "Follow")).ok, (await A.find(page, "follow")).ok, await page.evaluate("window.hit")
    assert on_page(html, steps) == ([False, True, False, True, False, False, False, True, False, True], False, True, None)


@live
def test_a_tab_that_is_still_loading_is_read_whole():
    async def steps(s, page):
        async def slow(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<title>Slow</title><p>The beginning" + b" " * 2000)
            await writer.drain()
            await asyncio.sleep(0.8)
            writer.write(b"<p>The end")
            writer.close()
        server = await asyncio.start_server(slow, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
        await s.execute({"tool": "open_tabs", "urls": [url]})
        tab = next(t for t in await s.browser.page_targets() if t["targetId"] != page.target_id and t["url"] in (url, "", "about:blank"))
        try:
            return await s.read_tabs([tab | {"url": url}])
        finally:
            await s.browser.cdp.send("Target.closeTarget", {"targetId": tab["targetId"]})
            server.close()
    text = on_page("<p>Hello</p>", steps)
    assert "The beginning" in text and "The end" in text


@live
def test_an_item_behind_a_dialog_is_not_clicked():
    async def steps(s, page):
        rows = [r["text"] for r in await s.items()]
        await page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div style=\"position:fixed;inset:0;background:#fff\">Sure?</div>')")
        return await s.click_in(rows[1], "Archive"), await page.evaluate("window.log || ''")
    r, log = on_page(ROWS, steps)
    assert not r.ok and "in front" in r.detail and log == ""


@live
def test_click_waits_for_a_menu_that_is_still_opening():
    html = """<style>@keyframes in { from { transform: translateY(-120px) } }
    #m { position:absolute; top:150px; animation: in .4s linear } button { display:block; height:40px; width:200px }</style>
    <div id=m></div><script>for (const n of ["Quality", "Speed", "Captions", "Sign in"])
    { const b = document.createElement("button"); b.textContent = n; b.onclick = () => window.hit = n; m.append(b); }</script>"""

    async def steps(s, page):
        await page.evaluate("m.style.animation = 'none'; m.offsetTop; m.style.animation = ''")
        await click_named(s, page, "Speed")
        return await page.evaluate("window.hit")
    assert on_page(html, steps) == "Speed"


MENU = """<button id=b aria-expanded=false>Settings</button><div id=m hidden>
<div role=%s tabindex=0 onclick="window.hit=1">Normal</div><div role=%s tabindex=0 onclick="window.hit=1.5">1.5</div></div>
<script>b.onclick = () => { m.hidden = !m.hidden; b.setAttribute("aria-expanded", !m.hidden); }</script>"""


@live
def test_select_picks_a_value_and_lists_a_menus_commands():
    async def steps(s, page):
        a = await click_named(s, page, "Settings", "select", text="1.5")
        b = await click_named(s, page, "Settings", "select", text="1.5")   # open already: it isn't closed again
        return a, b, await page.evaluate("window.hit || 0"), await page.evaluate("!m.hidden")
    a, b, hit, _ = on_page(MENU % ("option", "option"), steps)
    assert a.ok and b.ok and hit == 1.5
    a, b, hit, is_open = on_page(MENU % ("menuitem", "menuitem"), steps)
    assert not a.ok and a.detail.endswith("one of: 1.5 · Normal") and b.detail == a.detail and hit == 0 and is_open


@live
@pytest.mark.parametrize("extra", ["", "dir=rtl", "late"])
def test_slider_reaches_its_value(extra):
    html = """<div role=slider tabindex=0 aria-label=Price aria-valuenow=20 style="width:200px;height:20px" id=x></div><script>
    let v = 20; const dir = %s; x.onkeydown = e => { v += dir * (e.key === "ArrowRight" ? 5 : e.key === "ArrowLeft" ? -5 : 0);
    setTimeout(() => x.setAttribute("aria-valuenow", v), %d); }</script>""" % (-1 if extra == "dir=rtl" else 1, 20 if extra == "late" else 0)

    async def steps(s, page):
        return await click_named(s, page, "Price", "type", text="50"), await page.evaluate("x.getAttribute('aria-valuenow')")
    r, now = on_page(html, steps)
    assert r.ok and now == "50"


@live
@pytest.mark.parametrize("key", ["Escape", "Left", "Up", "PageUp"])
def test_a_key_the_page_ignores_does_not_leave_it(key):
    async def steps(s, page):
        await s.execute({"tool": "key", "text": key})
        await asyncio.sleep(0.2)
        return await page.evaluate("location.href")
    assert on_page("<p tabindex=0>Hello</p>", steps) == "about:blank"


@live
@pytest.mark.parametrize("html,name", [
    ("<nav><a href=/p2>Next ›</a></nav>", "Next ›"), ("<a rel=next href=/p2>More</a>", "More"),
    ('<a href=/p2 aria-label="Go to next search page" style="display:block;height:20px"></a>', "Go to next search page"),
    ("<nav><button>More</button><a href=/d>Next-day delivery</a></nav>", None),
    ('<button aria-label="Next slide"><svg></svg></button>', None)])
def test_next_page_link(html, name):
    async def steps(s, page):
        return await page.evaluate(A.NEXT_JS)
    assert on_page(html, steps) == name


@live
def test_a_button_that_does_more_than_asked_needs_its_own_yes():
    row = lambda n: f"<li>Message number {n} from someone you know <button onclick=\"window.log = 'gone'\">Archive and delete</button></li>"
    html = "<body><ul>" + "".join(row(n) for n in range(4)) + "</ul>"

    async def steps(s, page):
        rows = [x["text"] for x in await s.items()]
        no = await s.click_in(rows[0], "Archive", allow=lambda name: name == "archive")
        log = await page.evaluate("window.log || ''")
        yes = await s.click_in(rows[0], "Archive", allow=lambda name: True)
        return no, log, yes, await page.evaluate("window.log || ''")
    no, log, yes, after = on_page(html, steps)
    assert not no.ok and "archive and delete" in no.detail and log == "" and yes.ok and after == "gone"


def feed(n: int, loads: str, virtual: bool = False) -> str:
    """A box of rows that loads ten more near its end; `virtual`: only the rows in sight are in the page."""
    return """<h1>Mail</h1><div id=s style="height:300px;overflow-y:auto"><div id=l style="position:relative"></div></div><button onclick="window.hit='more'">Load more</button><script>
    const N = %d, V = %s; let have = V ? N : 10, busy = false; window.done = [];
    const row = i => { const d = document.createElement("div"); d.className = "row"; d.style = "height:50px;width:300px" + (V ? ";position:absolute;top:" + i * 50 + "px" : "");
      d.innerHTML = `Message number ${i} from someone <button>Archive</button>`; d.querySelector("button").onclick = () => done.push(i); return d; };
    const draw = () => { if (V) { l.style.height = N * 50 + "px"; const a = Math.max(0, Math.floor(s.scrollTop / 50) - 2); l.replaceChildren();
        for (let i = Math.min(N, a + 10) - 1; i >= a; i--) l.append(row(i)); } else while (l.children.length < have) l.append(row(l.children.length)); };
    s.onscroll = () => { if (V) return draw(); if (busy || have >= N || s.scrollTop + s.clientHeight < s.scrollHeight - 60) return;
      busy = true; %s.then(() => { have = Math.min(N, have + 10); busy = false; draw(); }); };
    draw();</script>""" % (n, str(virtual).lower(), loads)


SOON = "new Promise(r => setTimeout(r, 150))"


@live
@pytest.mark.parametrize("fetched", [False, True])
def test_a_list_that_loads_more_is_read_to_its_end_and_put_back(fetched):
    async def steps(s, page):
        async def slow(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            await asyncio.sleep(0.8)   # longer than an idle list is waited for
            writer.write(b"HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(slow, "127.0.0.1", 0)
        loads = f"fetch('http://127.0.0.1:{server.sockets[0].getsockname()[1]}/')" if fetched else SOON
        await page.evaluate("document.open(); document.write(%s); document.close(); s.scrollTop = 120" % json.dumps(feed(35, loads)))
        rows = [r["text"] for r in await s.items(whole=True)]
        state = await page.evaluate("[s.scrollTop, window.hit || null]")
        ok = (await s.click_in(rows[33], "Archive")).ok
        server.close()
        return rows, s.items_more, state, ok, await page.evaluate("done")
    rows, more, state, ok, done = on_page("", steps)
    assert [r.split()[2] for r in rows] == [str(i) for i in range(35)] and not more
    assert state == [120, None] and ok and done == [33]


@live
def test_a_list_whose_loader_is_below_something_else():
    row = "<li style='height:100px'>Result number {} with some text <a href='https://x.test/{}'>open</a></li>"
    html = "<ul id=l>" + "".join(row.format(i, i) for i in range(12)) + """</ul><div style="height:3000px">People also ask</div><script>let more = 0;
    onscroll = () => { if (!more && scrollY + innerHeight > document.documentElement.scrollHeight - 50) { more = 1; setTimeout(() => {
      for (let i = 12; i < 20; i++) l.insertAdjacentHTML("beforeend", `%s`); }, 100); } }</script>""" % row.format("${i}", "${i}")

    async def steps(s, page):
        return len(await s.items(whole=True)), s.items_more, await page.evaluate("scrollY")
    assert on_page("<!doctype html>" + html, steps) == (20, False, 0)


@live
def test_rows_taken_out_of_the_page_are_kept_and_reached():
    async def steps(s, page):
        await page.evaluate("s.scrollTop = 1500")   # in the middle: the ones before count too
        await asyncio.sleep(0.1)
        rows = [r["text"] for r in await s.items(whole=True)]
        where = await page.evaluate("s.scrollTop")
        clicks = [(await s.click_in(rows[i], "Archive")).ok for i in (0, 1, 40, 79, 3)]
        return rows, s.items_more, where, clicks, await page.evaluate("done")
    rows, more, where, clicks, done = on_page(feed(80, SOON, virtual=True), steps)
    assert [r.split()[2] for r in rows] == [str(i) for i in range(80)] and not more and where == 1500
    assert all(clicks) and done == [0, 1, 40, 79, 3]


@live
@pytest.mark.parametrize("html,n,more", [
    (feed(80, SOON, virtual=True), 10, True), (feed(8, SOON, virtual=True), 8, False),
    (feed(35, SOON).replace("</div></div>", "</div><p role=progressbar>...</p></div>"), 10, True)])
def test_only_what_is_loaded_without_scrolling(html, n, more):
    async def steps(s, page):
        got = len(await s.items()), s.items_more
        whole = len(await s.items(whole=True))
        await s.items()   # a second look, between clicks: the rows not in the page can still be reached
        rows = await page.evaluate("window.__voxdomList.known.length")
        return got, whole == rows
    assert on_page(html, steps) == ((n, more), True)


@live
def test_an_endless_list_stops_at_the_limit_and_says_so():
    async def steps(s, page):
        rows = await s.items(whole=True)
        return len(rows), s.items_more, await page.evaluate("s.scrollTop")
    assert on_page(feed(100000, SOON.replace("150", "5")), steps) == (200, True, 0)


@live
def test_an_open_dialog_is_kept_on_a_page_with_too_many_buttons():
    page_ = "".join(f"<button>B{i}</button>" for i in range(160))
    html = page_ + "<div role=dialog aria-label=Sure style='position:fixed;top:400px;left:0;background:#fff'><p>Delete it for good?</p><button>Keep</button><button>Delete</button></div>"

    async def steps(s, page):
        from voxdom.browser.tree import snapshot
        return await snapshot(page)
    t = on_page(html, steps)
    names = [e.name for e in t.elements.values()]
    assert names == [f"B{i}" for i in range(148)] + ["Keep", "Delete"] and list(t.elements) == list(range(1, 151))
    assert "Delete it for good?" in t.text() and "12 more elements omitted" in t.text()


@live
def test_striped_rows_are_one_list():
    html = "<table>" + "".join(f"<tr class={'odd' if i % 2 else 'even'}><td>Person number {i}</td><td>Tokyo</td></tr>" for i in range(8)) + "</table>"

    async def steps(s, page):
        return len(await s.items())
    assert on_page(html, steps) == 8


@live
def test_an_item_is_called_by_its_full_name_when_the_page_cuts_it_short():
    html = "<body><ol>" + "".join(f'<li><a href="https://x.test/{n}"><img alt=x></a><h3><a href="https://x.test/{n}" title="The Road to Little Town {n}">'
                                  f'The Road to ...</a></h3><p>£2{n}.00 In stock <button>Add to basket</button></p></li>' for n in range(4)) + "</ol>"

    async def steps(s, page):
        return await s.items()
    assert [x["name"] for x in on_page(html, steps)] == [f"The Road to Little Town {n}" for n in range(4)]


@live
def test_a_link_that_leads_somewhere_else_is_said_to():
    html = '<body><p>Like the <a href="#">Statue of Liberty</a> in Paris, which is on an island in the river.</p>'

    async def steps(s, page):
        from voxdom.browser.tree import snapshot
        out, closed = [], set()
        for title in ("Swan Island", "Statue of Liberty - Encyclopedia"):
            url = "https://example.com/" + title.replace(" ", "-")
            await page.evaluate(f"document.querySelector('a').href = {json.dumps(url)}")
            s.tree = await snapshot(page)
            el = next(e for e in s.tree.elements.values() if e.role == "link")
            real = s.browser.page_targets

            async def titled():
                return [dict(t, title=title) if "example.com" in t["url"] else t for t in await real()]
            s.browser.page_targets = titled
            r = await s.execute({"tool": "open_tabs", "element_id": None, "ids": [el.id]})
            for t in await real():
                if "example.com" in t["url"] and t["targetId"] not in closed:   # one still closing is listed too
                    closed.add(t["targetId"])
                    await s.browser.cdp.send("Target.closeTarget", {"targetId": t["targetId"]})
            s.browser.page_targets = real
            out.append(r.detail)
        return out
    other, same = on_page(html, steps)
    assert '"Swan Island". The link said "Statue of Liberty" but this is a different page' in other and "different page" not in same


@live
def test_select_lists_the_buttons_of_a_dropdown_made_of_buttons():
    html = """<body><button>Save</button><button onclick="document.getElementById('m').hidden = false">Speed</button>
        <div id=m hidden>""" + "".join(f"<button onclick=\"document.title='picked'\">{n / 4}</button>" for n in range(1, 17)) + "</div></body>"

    async def steps(s, page):
        r = await click_named(s, page, "Speed", "select", text="3.5")
        return r, await page.evaluate("document.title")
    r, title = on_page(html, steps)
    assert not r.ok and "click one of: 3.5 · 0.25" in r.detail and "Save" not in r.detail and title != "picked"


@live
def test_what_is_under_a_point_and_what_stays_hidden():
    html = """<body style="margin:0"><button style="position:absolute;left:0;top:0;width:100px;height:40px" aria-label="Delete photo"><i>x</i></button>
    <input id=p type=PASSWORD aria-label=Secret value=abc123 style="position:absolute;top:60px">
    <input id=c autocomplete="section-pay CC-NUMBER" aria-label=Card value=4242 style="position:absolute;top:90px">
    <input id=n aria-label=Name value=Omar style="position:absolute;top:120px"></body>"""

    async def steps(s, page):
        from voxdom.browser.tree import snapshot
        got = {}
        for i in "pcn":
            await page.evaluate(f"(e => {{ e.focus(); e.select(); }})(document.getElementById('{i}'))")
            got[i] = await A.read_selection(page)
        s.tree = await snapshot(page)
        return got, await s.label_at("50, 20"), await s.label_at("700,500"), {e.name: (e.value, e.sensitive) for e in s.tree.elements.values()}
    got, there, nothing, fields = on_page(html, steps)
    assert got == {"p": "", "c": "", "n": "Omar"} and there == "Delete photo" and nothing == ""
    assert fields["Secret"] == ("••••", True) and fields["Card"] == ("••••", True) and fields["Name"] == ("Omar", False)
