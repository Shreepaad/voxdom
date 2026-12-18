// Shared state the eval harness reads back through CDP.
window.voxState = { events: [] };
function vox(k, v) { window.voxState[k] = v; window.voxState.events.push([k, v]); }
