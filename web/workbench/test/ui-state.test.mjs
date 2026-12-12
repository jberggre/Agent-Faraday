import test from "node:test";
import assert from "node:assert/strict";

import { hydrate, installUiState, ownedKeys } from "../ui-state.js";

// A stand-in for the browser's Storage: methods live on the prototype, as there.
class FakeStorage {
  constructor(entries = {}) {
    this.map = new Map(Object.entries(entries));
  }
  get length() { return this.map.size; }
  key(i) { return [...this.map.keys()][i] ?? null; }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(String(k), String(v)); }
  removeItem(k) { this.map.delete(String(k)); }
  clear() { this.map.clear(); }
}

// A stand-in for the host's settings file, applying changes like ui_state.apply_changes.
function fakeHost(items = null) {
  const host = { items: items ? { ...items } : null, sent: [] };
  host.snapshot = () => (host.items ? { saved: true, items: { ...host.items } } : { saved: false, items: {} });
  host.send = (changes) => {
    host.sent.push(changes);
    host.items = host.items || {};
    for (const [k, v] of Object.entries(changes)) {
      if (v === null) delete host.items[k];
      else host.items[k] = v;
    }
  };
  return host;
}

function launch(host, storage = new FakeStorage()) {
  const timers = [];
  const handle = installUiState({
    storage,
    proto: FakeStorage.prototype,
    snapshot: host.snapshot(),
    send: host.send,
    setTimer: (fn) => { timers.push(fn); return timers.length; },
    clearTimer: () => {},
    win: null,
    doc: null,
  });
  return { storage, handle };
}

test("a setting changed before a restart is there after it", (t) => {
  const host = fakeHost();
  const first = launch(host);
  t.after(() => first.handle.uninstall());
  first.storage.setItem("faraday.app.ui.v1", JSON.stringify({ theme: "nebula-light" }));
  first.storage.setItem("faraday.workbench.models.v1", JSON.stringify({ models: { "/p": "qwen" } }));
  first.handle.flush();
  first.handle.uninstall();

  // The next launch is a new origin, so its storage starts empty.
  const second = launch(host);
  t.after(() => second.handle.uninstall());
  assert.equal(second.storage.getItem("faraday.app.ui.v1"), JSON.stringify({ theme: "nebula-light" }));
  assert.equal(second.storage.getItem("faraday.workbench.models.v1"), JSON.stringify({ models: { "/p": "qwen" } }));
});

test("a removed setting stays removed after a restart", (t) => {
  const host = fakeHost({ "faraday-node-mode": "1", "faraday.live.face": "nebula" });
  const first = launch(host);
  first.storage.removeItem("faraday-node-mode");
  first.handle.flush();
  first.handle.uninstall();
  const second = launch(host);
  t.after(() => second.handle.uninstall());
  assert.equal(second.storage.getItem("faraday-node-mode"), null);
  assert.equal(second.storage.getItem("faraday.live.face"), "nebula");
});

test("the first launch with this version sends up what the browser already held", (t) => {
  const host = fakeHost();
  const storage = new FakeStorage({ "faraday.app.ui.v1": "{\"theme\":\"x\"}", unrelated: "keep me here" });
  const { handle } = launch(host, storage);
  t.after(() => handle.uninstall());
  assert.deepEqual(host.sent, [{ "faraday.app.ui.v1": "{\"theme\":\"x\"}" }]);
  assert.equal(storage.getItem("unrelated"), "keep me here");
});

test("once saved, the host's copy wins over what an old browser origin held", (t) => {
  const host = fakeHost({ "faraday.app.ui.v1": "new" });
  const storage = new FakeStorage({ "faraday.app.ui.v1": "old", "faraday.live.face": "stale", other: "x" });
  const { handle } = launch(host, storage);
  t.after(() => handle.uninstall());
  assert.equal(storage.getItem("faraday.app.ui.v1"), "new");
  assert.equal(storage.getItem("faraday.live.face"), null);
  assert.equal(storage.getItem("other"), "x");
  // Putting the copy in place is not a change to send back.
  handle.flush();
  assert.deepEqual(host.sent, []);
});

test("only the App's own keys in this storage are sent", (t) => {
  const host = fakeHost({});
  const { storage, handle } = launch(host);
  t.after(() => handle.uninstall());
  const other = new FakeStorage();
  storage.setItem("someone-else", "1");
  other.setItem("faraday.app.ui.v1", "session only");
  storage.setItem("faraday.app.ui.v1", "a");
  storage.setItem("faraday.app.ui.v1", "b");
  handle.flush();
  assert.deepEqual(host.sent, [{ "faraday.app.ui.v1": "b" }]);
  storage.clear();
  handle.flush();
  assert.deepEqual(host.sent.at(-1), { "faraday.app.ui.v1": null });
});

test("with no snapshot from the host nothing is wrapped", () => {
  const before = FakeStorage.prototype.setItem;
  const handle = installUiState({ storage: new FakeStorage(), proto: FakeStorage.prototype, snapshot: undefined });
  assert.equal(handle, null);
  assert.equal(FakeStorage.prototype.setItem, before);
});

test("ownedKeys and hydrate ignore names the App does not own", () => {
  const storage = new FakeStorage({ "faraday.a": "1", faradayx: "2", "x.faraday.b": "3" });
  assert.deepEqual(ownedKeys(storage), ["faraday.a"]);
  hydrate(storage, { saved: true, items: { theme: "dark", "faraday.b": "2" } });
  assert.equal(storage.getItem("theme"), null);
  assert.equal(storage.getItem("faraday.b"), "2");
  assert.equal(storage.getItem("faraday.a"), null);
});
