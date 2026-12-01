import test from "node:test";
import assert from "node:assert/strict";
import { DirectoriesView, whereFound } from "../views/directories.js";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], listeners: {}, textContent: "", value: "", attrs: {}, parentNode: null }); }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  addEventListener(name, run) { (this.listeners[name] ||= []).push(run); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  all(check) { return [...(check(this) ? [this] : []), ...this.children.flatMap((child) => child.all(check))]; }
  get tagName() { return this.tag.toUpperCase(); }
  get text() { return [this.textContent, ...this.children.map((child) => child.text)].join(" "); }
}
const settle = async () => { for (let i = 0; i < 12; i += 1) await Promise.resolve(); };
const HOSTS = ["api.github.com", "raw.githubusercontent.com", "geminicli.com"];
const DIRS = [{ id: "claude", name: "Claude's", at: "2026-12-01T10:00:00", count: 3, failed: "" }, { id: "copilot", name: "Copilot's", at: "", count: 0, failed: "it answered 404" }];
const ENTRY = { key: "k", name: "One", summary: "s", publisher: "Acme", repository: "https://github.com/acme/one", path: "", commit: "a".repeat(40), license: "MIT", in: ["claude", "gemini"] };
const PARTS = { license: "MIT", connections: [{ name: "demo", command: "npx", args: ["-y", "demo@1.0.0"], needs: ["K"] }], skills: [{ name: "hello", description: "hi", warnings: ["scripts present"] }], left_out: [{ what: "hooks", why: "run by themselves" }] };

async function view({ results = [ENTRY], post = {}, yes = true, get } = {}) {
  const asked = [], gets = [], posts = [];
  const made = new DirectoriesView({
    document: { createElement: (tag) => new Node(tag) },
    confirm: (text) => { asked.push(text); return yes; },
    api: {
      get: async (path, query) => { gets.push([path, query]); if (get) return get(path, query); return { hosts: HOSTS, directories: DIRS, results: query?.q ? results : [] }; },
      post: async (path, body, options) => { posts.push([path, body, options]); const answer = post[path]; if (answer instanceof Error) throw answer; return answer; },
    },
  });
  made.attach(new Node("div"));
  await settle();
  const button = (text) => made.root.all((n) => n.tag === "button" && n.textContent === text)[0];
  const press = async (text) => { button(text).listeners.click[0](); await settle(); };
  const search = async (words) => { made.input.value = words; made.root.all((n) => n.tag === "form")[0].listeners.submit[0]({ preventDefault() {} }); await settle(); };
  return { made, asked, gets, posts, press, search, button, text: () => made.root.text };
}

