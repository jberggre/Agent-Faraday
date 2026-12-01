import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Presence } from "../live/presence.js";

class El {
  constructor(tag) {
    Object.assign(this, { tag: tag.toLowerCase(), children: [], parentNode: null, listeners: new Map(), textContent: "", hidden: false });
  }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  addEventListener(type, run, options = false) {
    const list = this.listeners.get(type) || [];
    list.push({ run, capture: options === true || options?.capture === true });
    this.listeners.set(type, list);
  }
  removeEventListener(type, run, options = false) {
    const capture = options === true || options?.capture === true;
    this.listeners.set(type, (this.listeners.get(type) || []).filter((entry) => entry.run !== run || entry.capture !== capture));
  }
  focus() { this.ownerDocument.activeElement = this; }
  all() { return [this, ...this.children.flatMap((child) => child.all())]; }
}
globalThis.Element ||= El;

function dispatch(target, type, extra = {}) {
  const path = [];
  for (let node = target; node; node = node.parentNode) path.unshift(node);
  const event = {
    type, target, defaultPrevented: false, stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; },
    ...extra,
  };
  for (const node of path) {
    for (const entry of [...(node.listeners.get(type) || [])].filter((item) => item.capture)) {
      entry.run(event);
      if (event.stopped) return event;
    }
  }
  for (const node of [...path].reverse()) {
    for (const entry of [...(node.listeners.get(type) || [])].filter((item) => !item.capture)) {
      entry.run(event);
      if (event.stopped) return event;
    }
  }
  return event;
}

function harness({ lock = "ok" } = {}) {
  const doc = new El("document");
  doc.body = new El("body");
  doc.append(doc.body);
  doc.body.ownerDocument = doc;
  doc.activeElement = null;
  doc.hidden = false;
  doc.createElement = (tag) => { const node = new El(tag); node.ownerDocument = doc; return node; };
  const calls = [];
  const live = { stopRecording: () => calls.push(["stopRecording"]) };
  const timers = new Map();
  let nextId = 0;
  let now = 0;
  const setTimer = (fn, ms) => { const id = ++nextId; timers.set(id, { fn, ms }); return id; };
  const clearTimer = (id) => { timers.delete(id); };
  const navigator = lock === "none"
    ? {}
    : { wakeLock: { request: async () => { calls.push(["request"]); if (lock === "reject") throw new Error("wake lock refused"); return { release: () => calls.push(["release"]) }; } } };
  const presence = new Presence({
    document: doc, navigator, clock: () => now, setTimer, clearTimer,
    onDim: () => { calls.push(["dim"]); live.stopRecording(); },
    onWake: () => calls.push(["wake"]),
    onHidden: () => { calls.push(["hidden"]); live.stopRecording(); },
  });
  const settle = async () => { for (let i = 0; i < 5; i += 1) await new Promise(setImmediate); };
  return {
    presence, doc, calls, timers, settle,
    fireLast: () => { const entry = [...timers].at(-1); if (!entry) return; timers.delete(entry[0]); entry[1].fn(); },
    tick: (ms) => { now += ms; },
    count: (name) => calls.filter(([kind]) => kind === name).length,
    listeners: () => [...doc.listeners.values()].flat().length,
  };
}

const button = (h, name) => {
  const node = h.doc.createElement("button");
  node.textContent = name;
  h.doc.body.append(node);
  return node;
};

test("it dims after 2 minutes idle and never while listening, working or waiting for a person", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  assert.equal([...h.timers.values()].some((timer) => timer.ms === 120_000), true);
  h.tick(119_000);
  h.presence.touch();
  await h.settle();
  assert.equal(h.timers.size, 1, "touch restarts the one idle timer");
  h.fireLast();
  assert.equal(h.presence.dimmed, true);
  assert.equal(h.count("dim"), 1);

  for (const reason of ["listening", "working", "waiting", "microphone"]) {
    const held = harness();
    held.presence.start();
    await held.settle();
    held.presence.hold(reason);
    held.fireLast();
    await held.settle();
    assert.equal(held.presence.dimmed, false, reason);
    held.presence.release(reason);
    held.presence.touch();
    held.fireLast();
    assert.equal(held.presence.dimmed, true, reason);
  }
});

test("the touch that wakes it presses nothing", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  h.fireLast();
  assert.equal(h.presence.dimmed, true);
  let pressed = 0;
  const target = button(h, "Talk");
  target.addEventListener("pointerdown", () => { pressed += 1; });
  target.addEventListener("click", () => { pressed += 1; });
  const event = dispatch(target, "pointerdown", { pointerId: 1, button: 0 });
  assert.equal(event.defaultPrevented, true);
  assert.equal(pressed, 0);
  assert.equal(h.presence.dimmed, false);
  assert.equal(h.count("wake"), 1);
});

test("a new thing waiting wakes it, and the next touch presses normally", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  h.fireLast();
  assert.equal(h.presence.dimmed, true);
  h.presence.hold("approval");
  assert.equal(h.presence.dimmed, false);
  h.presence.release("approval");
  h.presence.touch();
  assert.equal(h.presence.dimmed, false);
  assert.ok(h.count("wake") >= 1);
  let pressed = 0;
  const target = button(h, "Approve");
  target.addEventListener("pointerdown", () => { pressed += 1; });
  const event = dispatch(target, "pointerdown", { pointerId: 2, button: 0 });
  assert.equal(event.defaultPrevented, false);
  assert.equal(pressed, 1);
});

