import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { NodeView } from "../live/node.js";

class El {
  constructor(tag, id = "") {
    Object.assign(this, { tag: tag.toLowerCase(), id, children: [], parentNode: null, listeners: new Map(), attrs: {}, textContent: "", value: "", hidden: false, disabled: false, className: "" });
    this.classList = {
      add: (name) => { if (!this.classList.contains(name)) this.className = `${this.className} ${name}`.trim(); },
      remove: (name) => { this.className = this.className.split(/\s+/).filter((part) => part && part !== name).join(" "); },
      contains: (name) => this.className.split(/\s+/).includes(name),
    };
  }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { for (const child of this.children) child.parentNode = null; this.children = []; this.append(...nodes); }
  addEventListener(type, run, options = false) { const list = this.listeners.get(type) || []; list.push({ run, capture: options === true || options?.capture === true }); this.listeners.set(type, list); }
  removeEventListener(type, run, options = false) { const capture = options === true || options?.capture === true; this.listeners.set(type, (this.listeners.get(type) || []).filter((entry) => entry.run !== run || entry.capture !== capture)); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  removeAttribute(name) { delete this.attrs[name]; }
  focus() { this.ownerDocument.activeElement = this; }
  contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
  all() { return [this, ...this.children.flatMap((child) => child.all())]; }
  querySelector(selector) { return this.all().find((node) => matches(node, selector)) || null; }
  querySelectorAll(selector) { return this.all().filter((node) => matches(node, selector)); }
  get text() { return [this.textContent, ...this.children.map((child) => child.text)].join(" "); }
}
globalThis.Element ||= El;

function matches(node, selector) { return selector.startsWith("#") ? node.id === selector.slice(1) : selector.startsWith(".") ? node.classList.contains(selector.slice(1)) : node.tag === selector.toLowerCase(); }

function dispatch(target, type, extra = {}) {
  // A browser does not deliver these to a disabled button; the page hears nothing either.
  if (target.disabled && target.tag === "button" && !type.startsWith("key")) return { defaultPrevented: false };
  const path = [];
  for (let node = target; node; node = node.parentNode) path.unshift(node);
  const event = {
    type, target, defaultPrevented: false, stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; },
    ...extra,
  };
  for (const capture of [true, false]) {
    for (const node of capture ? path : [...path].reverse()) {
      for (const entry of (node.listeners.get(type) || []).filter((item) => item.capture === capture)) {
        entry.run(event);
        if (event.stopped) return event;
      }
    }
  }
  return event;
}

const IDS = [
  ["node-view", "div"], ["node-talk", "button"], ["node-stop", "button"], ["node-send", "button"],
  ["node-again", "button"], ["node-leave", "button"], ["node-waiting", "button"],
  ["node-caption", "p"], ["node-heard", "p"], ["node-text", "textarea"], ["node-projects", "div"],
];

function harness({ search = "", stored = null, microphone = true, projects = [], brokenStorage = false, holdSubmit = false, failSubmit = false } = {}) {
  const doc = new El("document");
  doc.body = new El("body");
  Object.assign(doc, { documentElement: doc.body, activeElement: null, hidden: false });
  doc.append(doc.body);
  doc.body.ownerDocument = doc;
  doc.createElement = (tag) => { const node = new El(tag); node.ownerDocument = doc; return node; };
  const el = {};
  for (const [id, tag] of IDS) { el[id] = doc.createElement(tag); el[id].id = id; doc.body.append(el[id]); }
  const data = new Map(stored === null ? [] : [["faraday-node-mode", stored]]);
  const blocked = () => { throw new Error("storage blocked"); };
  const storage = {
    getItem: (key) => brokenStorage ? blocked() : data.get(key) ?? null,
    setItem: (key, value) => brokenStorage ? blocked() : data.set(key, String(value)),
    removeItem: (key) => brokenStorage ? blocked() : data.delete(key),
  };
  const calls = [];
  let release;
  const live = {
    microphone,
    startRecording: () => { calls.push(["start"]); return Promise.resolve(); },
    stopRecording: () => calls.push(["stop"]),
    submit: (text) => {
      calls.push(["submit", text]);
      if (failSubmit) return Promise.reject(new Error("connection gone"));
      return holdSubmit ? new Promise((done) => { release = done; }) : Promise.resolve();
    },
    stopRun: () => calls.push(["stopRun"]),
    projects: () => projects,
    chooseProject: (path) => calls.push(["choose", path]),
    openApprovals: () => calls.push(["approvals"]),
  };
  const view = new NodeView({ document: doc, live, clock: () => 1000, storage, location: { search }, setTimer: () => 0, clearTimer: () => {} });
  const settle = async () => { for (let i = 0; i < 5; i += 1) await new Promise(setImmediate); };
  const fireOn = async (node, type, extra) => { const event = dispatch(node, type, extra); await settle(); return event; };
  return {
    view, doc, el, calls, storage, live,
    fire: (id, type, extra) => fireOn(el[id], type, extra),
    fireOn,
    settle,
    caption: () => el["node-caption"].textContent || el["node-caption"].text,
    release: () => release?.(),
  };
}