test("opening the page asks no directory and shows nothing from one", async () => {
  const v = await view();
  assert.deepEqual([v.posts, v.asked], [[], []]);
  assert.deepEqual(v.gets, [["/addons/directories", {}]]);
  assert.doesNotMatch(v.text(), /One|Not checked/);
  assert.match(v.text(), /Claude's 3 \(2026-12-01\)/);
  assert.match(v.text(), /Copilot's directory could not be read: it answered 404\./);
});

test("reading the directories names the three addresses first, and no means no", async () => {
  const no = await view({ yes: false });
  await no.press("Read them again");
  for (const host of HOSTS) assert.ok(no.asked[0].includes(host), host);
  assert.equal(no.posts.length, 0);
  const yes = await view({ post: { "/addons/directories/refresh": { directories: DIRS } } });
  await yes.press("Read them again");
  assert.equal(yes.posts.length, 1);
  assert.ok(yes.posts[0][2].timeoutMs > 100_000);
});

test("every card says it is not checked and where it was found", async () => {
  const v = await view();
  await v.search("one");
  assert.match(v.text(), /Not checked by Faraday\. In Claude's and Gemini's directories\. By Acme\. https:\/\/github\.com\/acme\/one/);
  assert.equal(whereFound({ in: ["copilot"] }), "Not checked by Faraday. In Copilot's directory");
});

test("an add-on without a fixed version has no button", async () => {
  const v = await view({ results: [{ ...ENTRY, commit: "" }] });
  await v.search("one");
  assert.match(v.text(), /No fixed version/);
  assert.equal(v.button("See what is in it"), undefined);
});

test("what is in it, what is left out and the license are shown before anything can be added", async () => {
  const v = await view({ post: { "/addons/directories/fetch": PARTS } });
  await v.search("one");
  await v.press("See what is in it");
  assert.deepEqual(v.posts[0].slice(0, 2), ["/addons/directories/fetch", { key: "k", commit: ENTRY.commit }]);
  for (const part of ["runs npx -y demo@1.0.0", "Needs K", "Skill hello: hi", "scripts present", "1 left out", "hooks: run by themselves", "License: MIT", ENTRY.commit]) assert.ok(v.text().includes(part), part);
  assert.ok(v.button("Add the ticked ones"));
});

test("only the ticked ones are added, once, after a yes that names them", async () => {
  const v = await view({ post: { "/addons/directories/fetch": PARTS, "/addons/directories/install": { ok: false, results: [{ kind: "skill", name: "hello", state: "added" }, { kind: "connection", name: "demo", state: "refused", reason: "taken" }] } } });
  await v.search("one");
  await v.press("See what is in it");
  const tick = v.made.root.all((n) => n.type === "checkbox")[0];
  tick.checked = false;
  tick.listeners.change[0]();
  const add = v.button("Add the ticked ones");
  add.listeners.click[0]();
  add.listeners.click[0]();
  await settle();
  const sent = v.posts.filter(([path]) => path.endsWith("install"));
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0][1], { key: "k", commit: ENTRY.commit, connections: [], skills: ["hello"] });
  assert.match(v.asked.at(-1), /skill hello/);
  assert.doesNotMatch(v.asked.at(-1), /connection demo/);
  assert.match(v.text(), /skill hello: added, turned off/);
  assert.match(v.text(), /connection demo: not added: taken/);
  assert.equal(v.button("Add the ticked ones"), undefined);
});

test("a closed license offers no way to add", async () => {
  const v = await view({ post: { "/addons/directories/fetch": { ...PARTS, license: "" } } });
  await v.search("one");
  await v.press("See what is in it");
  assert.match(v.text(), /cannot be added/);
  assert.equal(v.button("Add the ticked ones"), undefined);
  assert.ok(v.made.root.all((n) => n.type === "checkbox").every((n) => n.disabled));
});

test("a failure is said and the page stays usable", async () => {
  const v = await view({ post: { "/addons/directories/fetch": new Error("it took too long to fetch") } });
  await v.search("one");
  await v.press("See what is in it");
  assert.match(v.text(), /it took too long to fetch/);
  assert.equal(v.button("See what is in it").disabled, false);
});

test("a slower answer to an earlier search never replaces a later one", async () => {
  const waiting = [];
  const v = await view({ get: (_p, query) => (query?.q ? new Promise((done) => waiting.push(done)) : { hosts: HOSTS, directories: [], results: [] }) });
  await v.search("first");
  await v.search("second");
  waiting[1]({ results: [{ ...ENTRY, name: "Second" }], hosts: HOSTS, directories: [] });
  await settle();
  waiting[0]({ results: [{ ...ENTRY, name: "First" }], hosts: HOSTS, directories: [] });
  await settle();
  assert.match(v.text(), /Second/);
  assert.doesNotMatch(v.text(), /First/);
});

test("the tools are asked on a press and each part says when it could not be read", async () => {
  const v = await view({ post: { "/addons/tools": { tools: [{ name: "Gemini", plugins: { ok: false, reason: "did not answer in time", items: [] }, connections: { ok: true, items: [{ name: "a", on: false, ours: true }] } }, { name: "Qwen", plugins: { ok: true, items: [] }, connections: null }] } } });
  assert.equal(v.posts.length, 0);
  await v.press("Look");
  assert.match(v.text(), /Gemini Plugins: could not be read: did not answer in time Connections: a \(off\) \(shared by Faraday\)/);
  assert.match(v.text(), /Qwen Plugins: none Connections: none/);
});

test("strangers' text is only ever text", async () => {
  const v = await view({ results: [{ ...ENTRY, name: "<img src=x onerror=1>" }] });
  await v.search("x");
  assert.ok(v.made.root.all((n) => n.tag === "h3").some((n) => n.textContent === "<img src=x onerror=1>"));
  assert.ok(v.made.root.all((n) => "innerHTML" in n).length === 0);
});

