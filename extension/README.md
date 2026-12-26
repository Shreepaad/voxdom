# Voxdom browser extension

Lets Voxdom read and use the real page in your everyday browser (Brave, Chrome, Edge, Arc:
any Chromium browser), with your normal profile and logins. Without it, Voxdom only sees
what the browser shows macOS Accessibility, which is less of the page.

Install once per browser:
1. Run `scripts/install.sh` if you haven't: it tells the browsers on this Mac how to reach Voxdom.
   Run it again after installing another browser.
2. Open `brave://extensions` (or `chrome://extensions`).
3. Turn on **Developer mode** (top right).
4. **Load unpacked** → choose this `extension` folder.

## After updating Voxdom

Run `scripts/install.sh`, then press the reload arrow on the extension's card in `brave://extensions`
(or `chrome://extensions`), in every browser you use it in. Browsers don't do this themselves, and
versions before 0.3.0 can't connect to a newer Voxdom at all. Voxdom tells you once when a browser
still runs an old one.

## How it is connected

The browser starts a small program that passes messages between the extension and Voxdom
("native messaging"). The browser starts it only for this extension (id
`odbcipabonmpffcabpkioeanebhffgoi`), and it reaches Voxdom through a socket in `~/.voxdom/browser`,
a folder only your user account can open. No network port is used to control the browser. For the first
75 seconds after it starts, Voxdom also listens on 127.0.0.1:47615, only to notice extensions from
before 0.3.0; it sends nothing there.

The extension runs only the DevTools commands Voxdom uses, and opens only http(s) pages. Programs
running under your own user account are trusted, as they can open your files anyway.

While Voxdom is working in a tab the browser shows "Voxdom started debugging this browser"; it goes
away 15 s after the last command. Pages it can't use (browser settings pages, the extension store)
fall back to Accessibility.

If it doesn't connect, look at **Errors** on the extension's card. To remove it, remove the extension
and delete `dev.voxdom.browser.json` from the `NativeMessagingHosts` folder of each browser, in
`~/Library/Application Support` (Brave uses the one in `Google/Chrome`).
