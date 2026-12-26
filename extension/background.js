// Voxdom browser extension.
//
// Voxdom reads and uses web pages through the browser's DevTools protocol (the same commands
// its tests use on a debug Chrome). Your everyday browser refuses a debug port, so this
// extension carries those commands instead: Voxdom on this Mac connects to it over a local
// socket, and it runs them on the tab you're looking at with chrome.debugger.
//
// - Only Voxdom on 127.0.0.1 can connect; Voxdom only accepts this extension's id.
// - It attaches to a tab only when Voxdom asks, and lets go 15 s after the last command
//   (while attached the browser shows "Voxdom started debugging this browser").
// - Nothing is stored or sent anywhere else.

const PORT = 47615;
const RELEASE_AFTER_MS = 15000;

let ws = null;
let connecting = false;
const attached = new Set();
const frames = new Map();   // sessions of frames from other sites -> the tab they are in
let releaseTimer = null;

const sid = (tabId) => `tab-${tabId}`;
const tabOf = (s) => Number(String(s).slice(4));

function post(msg) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
}

function browserName() {
  const brands = (navigator.userAgentData && navigator.userAgentData.brands) || [];
  const b = brands.find((x) => !/Not.?A.?Brand|Chromium/i.test(x.brand));
  return b ? b.brand : "Chromium";
}

function connect() {
  if (connecting || (ws && ws.readyState <= WebSocket.OPEN)) return;
  connecting = true;
  let s;
  try {
    s = new WebSocket(`ws://127.0.0.1:${PORT}/`);
  } catch (e) {
    connecting = false;
    return;
  }
  s.onopen = () => {
    ws = s;
    connecting = false;
    post({ type: "hello", voxdom: 1, browser: browserName(), version: chrome.runtime.getManifest().version });
  };
  s.onmessage = (e) => handle(JSON.parse(e.data));
  s.onclose = () => {
    if (ws === s) ws = null;
    connecting = false;
    releaseAll();
  };
  s.onerror = () => {};
}

// Keep the connection (and this service worker) alive, and reconnect when Voxdom starts.
setInterval(() => post({ type: "ping" }), 20000);
setInterval(connect, 5000);
chrome.alarms.create("voxdom-connect", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();

async function handle(m) {
  if (m.id === undefined) return;
  try {
    const result = await run(m);
    post({ id: m.id, result: result || {} });
  } catch (e) {
    post({ id: m.id, error: { message: String((e && e.message) || e), code: -32000 } });
  }
  scheduleRelease();
}

function scheduleRelease() {
  clearTimeout(releaseTimer);
  releaseTimer = setTimeout(releaseAll, RELEASE_AFTER_MS);
}

async function attach(tabId) {
  if (attached.has(tabId)) return;
  await chrome.debugger.attach({ tabId }, "1.3");
  attached.add(tabId);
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
    const tabId = inFrame ? frames.get(sessionId) : tabOf(sessionId);
    if (!tabId) throw new Error("that frame is gone");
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
      const tabId = Number(params.targetId);
      await attach(tabId);
      return { sessionId: sid(tabId) };
    }
    case "Target.createTarget": {
      const t = await chrome.tabs.create({ url: params.url || "about:blank", active: !params.background });
      return { targetId: String(t.id) };
    }
    case "Target.activateTarget": {
      const t = await chrome.tabs.update(Number(params.targetId), { active: true });
      await chrome.windows.update(t.windowId, { focused: true });
      return {};
    }
    case "Target.closeTarget":
      await chrome.tabs.remove(Number(params.targetId));
      return { success: true };
  }
  throw new Error(`${method} isn't available through the extension`);
}

chrome.debugger.onEvent.addListener((src, method, params) => {
  if (src.tabId === undefined) return;
  if (method === "Target.attachedToTarget") frames.set(params.sessionId, src.tabId);
  if (method === "Target.detachedFromTarget") frames.delete(params.sessionId);
  post({ method, params, sessionId: src.sessionId || sid(src.tabId) });
});

chrome.debugger.onDetach.addListener((src, reason) => {
  if (src.tabId === undefined) return;
  attached.delete(src.tabId);
  post({ method: "Target.detachedFromTarget", params: { sessionId: sid(src.tabId), targetId: String(src.tabId), reason } });
});