const tap = async (h) => {
  await h.fire("node-talk", "pointerdown", { pointerId: 9, button: 0, buttons: 1, isPrimary: true });
  await h.fire("node-talk", "pointerup", { pointerId: 9, button: 0 });
};
const named = (calls, name) => calls.filter(([kind]) => kind === name);
test("?node=1 enters, the button leaves, and the choice is remembered; broken storage is fine", async () => {
  const first = harness({ search: "?node=1" });
  assert.equal(first.view.active, true);
  assert.equal(first.doc.body.classList.contains("node-mode"), true);
  await first.fire("node-leave", "click", { button: 0 });
  assert.equal(first.view.active, false);
  assert.equal(first.doc.body.classList.contains("node-mode"), false);
  assert.equal(first.storage.getItem("faraday-node-mode"), null);

  const remembered = harness({ stored: "1" });
  assert.equal(remembered.view.active, true);
  const plain = harness();
  assert.equal(plain.view.active, false);
  plain.view.enter();
  assert.equal(plain.view.active, true);
  await plain.fire("node-leave", "click", { button: 0 });
  assert.equal(plain.storage.getItem("faraday-node-mode"), null);

  const broken = harness({ search: "?node=1", brokenStorage: true });
  assert.equal(broken.view.active, true);
  await broken.fire("node-leave", "click", { button: 0 });
  assert.equal(broken.view.active, false);
});
test("entering hides nothing that needs the person: waiting count opens the approvals", async () => {
  const h = harness();
  h.view.enter();
  h.view.handle("waiting", 2);
  assert.equal(h.el["node-waiting"].hidden, false);
  assert.match(h.el["node-waiting"].text, /2 need you/);
  await h.fire("node-waiting", "click", { button: 0 });
  assert.equal(named(h.calls, "approvals").length, 1);
  h.view.handle("waiting", 1);
  assert.match(h.el["node-waiting"].text, /1 needs you/);
  h.view.handle("waiting", 0);
  assert.equal(h.el["node-waiting"].hidden, true);
});
test("Talk works by pointer and by Space, and one pointer at a time", async () => {
  const h = harness();
  h.view.enter();
  await h.fire("node-talk", "pointerdown", { pointerId: 1, button: 0, buttons: 1, isPrimary: true });
  assert.deepEqual(named(h.calls, "start"), [["start"]]);
  assert.match(h.caption(), /Listening/i);
  await h.fire("node-talk", "pointerup", { pointerId: 1, button: 0 });
  assert.deepEqual(named(h.calls, "stop"), [["stop"]]);
  h.view.handle("noSpeech"); // the take is over; Talk opens again only then

  await h.fire("node-talk", "pointerdown", { pointerId: 2, button: 2, buttons: 2 });
  assert.equal(named(h.calls, "start").length, 1, "only the primary button talks");
  await h.fire("node-talk", "pointerdown", { pointerId: 3, button: 0, buttons: 1 });
  assert.equal(named(h.calls, "start").length, 2);
  await h.fire("node-talk", "pointerdown", { pointerId: 4, button: 0, buttons: 1 });
  assert.equal(named(h.calls, "start").length, 2, "one pointer at a time");
  await h.fire("node-talk", "pointerup", { pointerId: 4, button: 0 });
  assert.equal(named(h.calls, "stop").length, 2);
  h.view.handle("transcript", "from the second finger");
  assert.equal(h.el["node-heard"].textContent, "");

  await h.fire("node-talk", "keydown", { code: "Space", key: " ", repeat: false });
  await h.fire("node-talk", "keydown", { code: "Space", key: " ", repeat: true });
  assert.equal(named(h.calls, "start").length, 3, "key repeat cannot start twice");
  await h.fire("node-talk", "keyup", { code: "Space", key: " " });
  assert.equal(named(h.calls, "stop").length, 3);
  h.el["node-text"].focus();
  await h.fire("node-text", "keydown", { code: "Space", key: " ", repeat: false });
  assert.equal(named(h.calls, "start").length, 3, "Space in a text box types a space");
});
test("a cancelled touch stops recording while sliding off with captured pointer keeps recording", async () => {
  {
    const h = harness();
    h.view.enter();
    await h.fire("node-talk", "pointerdown", { pointerId: 5, button: 0 });
    await h.fire("node-talk", "pointercancel", { pointerId: 5 });
    assert.equal(named(h.calls, "stop").length, 1, "pointercancel");
    h.view.handle("transcript", "late words");
    assert.equal(h.el["node-heard"].textContent, "");
    assert.equal(h.el["node-send"].hidden, true);
  }
  {
    const h = harness();
    h.view.enter();
    await h.fire("node-talk", "pointerdown", { pointerId: 6, button: 0 });
    await h.fire("node-talk", "pointerleave", { pointerId: 6 });
    assert.equal(named(h.calls, "stop").length, 0, "pointerleave keeps recording");
    await h.fire("node-talk", "pointerup", { pointerId: 6, button: 0 });
    assert.equal(named(h.calls, "stop").length, 1, "pointerup stops cleanly");
  }
  const h = harness();
  h.view.enter();
  await tap(h);
  await tap(h);
  h.view.handle("noSpeech");
  assert.equal(named(h.calls, "submit").length, 0, "a double tap sends nothing");
  await h.fire("node-talk", "pointerdown", { pointerId: 1, button: 0 });
  await h.fire("node-talk", "pointerdown", { pointerId: 2, button: 0 });
  await h.fire("node-talk", "pointerup", { pointerId: 2, button: 0 });
  assert.equal(named(h.calls, "stop").length, 2, "the second finger cancels, once");
  h.view.handle("transcript", "two fingers");
  assert.equal(h.el["node-heard"].textContent, "");
});
test("what was heard is shown as text with Send and Try again, and stays text", async () => {
  const h = harness();
  h.view.enter();
  await tap(h);
  h.view.handle("transcript", "<img onerror=x>");
  assert.equal(h.el["node-heard"].textContent, "<img onerror=x>");
  assert.equal(h.el["node-view"].querySelectorAll("img").length, 0);
  assert.equal(h.el["node-send"].hidden, false);
  assert.equal(h.el["node-again"].hidden, false);
  assert.equal(named(h.calls, "submit").length, 0, "a transcript alone never sends");
  await h.fire("node-again", "click", { button: 0 });
  assert.equal(h.el["node-heard"].textContent, "");
  assert.equal(h.el["node-send"].hidden, true);
});
test("Send submits once even when pressed twice, and a refusal puts the words back", async () => {
  const h = harness({ holdSubmit: true });
  h.view.enter();
  await tap(h);
  h.view.handle("transcript", "hello");
  await h.fire("node-send", "click", { button: 0 });
  await h.fire("node-send", "click", { button: 0 });
  assert.deepEqual(named(h.calls, "submit"), [["submit", "hello"]]);
  h.release();
  await h.settle();
  assert.equal(h.el["node-stop"].hidden, false);
  const failed = harness({ failSubmit: true });
  failed.view.enter();
  await tap(failed);
  failed.view.handle("transcript", "try me");
  await failed.fire("node-send", "click", { button: 0 });
  assert.match(failed.el["node-heard"].textContent, /try me/);
  assert.match(failed.caption(), /could not|did not|failed|try again|error/i);
  assert.equal(failed.el["node-send"].hidden, false);
});
test("a dropped connection says so, keeps the words, reconnects, and sends nothing twice", async () => {
  const h = harness({ holdSubmit: true });
  h.view.enter();
  await tap(h);
  h.view.handle("transcript", "keep this");
  h.view.handle("offline");
  assert.match(h.caption(), /Offline/i);
  await h.fire("node-send", "click", { button: 0 });
  assert.equal(named(h.calls, "submit").length, 0);
  h.view.handle("online");
  assert.match(h.el["node-heard"].textContent, /keep this/);
  await h.fire("node-send", "click", { button: 0 });
  assert.deepEqual(named(h.calls, "submit"), [["submit", "keep this"]]);
  h.release();
  await h.settle();
  h.view.handle("offline");
  h.view.handle("online");
  assert.equal(named(h.calls, "submit").length, 1);
  h.view.handle("runEnded");
  assert.match(h.caption(), /Ready/i);
});
test("without a microphone there is a text box with a visible Send button, and clicking Send or Enter submits", async () => {
  const h = harness({ microphone: false });
  h.view.enter();
  assert.equal(h.el["node-talk"].disabled, true);
  assert.match(h.caption(), /microphone/i);
  assert.equal(h.el["node-text"].hidden, false);
  assert.equal(h.el["node-send"].hidden, false);
  assert.equal(h.el["node-send"].disabled, true);

  h.el["node-text"].value = "typed via button";
  await h.fire("node-text", "input");
  assert.equal(h.el["node-send"].disabled, false);
  await h.fire("node-send", "click", { button: 0 });
  assert.deepEqual(named(h.calls, "submit"), [["submit", "typed via button"]]);
  assert.equal(h.el["node-text"].value, "");
  h.view.handle("runEnded");

  h.el["node-text"].value = "typed words";
  await h.fire("node-text", "keydown", { key: "Enter", code: "Enter" });
  assert.deepEqual(named(h.calls, "submit"), [["submit", "typed via button"], ["submit", "typed words"]]);
});
test("with no project chosen it asks which, with large choices, and choosing one unlocks Talk", async () => {
  const projects = [{ path: "/a", name: "Alpha" }, { path: "/b", name: "Beta" }];
  const h = harness({ projects });
  h.view.enter();
  assert.match(h.caption(), /project/i);
  assert.equal(h.el["node-talk"].disabled, true);
  assert.equal(h.el["node-send"].hidden || h.el["node-send"].disabled, true);
  const choices = h.el["node-projects"].querySelectorAll("button");
  assert.deepEqual(choices.map((button) => button.textContent.trim()), ["Alpha", "Beta"]);
  await h.fireOn(choices[1], "click", { button: 0 });
  assert.deepEqual(named(h.calls, "choose"), [["choose", "/b"]]);
  assert.equal(h.el["node-talk"].disabled, false);
});
test("the caption is a polite live region and focus goes to what just appeared", async () => {
  const h = harness();
  h.view.enter();
  assert.equal(h.el["node-caption"].getAttribute("aria-live"), "polite");
  await tap(h);
  h.view.handle("transcript", "new words");
  assert.ok([h.el["node-send"], h.el["node-heard"]].includes(h.doc.activeElement), "focus moved to the new thing");
});
test("leaving stops recording and gives the page back as it was", async () => {
  const h = harness();
  h.view.enter();
  await h.fire("node-talk", "pointerdown", { pointerId: 1, button: 0 });
  await h.fire("node-leave", "click", { button: 0 });
  assert.equal(named(h.calls, "stop").length, 1);
  assert.equal(h.view.active, false);
  assert.equal(h.doc.body.classList.contains("node-mode"), false);
  await h.fire("node-talk", "pointerup", { pointerId: 1 });
  assert.equal(named(h.calls, "stop").length, 1);
});
test("a very long transcript or reply keeps Stop on screen", async () => {
  const h = harness({ holdSubmit: true });
  h.view.enter();
  await tap(h);
  h.view.handle("transcript", "x".repeat(20_000));
  assert.equal(h.el["node-heard"].textContent.length, 20_000);
  await h.fire("node-send", "click", { button: 0 });
  h.release();
  await h.settle();
  h.view.handle("waiting", 3);
  assert.equal(h.el["node-stop"].hidden, false);
  assert.equal(h.el["node-stop"].disabled, false);
  assert.equal(h.el["node-waiting"].hidden, false);
});
test("the live page loads node mode from this computer only", () => {
  const html = readFileSync(new URL("../live.html", import.meta.url), "utf8");
  const sources = [
    html,
    readFileSync(new URL("../live/node.js", import.meta.url), "utf8"),
    readFileSync(new URL("../live/node.css", import.meta.url), "utf8"),
  ].join("\n");
  assert.doesNotMatch(sources, /https?:\/\//i);
  assert.match(html, /\/faraday\/assets\/live\/node\.js/);
  assert.match(html, /\/faraday\/assets\/live\/node\.css/);
});

test("letting go waits for the words and says so; calling it off says to throw the recording away", async () => {
  const h = harness();
  const how = [];
  h.live.stopRecording = (options) => how.push(options?.discard === true);
  h.view.enter();
  await tap(h);
  assert.match(h.caption(), /working out/i);
  assert.equal(h.el["node-talk"].disabled, true);
  h.view.handle("noSpeech");
  await h.fire("node-talk", "pointerdown", { pointerId: 5, button: 0 });
  await h.fire("node-talk", "pointercancel", { pointerId: 5 });
  await h.fire("node-talk", "pointerdown", { pointerId: 6, button: 0 });
  h.view.leave();
  assert.deepEqual(how, [false, true, true]);
});

test("letting go always closes the microphone, wherever the finger is", async () => {
  const h = harness();
  h.view.enter();
  await h.fire("node-talk", "pointerdown", { pointerId: 1, button: 0, isPrimary: true });
  assert.equal(h.el["node-talk"].disabled, false, "a button that turns itself off mid-press never hears the release");
  await h.fireOn(h.doc.body, "pointerup", { pointerId: 1, button: 0 });
  assert.equal(named(h.calls, "stop").length, 1);
  assert.equal(h.el["node-talk"].disabled, true, "and it is off until the words arrive");
});

test("a connection that drops mid-sentence closes the microphone and drops the take", async () => {
  for (const release of ["pointer", "space"]) {
    const h = harness();
    const how = [];
    h.live.stopRecording = (options) => how.push(options?.discard === true);
    h.view.enter();
    if (release === "pointer") await h.fire("node-talk", "pointerdown", { pointerId: 1, button: 0 });
    else await h.fire("node-talk", "keydown", { code: "Space", key: " " });
    h.view.handle("offline");
    assert.deepEqual(how, [true], release);
    h.view.handle("online");
    assert.match(h.caption(), /ready/i);
  }
});

test("a real second finger, which is not the primary one, calls the take off", async () => {
  const h = harness();
  const how = [];
  h.live.stopRecording = (options) => how.push(options?.discard === true);
  h.view.enter();
  await h.fire("node-talk", "pointerdown", { pointerId: 1, button: 0, isPrimary: true });
  await h.fire("node-talk", "pointerdown", { pointerId: 2, button: 0, isPrimary: false });
  assert.deepEqual(how, [true]);
});

test("a note that fails while work goes on leaves Stop on screen", async () => {
  const h = harness({ microphone: false, failSubmit: true });
  h.view.enter();
  h.view.handle("runStarted");
  h.el["node-text"].value = "one more thing";
  await h.fire("node-text", "keydown", { key: "Enter" });
  assert.equal(h.el["node-stop"].hidden, false);
  assert.equal(h.el["node-text"].value, "one more thing");
});

test("a project put back to none in the ordinary page is asked for again", async () => {
  const h = harness({ projects: [{ path: "/a", name: "A" }] });
  let chosen = "";
  h.live.selectedProject = () => chosen;
  h.live.chooseProject = (path) => { chosen = path; };
  h.view.enter();
  h.view.chooseProject("/a");
  assert.equal(h.el["node-projects"].hidden, true);
  h.view.leave();
  chosen = "";
  h.view.enter();
  assert.equal(h.el["node-projects"].hidden, false);
});
