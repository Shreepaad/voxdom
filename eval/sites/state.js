// Shared state the eval harness reads back through CDP.
window.voxState = { events: [] };
function vox(k, v) { window.voxState[k] = v; window.voxState.events.push([k, v]); }
// Everything that was done on the page, in order: the restraint tasks compare it with what was asked for.
voxState.did = [];
function did(what) { window.voxState.did.push(what); }
// For pages that report with vox(): exactly this was done, as "key value" or a pattern, in this order. What shows
// again on every key press, or only opens something, doesn't count.
function only(...want) {
  const got = voxState.events.filter(([k]) => !/^(slides|model|notes|compose_open|menu_search)$/.test(k)).map(([k, v]) => k + " " + (typeof v === "object" ? JSON.stringify(v) : v));
  return got.length === want.length && want.every((w, i) => w instanceof RegExp ? w.test(got[i]) : w === got[i]);
}
// A page that can say how everything on it is, as plain data, gives that to track(). changes(): what is different from
// when it opened, as {"Dentist.time": "3:00 PM"}, null for what is gone. So a task can also check that nothing else was touched.
function track(state) { voxState.now = state; voxState.start = JSON.stringify(state()); }
function changes(a = JSON.parse(voxState.start), b = JSON.parse(JSON.stringify(voxState.now())), at = "", out = {}) {
  const part = x => x && typeof x === "object";
  for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
    const x = a[k], y = b[k];
    if (part(y)) changes(part(x) ? x : {}, y, at + k + ".", out);
    else if (x !== y && !(x === undefined && !y)) out[at + k] = y ?? null;   // an empty field of something new isn't a change
  }
  return out;
}
// The message at the bottom after a change, with a way back. It stays until the next one.
function toast(text, undo) {
  let t = document.getElementById("toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; t.setAttribute("role", "status"); document.body.append(t); }
  t.innerHTML = ""; t.append(text + " ");
  if (undo) { const b = document.createElement("button"); b.textContent = "Undo"; b.onclick = () => { undo(); toast("Undone."); }; t.append(b); }
}