test("the device dimming or locking while the microphone is open stops recording", async () => {
  const dimmed = harness();
  dimmed.presence.start();
  await dimmed.settle();
  dimmed.fireLast();
  assert.equal(dimmed.count("stopRecording"), 1);
  const hidden = harness();
  hidden.presence.start();
  await hidden.settle();
  hidden.doc.hidden = true;
  dispatch(hidden.doc, "visibilitychange");
  await hidden.settle();
  assert.equal(hidden.count("stopRecording"), 1);
});

test("hiding the page lets the wake lock go and showing asks again, without dimming", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  assert.equal(h.count("request"), 1);
  h.doc.hidden = true;
  dispatch(h.doc, "visibilitychange");
  await h.settle();
  assert.equal(h.count("hidden"), 1);
  assert.equal(h.count("release"), 1);
  assert.equal(h.count("dim"), 0);
  h.doc.hidden = false;
  dispatch(h.doc, "visibilitychange");
  await h.settle();
  assert.equal(h.count("request"), 2);
});

test("a refused or missing wake lock is no error", async () => {
  for (const lock of ["none", "reject"]) {
    const h = harness({ lock });
    assert.doesNotThrow(() => {
      h.presence.start();
      h.fireLast();
      h.doc.hidden = true;
      dispatch(h.doc, "visibilitychange");
      h.doc.hidden = false;
      dispatch(h.doc, "visibilitychange");
      h.presence.stop();
    }, lock);
    await h.settle();
    assert.ok(h.count("dim") >= 1, lock);
  }
});

test("the face slows to 10 frames a second dimmed, and stands still with reduced motion", () => {
  const face = readFileSync(new URL("../live/nebula-face.js", import.meta.url), "utf8");
  const wiring = ["presence.js", "node.js"]
    .map((name) => readFileSync(new URL(`../live/${name}`, import.meta.url), "utf8"))
    .join("\n");
  assert.match(face, /\bsetRate\s*\(/);
  assert.match(wiring, /setRate\(\s*10\s*\)/);
  assert.match(`${face}\n${wiring}`, /reducedMotion|prefers-reduced-motion/);
});

test("stopping removes every listener and timer", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  assert.ok(h.listeners() > 0);
  assert.ok(h.timers.size > 0);
  h.presence.stop();
  await h.settle();
  assert.equal(h.listeners(), 0);
  assert.equal(h.timers.size, 0);
  h.doc.hidden = true;
  dispatch(h.doc, "visibilitychange");
  await h.settle();
  assert.equal(h.count("release"), 1, "no listener is left to release again");
  let pressed = 0;
  const target = button(h, "Talk");
  target.addEventListener("pointerdown", () => { pressed += 1; });
  dispatch(target, "pointerdown", { pointerId: 3, button: 0 });
  assert.equal(pressed, 1);
});

test("the click, up and key-press that come with the waking touch press nothing either; the next real one does", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  h.fireLast();
  let pressed = 0;
  const target = button(h, "Approve");
  for (const type of ["pointerup", "mouseup", "touchend", "click"]) target.addEventListener(type, () => { pressed += 1; });
  for (const type of ["pointerdown", "pointerup", "mouseup", "touchend", "click"]) dispatch(target, type, { pointerId: 1, button: 0 });
  assert.equal(pressed, 0);
  for (const type of ["pointerdown", "pointerup", "click"]) dispatch(target, type, { pointerId: 2, button: 0 });
  assert.equal(pressed, 2);
});

test("a key that wakes it presses nothing either", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  h.fireLast();
  let pressed = 0;
  const target = button(h, "Approve");
  for (const type of ["keydown", "keyup", "click"]) target.addEventListener(type, () => { pressed += 1; });
  const event = dispatch(target, "keydown", { key: "Enter", code: "Enter" });
  dispatch(target, "keyup", { key: "Enter", code: "Enter" });
  assert.deepEqual([event.defaultPrevented, pressed, h.presence.dimmed], [true, 0, false]);
  dispatch(target, "keydown", { key: "Enter", code: "Enter" });
  assert.equal(pressed, 1);
});

test("a mouse's whole waking press is swallowed, and so is a key held down", async () => {
  const h = harness();
  h.presence.start();
  await h.settle();
  h.fireLast();
  let pressed = 0;
  const target = button(h, "Approve");
  const all = ["pointerdown", "mousedown", "pointerup", "mouseup", "click", "keydown", "keyup"];
  for (const type of all) target.addEventListener(type, () => { pressed += 1; });
  for (const type of all.slice(0, 5)) dispatch(target, type, { pointerId: 1, button: 0 });
  assert.equal(pressed, 0);
  h.fireLast();
  dispatch(target, "keydown", { key: "Enter", code: "Enter" });
  dispatch(target, "keydown", { key: "Enter", code: "Enter", repeat: true });
  dispatch(target, "keyup", { key: "Enter", code: "Enter" });
  assert.equal(pressed, 0);
  dispatch(target, "keydown", { key: "Enter", code: "Enter" });
  assert.equal(pressed, 1);
});
