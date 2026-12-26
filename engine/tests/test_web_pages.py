"""How real sites are built, on small pages in a headless browser: frames, shadow DOM, hover menus, home-made
dropdowns, pop-ups, editors, long pages. Started as test_items.py says."""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_items import click_named, live, on_page
from voxdom.browser import actions as A
from voxdom.browser.tree import snapshot


async def screen(s, page):
    s.tree = await snapshot(page)
    return s.tree.text()


def names(s):
    return [e.name for e in s.tree.elements.values()]


def serve(pages: dict[str, str]):
    """A site with these pages. As localhost and as 127.0.0.1 it is two sites to the browser."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path.split("?")[0].strip("/"), "").encode()
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_): pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def on_site(pages: dict[str, str], steps, first: str = "index"):
    server = serve(pages)
    port = server.server_address[1]

    async def go(s, page):
        await A.navigate(page, f"http://127.0.0.1:{port}/{first}")
        await asyncio.sleep(0.3)
        return await steps(s, page)
    try:
        return on_page("", go)
    finally:
        server.shutdown()


# ---------------------------------------------------------------- frames

NOTICE = """<body style="margin:0;background:#fff"><h2>We value your privacy</h2><button onclick="top.postMessage('ok','*');this.textContent='Accepted'">Accept all</button>
<input aria-label="Email"><select aria-label="Region"><option>North</option><option>South</option></select>
<div style="height:900px"></div><button>Reject all</button><p>Read the full cookie policy here</p>"""


@live
def test_a_frame_from_another_site_is_read_and_used_like_the_page():
    outer = """<title>Shop</title><body><h1>Lamps</h1><button>Buy</button>
    <iframe id=f title="Privacy choices" style="position:absolute;left:100px;top:150px;width:500px;height:260px"></iframe>
    <script>f.src = `http://localhost:${location.port}/notice`; onmessage = e => document.title = e.data</script>"""

    async def steps(s, page):
        first = await screen(s, page)
        await click_named(s, page, "Accept all")
        await click_named(s, page, "Email", "type", text="omar@example.com")
        await click_named(s, page, "Region", "select", text="South")
        after = await screen(s, page)
        await click_named(s, page, "Email", "scroll", text="bottom")
        end = await screen(s, page)
        found = await s.execute({"tool": "find", "text": "We value your privacy"})
        read = await s.execute({"tool": "read", "text": ""})
        return first, after, end, found, read.detail, await page.evaluate("document.title")
    first, after, end, found, read, title = on_site({"index": outer, "notice": NOTICE}, steps)
    assert "We value your privacy" in first and "1 more interactive elements below" in first and "Reject all" not in first
    assert title == "ok" and '"Accepted"' in after and 'value="omar@example.com"' in after and 'value="South"' in after
    assert "Reject all" in end and "Accepted" not in end
    assert found.ok, found
    assert "Lamps" in read and "full cookie policy" in read


@live
def test_a_scrolled_frame_shows_what_is_in_view_in_it():
    rows = "".join(f"<p style='height:40px;margin:0'><button>Row {i}</button></p>" for i in range(60))
    html = f"""<body><h1>Files</h1><iframe id=f style="width:400px;height:200px" srcdoc="{rows}"></iframe><p>After the frame</p>"""

    async def steps(s, page):
        await asyncio.sleep(0.2)
        await screen(s, page)
        top = names(s)
        await click_named(s, page, "Row 1", "scroll", text="down")
        await screen(s, page)
        middle = names(s)
        await s.execute({"tool": "find", "text": "Row 50"})
        await screen(s, page)
        r = await click_named(s, page, "Row 50")
        return top, middle, names(s), r
    top, middle, found, r = on_page(html, steps)
    assert top[0] == "Row 0" and len(top) <= 6
    assert middle and middle[0] != "Row 0" and len(middle) <= 6
    assert "Row 50" in found and "at (" in r.detail


# On a sharp screen boxes are told in its own dots and the size of the window isn't: test_tree.py has this page as
# read there, and all of these can be run with chrome-debug.sh --headless --force-device-scale-factor=2.
SHARP = """<title>Shop</title><body style="margin:0"><button>Buy</button><iframe id=g style="position:absolute;top:60px;left:0;width:300px;height:100px"
      srcdoc="<p style='height:300px'></p><button>Far down</button><p style='height:20px'></p><script>scrollTo(0, 1e4)</script>"></iframe>
    <iframe id=f title="Privacy choices" style="position:absolute;left:100px;top:550px;width:500px;height:240px"></iframe>
    <script>f.src = `http://localhost:${location.port}/notice`; onmessage = e => document.title = e.data</script>"""


@live
def test_a_scrolled_frame_and_one_further_down():
    async def steps(s, page):
        await screen(s, page)
        seen = [(e.name, [round(v) for v in e.bounds[:2]]) for e in s.tree.elements.values()]
        await click_named(s, page, "Accept all")
        await asyncio.sleep(0.1)
        return seen, await page.evaluate("document.title")
    seen, title = on_site({"index": SHARP, "notice": NOTICE}, steps)
    assert [n for n, _ in seen] == ["Buy", "Far down", "Accept all", "Email", "Region"] and title == "ok"
    at = dict(seen)
    assert 60 <= at["Far down"][1] < 160 and 550 < at["Accept all"][1] < 790 and at["Accept all"][0] == 100


# ---------------------------------------------------------------- shadow DOM

CARD = """<body><h1>Settings</h1><x-card></x-card><script>
customElements.define("x-card", class extends HTMLElement { connectedCallback() {
  this.attachShadow({mode: "open"}).innerHTML = `<h2>Sound output</h2><button id=b>Mute speakers</button>
    <button id=t aria-haspopup=listbox aria-expanded=false>Device</button>
    <div id=l role=listbox hidden><div role=option>Built-in speakers</div><div role=option>Headphones</div></div>
    <div id=box style="height:100px;width:300px;overflow:auto"><div style="height:900px">Volume levels</div><button>Advanced mixer</button></div>`;
  const $ = i => this.shadowRoot.getElementById(i);
  $("b").onmousedown = e => window.got = e.isTrusted;
  $("t").onclick = () => { $("l").hidden = !$("l").hidden; $("t").setAttribute("aria-expanded", !$("l").hidden); };
  for (const o of $("l").children) o.onclick = () => { window.device = o.textContent; $("l").hidden = true; };
}});</script>"""


@live
def test_things_inside_web_components():
    async def steps(s, page):
        await click_named(s, page, "Mute speakers")
        chose = await click_named(s, page, "Device", "select", text="Headphones")
        found = await s.execute({"tool": "find", "text": "Advanced mixer"})
        read = await s.execute({"tool": "read", "text": ""})
        clicked = await s.execute({"tool": "click", "element_id": None, "text": "Mute speakers"})
        await screen(s, page)
        return await page.evaluate("[window.got, window.device]"), chose, found, read.detail, clicked, names(s)
    (got, device), chose, found, read, clicked, seen = on_page(CARD, steps)
    assert got is True                          # a real press, not a scripted click
    assert chose.ok and device == "Headphones", chose
    assert found.ok and "Advanced mixer" in seen
    assert clicked.ok and "Sound output" in read


# ---------------------------------------------------------------- in the way

@live
def test_what_is_behind_a_popup_is_left_out_and_counted():
    links = "".join(f"<p><a href='#{i}'>Story {i}</a></p>" for i in range(8))
    html = f"""<body><h1>News</h1>{links}<div style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:9">
    <div style="position:absolute;left:200px;top:100px;width:400px;background:#fff"><h2>Subscribe</h2><button onclick="this.closest('[style*=fixed]').remove()">No thanks</button></div></div>"""

    async def steps(s, page):
        before = await screen(s, page)
        await click_named(s, page, "No thanks")
        return before, await screen(s, page)
    before, after = on_page(html, steps)
    assert "No thanks" in before and "Story 1" not in before and "8 more interactive elements are behind" in before
    assert "Story 1" in after and "behind" not in after


@live
def test_a_see_through_layer_and_a_small_banner_hide_nothing_else():
    html = """<body><h1>News</h1><button>Search</button><p><button style="margin-top:600px">Under the banner</button></p>
    <div style="position:fixed;inset:0"></div>
    <div style="position:fixed;left:0;right:0;bottom:0;height:300px;background:#eee">We use cookies <button>Accept</button></div>"""

    async def steps(s, page):
        return await screen(s, page), names(s)
    text, seen = on_page(html, steps)
    assert seen == ["Search", "Accept"] and "1 more interactive elements are behind" in text


@live
def test_a_popup_hidden_from_screen_readers_is_still_read():
    html = """<body style="overflow:hidden"><h1>News</h1><a href="#x">A story</a>
    <div aria-hidden="true" style="position:fixed;inset:0;background:rgba(0,0,0,.4)"><div role="dialog" aria-modal="true" style="margin:150px auto;width:500px;background:#fff">
    <h2>Terms and privacy</h2><p>By going on you agree to the <a href="#terms">Terms of Use</a>.</p><a role="button" href="#" onclick="document.title='agreed';return false">Agree</a></div></div>"""

    async def steps(s, page):
        text = await screen(s, page)
        await click_named(s, page, "Agree")
        return text, await page.evaluate("document.title")
    text, title = on_page(html, steps)
    assert "Terms and privacy" in text and "Terms of Use" in text and title == "agreed"


@live
def test_content_that_sticks_out_of_its_box():
    """An app box one window tall that the page is longer than, and a bar that stays put in a header scrolled away."""
    rows = "".join(f"<p style='height:50px'><a href='#{i}'>Part {i}</a></p>" for i in range(60))
    html = f"""<html style="height:100%"><body style="height:100%;margin:0"><div id=app style="height:100%">
    <header style="height:60px"><nav style="position:fixed;top:0;height:30px;background:#fff"><a href="#c">Cart</a></nav></header>{rows}</div>"""

    async def steps(s, page):
        await screen(s, page)
        await s.execute({"tool": "scroll", "element_id": None, "text": "bottom"})
        await screen(s, page)
        return names(s)
    seen = on_page(html, steps)
    assert "Cart" in seen and "Part 59" in seen and "Part 1" not in seen


# ---------------------------------------------------------------- menus and fields

@live
def test_menus_that_open_under_the_pointer():
    html = """<style>nav li{position:relative;display:inline-block;width:120px} nav ul{display:none;position:absolute;margin:0;padding:0;top:20px} nav li:hover ul{display:block}</style>
    <nav><li><a href="#shop" onclick="return false">Shop</a><ul><a href="#" onclick="document.title='lamps';return false">Lamps</a></ul></li></nav>
    <div id=p role=img aria-label="Profile" style="width:40px;height:40px;margin-top:200px;background:#88a"></div>
    <div id=m role=menu hidden><button role=menuitem onclick="document.title+=' settings'">Settings</button></div>
    <script>p.onmouseenter = () => m.hidden = false;
    onmousemove = e => { if (!p.contains(e.target) && !m.contains(e.target)) m.hidden = true; }</script>"""

    async def steps(s, page):
        await click_named(s, page, "Shop", "hover")
        await click_named(s, page, "Lamps")
        await click_named(s, page, "Profile")
        await click_named(s, page, "Settings")
        return await page.evaluate("document.title")
    assert on_page(html, steps) == "lamps settings"


@live
def test_a_field_with_suggestions():
    html = """<input id=q role=combobox aria-label="City" aria-expanded=false aria-controls=l autocomplete=off><ul id=l role=listbox hidden style="position:absolute;background:#fff;margin:0"></ul>
    <h2 style="margin-top:40px">Trips</h2><script>const all = ["Paris", "Parma", "Oslo"];
    q.oninput = () => setTimeout(() => { l.innerHTML = all.filter(c => q.value && c.toLowerCase().startsWith(q.value.toLowerCase())).map(c => `<li role=option>${c}</li>`).join("");
      l.hidden = !l.children.length; q.setAttribute("aria-expanded", !l.hidden); }, 80);
    l.onmousedown = e => { e.preventDefault(); q.value = e.target.textContent; l.hidden = true; document.title = "went to " + q.value; }</script>"""

    async def steps(s, page):
        await click_named(s, page, "City", "type", text="Par")
        await s.settle("light")
        text = await screen(s, page)
        await click_named(s, page, "Parma")
        return text, await page.evaluate("document.title")
    text, title = on_page(html, steps)
    assert "Paris" in text and "Oslo" not in text and title == "went to Parma"


@live
def test_a_field_that_goes_by_the_keys():
    html = """<input id=q role=combobox aria-label="State" aria-expanded=false><ul id=l role=listbox></ul><script>let f = "";
    q.onkeyup = e => { if (e.key.length === 1) f += e.key; l.innerHTML = ["Alabama", "Alaska", "Louisiana"].filter(s => s.startsWith(f)).map(s => `<li role=option>${s}</li>`).join(""); }</script>"""

    async def steps(s, page):
        r = await click_named(s, page, "State", "type", text="Al")
        await screen(s, page)
        seen = names(s)
        await click_named(s, page, "State", "type", text="São Tomé & Co. 5", clear=True)
        return r, seen, await page.evaluate("q.value")
    r, seen, value = on_page(html, steps)
    assert r.ok and seen == ["State", "Alabama", "Alaska"] and value == "São Tomé & Co. 5"


@live
def test_a_calendar_to_pick_a_day_from():
    days = "".join(f"<td><a href='#' onclick=\"d.value='July {i}';cal.hidden=true;return false\">{i}</a></td>" + ("</tr><tr>" if i % 7 == 0 else "") for i in range(1, 32))
    html = f"""<input id=d aria-label="Check in" readonly onclick="cal.hidden=false"><div id=cal hidden style="position:absolute;background:#fff">
    <div><a role=button title="Prev">◀</a> July 2026 <a role=button title="Next">▶</a></div><table><tr>{days}</tr></table></div>"""

    async def steps(s, page):
        await click_named(s, page, "Check in")
        text = await screen(s, page)
        await click_named(s, page, "14")
        return text, await page.evaluate("d.value")
    text, value = on_page(html, steps)
    assert "July 2026" in text and '"Next"' in text and value == "July 14"
    assert len(text) < 1200, len(text)     # a week on a line


@live
def test_an_editor_with_paragraphs_and_a_hidden_field():
    html = """<div role=toolbar aria-label="Formatting"><button class="ql-bold"><svg viewBox="0 0 9 9" width=9><path d="M1 1"/></svg></button></div>
    <div id=e contenteditable=true role=textbox aria-label="Body"><p>Dear Priya,</p><p><br></p></div>"""

    async def steps(s, page):
        r = await click_named(s, page, "Body", "type", text="see you at six")
        text = await screen(s, page)
        await click_named(s, page, "Body", "type", text="all new", clear=True)
        return r, text, await page.evaluate("e.innerText.trim()")
    r, text, left = on_page(html, steps)
    assert r.ok and "Dear Priya, see you at six" in text and left == "all new"


# ---------------------------------------------------------------- names and size

@live
def test_icons_without_a_name_get_one_from_the_page():
    html = """<button><i class="fa fa-trash"></i></button><button title="Print"><svg width=9 height=9></svg></button>
    <button class="css-1x9k btn-close"></button><input name="datepicker"><button class="flex mt-2 xq3"><svg width=9 height=9></svg></button>"""

    async def steps(s, page):
        await screen(s, page)
        return names(s)
    assert on_page(html, steps) == ["trash", "Print", "close", "datepicker", ""]


@live
def test_a_title_that_is_a_link_is_said_once_and_a_link_only_for_the_tab_key_not_at_all():
    html = """<a href="#main" style="position:absolute;width:1px;height:1px;overflow:hidden">Skip to content</a>
    <h1>Shop</h1><h3><a href="#1">Oak desk lamp</a></h3><p>,</p><a href="#cart"><button>Cart</button></a>
    <div style="cursor:pointer;width:100px"><span>4.7 stars</span></div>"""

    async def steps(s, page):
        return await screen(s, page)
    text = on_page(html, steps)
    assert text.count("Oak desk lamp") == 1 and text.count("Cart") == 1 and "# Shop" in text
    assert "Skip to content" not in text and "\n," not in text and 'clickable "4.7 stars"' in text


@live
def test_a_link_that_opens_a_new_tab():
    async def steps(s, page):
        await click_named(s, page, "Read more")
        await asyncio.sleep(0.4)
        now = await s.refresh_page()
        try:
            return now.url
        finally:
            if now.target_id != page.target_id:
                await s.browser.cdp.send("Target.closeTarget", {"targetId": now.target_id})
    url = on_site({"index": "<a href='/more' target=_blank rel=noopener>Read more</a>", "more": "<h1>More</h1>"}, steps)
    assert url.endswith("/more")


@live
def test_a_menu_that_waits_for_the_pointer_to_come_from_elsewhere():
    html = """<body style="height:600px"><a href="#" id=a>Mac</a><div id=m style="height:0;overflow:hidden;transition:height .3s"><a href="#">MacBook</a></div>
    <script>let been = false; document.onmousemove = e => { if (e.target !== a) been = true; else if (been) setTimeout(() => m.style.height = "60px", 150); }</script>"""

    async def steps(s, page):
        await screen(s, page)
        folded = names(s)
        await click_named(s, page, "Mac", "hover")
        await screen(s, page)
        return folded, names(s)
    assert on_page(html, steps) == (["Mac"], ["Mac", "MacBook"])


@live
def test_an_editor_that_does_not_say_it_is_one():
    html = """<button class="ql-bold"></button><div contenteditable=true id=e><h2>Notes</h2><p>First line</p></div>"""

    async def steps(s, page):
        text = await screen(s, page)
        r = await click_named(s, page, "text editor", "type", text=" and more")
        return text, r, await page.evaluate("e.innerText")
    text, r, left = on_page(html, steps)
    assert 'button "bold"' in text and 'textbox "text editor" value="Notes First line"' in text and text.count("First line") == 1
    assert r.ok and "First line and more" in left


@live
def test_a_click_the_page_handles_itself_does_not_open_the_link_over_it():
    html = """<iframe id=f srcdoc="<a href='/day' onclick='this.textContent=1;return false'>Pick 17</a>"></iframe>
    <a href="/shop" aria-haspopup=true onclick="document.title='menu open';return false">Shop</a>"""

    async def steps(s, page):
        await asyncio.sleep(0.2)
        frame = await click_named(s, page, "Pick 17")
        menu = await click_named(s, page, "Shop")
        return frame.detail + menu.detail, await page.evaluate("[document.title, location.pathname]")
    said, now = on_site({"index": html, "day": "the day", "shop": "the shop"}, steps)
    assert now == ["menu open", "/index"] and "opened its link" not in said