test("damaged answers do not break the page", async () => {
  for (const said of [{}, { directories: 3, results: "x", hosts: null }, { directories: [], results: [{ key: "k" }], hosts: [] }]) {
    const v = await view({ get: () => said });
    await v.search("x");
    assert.match(v.text(), /More add-ons/);
  }
});

test("pressing add with nothing ticked says to tick something and sends nothing", async () => {
  const v = await view({ post: { "/addons/directories/fetch": PARTS } });
  await v.search("one");
  await v.press("See what is in it");
  for (const box of v.made.root.all((n) => n.type === "checkbox")) { box.checked = false; for (const run of box.listeners.change || []) run({ target: box }); }
  const before = v.posts.length;
  await v.press("Add the ticked ones");
  assert.match(v.text(), /Tick at least one item first\./);
  assert.equal(v.posts.length, before);
});

test("the same search is not sent twice while it is waiting", async () => {
  let asked = 0;
  const v = await view({ get: (_p, query) => { if (query?.q) { asked += 1; return new Promise(() => {}); } return { hosts: HOSTS, directories: [], results: [] }; } });
  await v.search("one");
  await v.search("one");
  assert.equal(asked, 1);
  assert.equal(v.button("Search").disabled, true);
});

test("an older search never undoes a newer reading of the directories", async () => {
  let late;
  const fresh = [{ id: "claude", name: "Claude's", at: "2026-12-02T10:00:00", count: 9, failed: "" }];
  let first = true;
  const v = await view({
    get: () => { if (first) { first = false; return { hosts: HOSTS, directories: DIRS, results: [] }; } return new Promise((done) => { late ||= done; if (late !== done) done({ hosts: HOSTS, directories: fresh, results: [] }); }); },
    post: { "/addons/directories/refresh": { directories: fresh } },
  });
  void v.made.look("slow");
  await settle();
  await v.press("Read them again");
  await settle();
  late({ hosts: HOSTS, directories: DIRS, results: [{ ...ENTRY, name: "Stale" }] });
  await settle();
  assert.doesNotMatch(v.text(), /Stale/);
  assert.match(v.text(), /Claude's 9/);
});

test("a first look that fails can be tried again, and the directories can still be read", async () => {
  let fail = true;
  const v = await view({ get: () => { if (fail) throw new Error("not answering"); return { hosts: HOSTS, directories: DIRS, results: [] }; } });
  assert.match(v.text(), /not answering/);
  assert.equal(v.button("Read the directories").disabled, false);
  fail = false;
  await v.press("Try again");
  assert.match(v.text(), /Claude's 3/);
  assert.equal(v.button("Try again"), undefined);
});

test("the search box keeps the keyboard and the caret when the page is drawn again", async () => {
  const v = await view();
  const document = v.made.document;
  Node.prototype.focus = function focus() { document.activeElement = this; };
  Node.prototype.setSelectionRange = function range(a, b) { Object.assign(this, { selectionStart: a, selectionEnd: b }); };
  try {
    const box = v.made.input;
    assert.ok(box.id);
    box.value = "half typ";
    Object.assign(box, { selectionStart: 3, selectionEnd: 5 });
    document.activeElement = box;
    v.made.render();
    assert.notEqual(v.made.input, box);
    assert.equal(document.activeElement, v.made.input);
    assert.deepEqual([v.made.input.value, v.made.input.selectionStart, v.made.input.selectionEnd], ["half typ", 3, 5]);
  } finally { delete Node.prototype.focus; delete Node.prototype.setSelectionRange; }
});

test("after looking inside, the keyboard is still on that card", async () => {
  const v = await view({ post: { "/addons/directories/fetch": PARTS } });
  const document = v.made.document;
  Node.prototype.focus = function focus() { document.activeElement = this; };
  try {
    await v.search("one");
    document.activeElement = v.button("See what is in it");
    await v.press("See what is in it");
    let node = document.activeElement;
    while (node && node.id !== "directories-card-k") node = node.parentNode;
    assert.ok(node, "focus left the card");
    assert.ok(v.made.root.all((n) => n === document.activeElement).length, "focus is on a node that was replaced");
  } finally { delete Node.prototype.focus; }
});
