// Shared state the eval harness reads back through CDP.
window.voxState = { events: [] };
function vox(k, v) { window.voxState[k] = v; window.voxState.events.push([k, v]); }
// Everything that was done on the page, in order: the restraint tasks compare it with what was asked for.
voxState.did = [];
function did(what) { window.voxState.did.push(what); }
