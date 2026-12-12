// Keeps the App's own settings across restarts.
//
// The App stores its choices in localStorage, which the browser keys by origin,
// port included. Faraday's host binds a new port on every launch, so each launch
// used to open an empty storage. The host now keeps a copy of these settings in
// the Faraday home and hands it to the page as globalThis.__FARADAY_UI_STATE__
// (from /faraday/ui-state-snapshot.js, a classic script that runs before any module).
// This module, loaded before the App's own modules, puts that copy into
// localStorage and sends every later change back to the host.

export const KEY_RE = /^faraday[.-][A-Za-z0-9._-]{1,120}$/;
export const SAVE_URL = "/faraday/ui-state";
const SAVE_DELAY_MS = 250;
// fetch keepalive refuses bodies over 64 KiB; send larger ones plainly.
const KEEPALIVE_LIMIT = 60 * 1024;

export function ownedKeys(storage) {
  const keys = [];
  for (let i = 0; i < storage.length; i += 1) {
    const key = storage.key(i);
    if (typeof key === "string" && KEY_RE.test(key)) keys.push(key);
  }
  return keys;
}

/** Put the host's copy into storage. Returns the changes the host still needs. */
export function hydrate(storage, snapshot, write = (key, value) => storage.setItem(key, value),
  remove = (key) => storage.removeItem(key)) {
  const items = snapshot && typeof snapshot.items === "object" && snapshot.items ? snapshot.items : {};
  const local = ownedKeys(storage);
  if (!snapshot || !snapshot.saved) {
    // First launch with this version: what the browser still holds is the
    // owner's latest, so send it up rather than dropping it.
    const changes = {};
    for (const key of local) changes[key] = storage.getItem(key);
    return changes;
  }
  for (const key of local) {
    if (!Object.prototype.hasOwnProperty.call(items, key)) remove(key);
  }
  for (const [key, value] of Object.entries(items)) {
    if (KEY_RE.test(key) && typeof value === "string" && storage.getItem(key) !== value) write(key, value);
  }
  return {};
}

function defaultSend(changes) {
  const body = JSON.stringify({ changes });
  return globalThis.fetch(SAVE_URL, {
    method: "PUT",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body,
    keepalive: body.length < KEEPALIVE_LIMIT,
  }).catch(() => {
    // The host may be stopping; the change still applies to this page.
  });
}

/**
 * Mirror every change to an owned key in `storage` to the host.
 *
 * Storage objects turn property writes into stored items, so the methods are
 * wrapped on the prototype and act only for `storage` itself.
 */
export function installUiState({
  storage = globalThis.localStorage,
  proto = globalThis.Storage?.prototype,
  snapshot = globalThis.__FARADAY_UI_STATE__,
  send = defaultSend,
  setTimer = (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimer = (id) => globalThis.clearTimeout(id),
  win = globalThis,
  doc = globalThis.document,
} = {}) {
  if (!storage || !proto || !snapshot || typeof snapshot !== "object") return null;
  const setItem = proto.setItem;
  const removeItem = proto.removeItem;
  const clear = proto.clear;
  let pending = {};
  let timer = null;

  pending = hydrate(storage, snapshot, (k, v) => setItem.call(storage, k, v), (k) => removeItem.call(storage, k));

  const flush = () => {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
    if (!Object.keys(pending).length) return;
    const changes = pending;
    pending = {};
    send(changes);
  };
  const schedule = () => {
    if (timer === null) timer = setTimer(flush, SAVE_DELAY_MS);
  };

  proto.setItem = function patchedSetItem(key, value) {
    const result = setItem.call(this, key, value);
    if (this === storage && KEY_RE.test(String(key))) {
      pending[String(key)] = String(value);
      schedule();
    }
    return result;
  };
  proto.removeItem = function patchedRemoveItem(key) {
    const result = removeItem.call(this, key);
    if (this === storage && KEY_RE.test(String(key))) {
      pending[String(key)] = null;
      schedule();
    }
    return result;
  };
  proto.clear = function patchedClear() {
    const owned = this === storage ? ownedKeys(storage) : [];
    const result = clear.call(this);
    for (const key of owned) pending[key] = null;
    if (owned.length) schedule();
    return result;
  };

  win?.addEventListener?.("pagehide", flush);
  doc?.addEventListener?.("visibilitychange", () => {
    if (doc.visibilityState === "hidden") flush();
  });
  if (Object.keys(pending).length) flush();
  return {
    flush,
    pending: () => ({ ...pending }),
    uninstall() {
      proto.setItem = setItem;
      proto.removeItem = removeItem;
      proto.clear = clear;
    },
  };
}

if (globalThis.document && globalThis.__FARADAY_UI_STATE__) {
  try {
    installUiState();
  } catch {
    // Settings then last only as long as this window, as before.
  }
}
