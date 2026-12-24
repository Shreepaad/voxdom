# Voxdom browser extension

Lets Voxdom read and use the real page in your everyday browser (Brave, Chrome, Edge, Arc:
any Chromium browser), with your normal profile and logins. Without it, Voxdom only sees
what the browser shows macOS Accessibility, which is less of the page.

Install once per browser:
1. Open `brave://extensions` (or `chrome://extensions`).
2. Turn on **Developer mode** (top right).
3. **Load unpacked** → choose this `extension` folder.

It connects only to Voxdom on this Mac (127.0.0.1:47615), and Voxdom accepts only this
extension (id `odbcipabonmpffcabpkioeanebhffgoi`). While Voxdom is working in a tab the
browser shows "Voxdom started debugging this browser"; it goes away 15 s after the last
command. After updating Voxdom, press the reload arrow on the extension's card there. Pages it can't use (browser settings pages, the extension store) fall back to
Accessibility.
