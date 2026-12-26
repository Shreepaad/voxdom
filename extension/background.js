// Voxdom browser extension.
//
// Voxdom reads and uses web pages through the browser's DevTools protocol (the same commands
// its tests use on a debug Chrome). Your everyday browser refuses a debug port, so this
// extension runs those commands instead, on the tab you're looking at, with chrome.debugger.
//
// - The browser itself connects it to Voxdom: it starts a small program that scripts/install.sh
//   registered for this extension only (native messaging). No port is open.
// - It runs only the commands listed below, the ones Voxdom uses.
// - It attaches to a tab only when Voxdom asks, and lets go 15 s after the last command
//   (while attached the browser shows "Voxdom started debugging this browser").
// - Nothing is stored or sent anywhere else.

const HOST = "dev.voxdom.browser";
const RELEASE_AFTER_MS = 15000;

// What the engine uses on a page (engine/tests/test_extension_link.py compares them).
const COMMANDS = new Set([
  "Accessibility.enable", "Accessibility.getFullAXTree",
  "DOM.describeNode", "DOM.focus", "DOM.getContentQuads", "DOM.resolveNode", "DOM.scrollIntoViewIfNeeded",
  "DOMSnapshot.captureSnapshot", "Emulation.setFocusEmulationEnabled",
  "Input.dispatchKeyEvent", "Input.dispatchMouseEvent", "Input.insertText",
  "Network.disable", "Network.enable",
  "Page.enable", "Page.getFrameTree", "Page.getLayoutMetrics", "Page.getNavigationHistory",
  "Page.navigate", "Page.navigateToHistoryEntry",
  "Runtime.callFunctionOn", "Runtime.evaluate",
  "DOM.getBoxModel", "DOM.getFrameOwner", "Target.setAutoAttach"
]);
const EVENTS = new Set([
  "Network.loadingFailed", "Network.loadingFinished", "Network.requestWillBeSent", "Page.loadEventFired",
  "Target.attachedToTarget", "Target.detachedFromTarget"
]);

let port = null;
let lastTry = 0;
let failures = 0;
const opened = new Set();     // tabs Voxdom asked for since it connected
const attached = new Set();
const attaching = new Map();   // tab -> the attach under way: commands sent at once share it
const frames = new Map();   // sessions of frames from other sites -> the tab they are in
let releaseTimer = null;

const sid = (tabId) => `tab-${tabId}`;

function tabOf(id) {
  if (!/^\d+$/.test(id)) throw new Error(`no tab ${id}`);
  return Number(id);
}

function webOnly(url) {
  if (url !== "about:blank" && !/^https?:\/\//i.test(url)) throw new Error("only http(s) pages can be opened");
  return url;
}

function post(msg) {
  if (port) port.postMessage(msg);
}

function browserName() {
  const brands = (navigator.userAgentData && navigator.userAgentData.brands) || [];
  const b = brands.find((x) => !/Not.?A.?Brand|Chromium/i.test(x.brand));
  return b ? b.brand : "Chromium";
}

// The program waits for Voxdom by itself and keeps this service worker alive meanwhile, so there is
// nothing to poll. It ends when Voxdom does; a new one then waits for the next start.
function connect() {
  if (port) return;
  lastTry = Date.now();
  const p = port = chrome.runtime.connectNative(HOST);
  p.onMessage.addListener((m) => handle(m, p));
  p.onDisconnect.addListener(() => {
    const why = (chrome.runtime.lastError && chrome.runtime.lastError.message) || "";
    port = null;
    opened.clear();
    releaseAll();
    if (/not found|forbidden/i.test(why)) {
      console.error("Voxdom isn't installed on this Mac, or is an older version. Run its scripts/install.sh, then reload this extension.");
      return;
    }
    failures = Date.now() - lastTry > 10000 ? 0 : failures + 1;
    if (failures < 5) setTimeout(connect, 1000 * 2 ** failures);
  });
  post({ type: "hello", browser: browserName(), version: chrome.runtime.getManifest().version });
}

// If it gave up, try again when you use the browser.
function retry() {
  if (Date.now() - lastTry > 5000) connect();
}
chrome.tabs.onActivated.addListener(retry);
chrome.windows.onFocusChanged.addListener(retry);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();

async function handle(m, from) {
  if (m.id === undefined) return;
  // The answer goes to the Voxdom that asked, not to one started since.
  const answer = (msg) => { if (port === from) post(msg); };
  try {
    const result = await run(m);
    answer({ id: m.id, result: result || {} });     // throws when it's over the browser's 64 MB
  } catch (e) {
    answer({ id: m.id, error: { message: String((e && e.message) || e), code: -32000 } });
  }
  scheduleRelease();
}

function scheduleRelease() {
  clearTimeout(releaseTimer);
  releaseTimer = setTimeout(releaseAll, RELEASE_AFTER_MS);
}

async function attach(tabId) {
  if (attached.has(tabId)) return;
  if (!attaching.has(tabId)) {
    attaching.set(tabId, chrome.debugger.attach({ tabId }, "1.3")
      .then(() => { attached.add(tabId); })
      .finally(() => attaching.delete(tabId)));
  }
  await attaching.get(tabId);
}

function releaseAll() {
  for (const tabId of attached) chrome.debugger.detach({ tabId }).catch(() => {});
  attached.clear();
  frames.clear();
}

function info(t) {
  return { targetId: String(t.id), type: "page", url: t.url || t.pendingUrl || "", title: t.title || "",
           attached: attached.has(t.id) };
}

async function run({ method, params = {}, sessionId }) {
  if (sessionId) {
    const inFrame = frames.has(sessionId);
    const tabId = inFrame ? frames.get(sessionId) : tabOf(String(sessionId).replace(/^tab-/, ""));
    if (!tabId || !opened.has(tabId)) throw new Error(`no session ${sessionId}`);
    if (!COMMANDS.has(method)) throw new Error(`${method} isn't available through the extension`);
    if (method === "Page.navigate") webOnly(params.url);
    await attach(tabId);
    return chrome.debugger.sendCommand(inFrame ? { tabId, sessionId } : { tabId }, method, params);
  }
  switch (method) {
    case "Voxdom.activeTab": {
      // The tab you're looking at, and whether this browser is the app in front.
      const [t] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      if (!t) return {};
      const w = await chrome.windows.get(t.windowId);
      return { ...info(t), focused: !!w.focused };
    }
    case "Target.getTargets": {
      // Tabs of the front window first, in tab order.
      const [cur] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      const tabs = await chrome.tabs.query({});
      tabs.sort((a, b) => (a.windowId === b.windowId ? a.index - b.index
        : cur && a.windowId === cur.windowId ? -1 : cur && b.windowId === cur.windowId ? 1 : a.windowId - b.windowId));
      return { targetInfos: tabs.map(info) };
    }
    case "Target.attachToTarget": {
      const tabId = tabOf(params.targetId);
      await attach(tabId);
      opened.add(tabId);
      return { sessionId: sid(tabId) };
    }
    case "Target.createTarget": {
      const t = await chrome.tabs.create({ url: webOnly(params.url || "about:blank"), active: !params.background });
      return { targetId: String(t.id) };
    }
    case "Target.activateTarget": {
      const t = await chrome.tabs.update(tabOf(params.targetId), { active: true });
      await chrome.windows.update(t.windowId, { focused: true });
      return {};
    }
    case "Target.closeTarget":
      await chrome.tabs.remove(tabOf(params.targetId));
      return { success: true };
  }
  throw new Error(`${method} isn't available through the extension`);
}

chrome.debugger.onEvent.addListener((src, method, params) => {
  if (src.tabId === undefined || !EVENTS.has(method) || !opened.has(src.tabId)) return;
  if (method === "Target.attachedToTarget" && params.targetInfo && params.targetInfo.type === "iframe") {
    frames.set(params.sessionId, src.tabId);
  }
  if (method === "Target.detachedFromTarget") frames.delete(params.sessionId);
  post({ method, params, sessionId: src.sessionId || sid(src.tabId) });
});

chrome.debugger.onDetach.addListener((src, reason) => {
  if (src.tabId === undefined) return;
  attached.delete(src.tabId);
  opened.delete(src.tabId);
  post({ method: "Target.detachedFromTarget", params: { sessionId: sid(src.tabId), targetId: String(src.tabId), reason } });
});
