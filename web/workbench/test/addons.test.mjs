import test from "node:test";
import assert from "node:assert/strict";
import { AddonsView, matches } from "../views/addons.js";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], listeners: {}, textContent: "", value: "", attrs: {}, parentNode: null, hidden: false, open: false }); }
  append(...nodes) { for (const node of nodes) { if (node.parentNode) node.parentNode.children = node.parentNode.children.filter((c) => c !== node); node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { for (const c of this.children) c.parentNode = null; this.children = []; this.append(...nodes); }
  addEventListener(name, run) { (this.listeners[name] ||= []).push(run); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  focus() {}
  all(test) { return [...(test(this) ? [this] : []), ...this.children.flatMap((c) => c.all(test))]; }
  get text() { return [this.textContent, ...this.children.map((c) => c.text)].join(" "); }
}
const item = (id, more = {}) => ({
  id: `connector:${id}`, kind: "connector", name: id, summary: `${id} summary`, publisher: "Someone", group: "code",
  label: "not_started", checked_at: "", state: "off", needs: [], can: ["Look at pages"], leaves_computer: ["Page addresses"],
  source: "https://github.com/a/b", details: { command: `npx -y ${id}@1.0.0`, license: "MIT", version: "1.0.0" }, ...more,
});
async function view(items, { more = {}, post = async () => ({ ok: true, tools: ["a"] }), confirm = () => true } = {}) {
  const gets = [], posts = [], asked = [], waits = [];
  let now = 1000;
  const mount = new Node("div");
  const made = new AddonsView({
    document: { createElement: (tag) => new Node(tag) },
    confirm: (text) => { asked.push(text); return confirm(text); },
    clock: () => now,
    api: {
      get: async (path) => { gets.push(path); if (items instanceof Error) throw items; return { ok: true, items, found_skills: 0, gone: [], problems: [], ...more }; },
      post: async (path, body, options) => { posts.push([path, body]); waits.push(options?.timeoutMs); return post(path, body); },
    },
  });
  made.attach(mount);
  const settle = async () => { for (let i = 0; i < 5; i += 1) await new Promise(setImmediate); };
  await settle();
  const fire = async (node, name, event = {}) => { for (const run of node.listeners[name] || []) await run({ target: node, preventDefault() {}, ...event }); await settle(); };
  const button = (label) => made.root.all((n) => n.tag === "button" && n.textContent === label)[0];
  const press = async (label) => { const b = button(label); assert.ok(b, `no button "${label}" in: ${made.root.text}`); await fire(b, "click"); };
  const search = async (words) => { const box = made.root.all((n) => n.tag === "input" && n.type === "search")[0]; box.value = words; await fire(box, "input"); };
  return { made, mount, gets, posts, asked, waits, press, button, search, fire, settle, tick: (ms) => { now += ms; } };
}
const outside = (root) => root.all(() => true).filter((n) => n.tag !== "details" && !inDetails(n)).map((n) => n.textContent).join(" ");
function inDetails(n) { for (let p = n; p; p = p.parentNode) if (p.tag === "details") return true; return false; }

test("groups show in order with plain names, and empty groups are not drawn", async () => {
  const { made } = await view([item("m", { group: "email" }), item("c"), item("h", { group: "home" }), item("y", { group: "yours" })]);
  const heads = made.root.all((n) => n.tag === "h3").map((n) => n.textContent);
  assert.deepEqual(heads, ["Email and calendar", "Code", "Home", "Made by me"]);
});

test("a card says its name, one sentence, who makes it, its state and one thing to press", async () => {
  const { made, button } = await view([item("a"), item("b", { state: "needs_you", needs: ["B_KEY"] }), item("c", { state: "on" })]);
  for (const words of ["a summary", "Someone", "Off", "Needs you", "On"]) assert.ok(made.root.text.includes(words), words);
  for (const label of ["Turn on", "Set up", "Manage"]) assert.ok(button(label), label);
});

test("where it comes from is said in words", async () => {
  const { made } = await view([item("a", { label: "checked", checked_at: "2026-12-01" }), item("b"), item("c", { label: "yours" }), item("d", { label: "faraday" })]);
  for (const words of ["Checked by Faraday on 2026-12-01", "Not started by Faraday yet", "Yours", "Part of Faraday"]) assert.ok(made.root.text.includes(words), words);
});

test("no variable name, package or command is on a closed card", async () => {
  const { made } = await view([item("a", { state: "needs_you", needs: ["SECRET_NAME"] })]);
  assert.doesNotMatch(outside(made.root), /SECRET_NAME|npx|@1\.0\.0/);
});

test("search looks at the name, sentence, maker, group and what it can do; every word, any case", async () => {
  const a = item("a", { name: "Playwright", summary: "Drive a browser", publisher: "Microsoft", can: ["Take pictures"] });
  for (const words of ["PLAY", "browser drive", "microsoft", "code", "pictures", "  "]) assert.equal(matches(a, words), true, words);
  for (const words of ["notion", "browser notion", "npx"]) assert.equal(matches(a, words), false, words);
  assert.equal(matches({ name: null }, "x"), false);
});

test("nothing found says so and the search can be cleared", async () => {
  const { made, search, press } = await view([item("a")]);
  await search("zebra");
  assert.match(made.root.text, /Nothing matches/);
  await press("Clear search");
  assert.ok(made.root.text.includes("a summary"));
});

test("opening a card says what it can do, what leaves the computer, and that it runs outside the sandbox", async () => {
  const { made, press, button } = await view([item("a", { state: "on" })]);
  assert.equal(button("Manage").getAttribute("aria-expanded"), "false");
  await press("Manage");
  for (const words of ["Look at pages", "Page addresses", "outside the sandbox", "MIT", "https://github.com/a/b"]) assert.ok(made.root.text.includes(words), words);
  assert.ok(button("Turn off"));
});

test("turning on confirms with the maker, the program and its version, then installs and enables once", async () => {
  const { posts, asked, press, made } = await view([item("a")]);
  await press("Turn on");
  assert.equal(asked.length, 1);
  for (const words of ["Someone", "npx -y a@1.0.0", "internet"]) assert.ok(asked[0].includes(words), words);
  assert.deepEqual(posts, [["/connectors/install", { id: "a" }], ["/connectors/enable", { id: "a" }]]);
  assert.match(made.root.text, /is on\. It offers 1 tool\./);
});

test("a declined confirm does nothing", async () => {
  const { posts, press } = await view([item("a")], { confirm: () => false });
  await press("Turn on");
  assert.deepEqual(posts, []);
});

test("a failed start says it is still off, with the reason under Details", async () => {
  const { made, press } = await view([item("a")], { post: async (path) => { if (path.endsWith("enable")) throw new Error("spawn npx ENOENT"); return { ok: true }; } });
  await press("Turn on");
  assert.match(outside(made.root), /did not start, so it is still off/);
  assert.doesNotMatch(outside(made.root), /ENOENT/);
  assert.match(made.root.text, /ENOENT/);
});

test("an answer that says no is a failure too", async () => {
  const { made, press } = await view([item("a")], { post: async () => ({ ok: false, reason: "it still needs X" }) });
  await press("Turn on");
  assert.match(outside(made.root), /still off/);
});

test("a saved key leaves the box empty and is nowhere in the page", async () => {
  const { made, posts, press } = await view([item("a", { state: "needs_you", needs: ["B_KEY"] })]);
  await press("Set up");
  const box = made.root.all((n) => n.tag === "input" && n.type === "password")[0];
  box.value = "top-secret";
  await press("Save key");
  assert.deepEqual(posts, [["/workbench/connectors/secret", { env: "B_KEY", env_name: "B_KEY", value: "top-secret" }]]);
  assert.equal(made.root.all((n) => n.value === "top-secret").length, 0);
  assert.doesNotMatch(made.root.text, /top-secret/);
});

test("turning off posts once", async () => {
  const { posts, press } = await view([item("a", { state: "on" })]);
  await press("Manage");
  await press("Turn off");
  assert.deepEqual(posts, [["/connectors/disable", { id: "a" }]]);
});

test("a redraw keeps the search, the open card and a half-typed key, and does not load again at once", async () => {
  const { made, gets, press, search, settle, tick } = await view([item("a", { state: "needs_you", needs: ["B_KEY"] }), item("z", { name: "Zed" })]);
  await search("a");
  await press("Set up");
  const box = made.root.all((n) => n.tag === "input" && n.type === "password")[0];
  box.value = "half";
  made.attach(new Node("div"));
  await settle();
  assert.equal(gets.length, 1);
  tick(60_000);
  made.attach(new Node("div"));
  await settle();
  assert.equal(gets.length, 1, "a key is being typed");
  assert.equal(made.root.all((n) => n.tag === "input" && n.type === "password")[0].value, "half");
  assert.equal(made.root.all((n) => n.tag === "input" && n.type === "search")[0].value, "a");
});

test("it loads again later when nothing is being typed", async () => {
  const { made, gets, settle, tick } = await view([item("a")]);
  tick(16_000);
  made.attach(new Node("div"));
  await settle();
  assert.equal(gets.length, 2);
  made.attach(null);
  assert.equal(gets.length, 2);
});

test("text from outside is text", async () => {
  const { made } = await view([item("a", { name: "<img onerror=x>", summary: "<b>x</b>" })]);
  assert.ok(made.root.text.includes("<img onerror=x>"));
  assert.equal(made.root.all((n) => n.tag === "img" || n.tag === "b").length, 0);
});

test("problems and what is gone are said at the top", async () => {
  const { made } = await view([item("a")], { more: { gone: ["github"], problems: [{ source: "skills", reason: "OSError" }] } });
  assert.match(made.root.text, /github is no longer offered and is off/);
  assert.match(made.root.text, /Skills could not be read/);
});

test("found skills are one row", async () => {
  const { made } = await view([item("a")], { more: { found_skills: 80 } });
  assert.match(made.root.text, /80 skills found on this computer/);
});

test("a page that cannot be read says so and can be tried again", async () => {
  const { made, gets, press } = await view(new Error("the service is away"));
  assert.match(made.root.text, /could not be read/);
  await press("Try again");
  assert.equal(gets.length, 2);
});

test("a skill, plugin or account has no button that would start a program", async () => {
  const { button, made } = await view([item("s", { id: "skill:s", kind: "skill" }), item("p", { id: "plugin:p", kind: "plugin" }), item("g", { id: "account:google:Home", kind: "account", state: "on" })]);
  assert.equal(button("Turn on"), undefined);
  assert.ok(made.root.text.includes("s summary"));
});

test("what an add-on does can be read before it is turned on", async () => {
  const { made, press, posts, asked } = await view([item("a")]);
  await press("About");
  for (const words of ["Look at pages", "Page addresses", "outside the sandbox"]) assert.ok(made.root.text.includes(words), words);
  assert.deepEqual([posts, asked], [[], []]);
  await press("Turn on");
  assert.match(asked[0], /Page addresses/);
  assert.match(asked[0], /outside the sandbox/);
});

test("a skill or account can be read about too, without talk of programs", async () => {
  const { made, press } = await view([item("s", { id: "skill:s", kind: "skill", details: { command: "", license: "", version: "" } })]);
  await press("About");
  assert.ok(made.root.text.includes("Look at pages"));
  assert.doesNotMatch(made.root.text, /outside the sandbox/);
});

test("saving one key keeps the other half-typed one", async () => {
  const { made, press, fire } = await view([item("a", { state: "needs_you", needs: ["ONE", "TWO"] })]);
  await press("Set up");
  const boxes = () => made.root.all((n) => n.tag === "input" && n.type === "password");
  boxes()[0].value = "first";
  boxes()[1].value = "half";
  await fire(made.root.all((n) => n.tag === "button" && n.textContent === "Save key")[0], "click");
  assert.deepEqual(boxes().map((b) => b.value), ["", "half"]);
});

test("a load that ends while a key is being typed does not wipe it", async () => {
  let release;
  const { made, press, settle, tick } = await view([item("a", { state: "needs_you", needs: ["ONE"] })]);
  await press("Set up");
  const get = made.api.get;
  made.api.get = (path) => new Promise((done) => { release = () => done(get(path)); });
  tick(16_000);
  made.attach(new Node("div"));
  made.root.all((n) => n.type === "password")[0].value = "half";
  release();
  await settle();
  assert.equal(made.root.all((n) => n.type === "password")[0].value, "half");
});

test("while it loads for the first time it says so, and only then", async () => {
  let release;
  const made = new AddonsView({
    document: { createElement: (tag) => new Node(tag) }, confirm: () => true, clock: () => 1,
    api: { get: () => new Promise((done) => { release = () => done({ ok: true, items: [item("a")], found_skills: 0, gone: [], problems: [] }); }) },
  });
  made.attach(new Node("div"));
  assert.match(made.root.text, /Loading your add-ons/);
  release();
  for (let i = 0; i < 5; i += 1) await new Promise(setImmediate);
  assert.doesNotMatch(made.root.text, /Loading your add-ons/);
});

test("what is part of Faraday says Built in, never On, because it may not be set up", async () => {
  const { made, button } = await view([item("t", { state: "built_in", label: "faraday", details: { command: "", license: "", version: "" } })]);
  assert.ok(made.root.text.includes("Built in"));
  assert.equal(made.root.all((n) => n.textContent === "On").length, 0);
  assert.ok(button("About"));
});

test("the first start is given minutes, and the person is told why", async () => {
  let release;
  const { made, press, waits } = await view([item("a")], { post: (path) => (path.endsWith("enable") ? new Promise((done) => { release = () => done({ ok: true, tools: [] }); }) : { ok: true }) });
  const pressed = press("Turn on");
  for (let i = 0; i < 5; i += 1) await new Promise(setImmediate);
  assert.match(made.root.text, /can take a few minutes the first time/);
  release();
  await pressed;
  assert.ok(waits[1] >= 240_000);
});

const named = (root, name) => root.all((n) => n.tag === "button" && n.getAttribute("aria-label") === name)[0];

test("something that is not a connector cannot be turned off from here", async () => {
  for (const id of ["skill:s", "plugin:p", "account:google:Home"]) {
    const { press, button } = await view([item("s", { id, kind: id.split(":")[0], state: "on", details: { command: "", license: "", version: "" } })]);
    await press("About");
    assert.equal(button("Turn off"), undefined, id);
  }
});

test("a key that could not be saved is still in its box", async () => {
  const { made, press } = await view([item("a", { state: "needs_you", needs: ["ONE"] })], { post: async () => { throw new Error("away"); } });
  await press("Set up");
  const box = () => made.root.all((n) => n.type === "password")[0];
  box().value = "typed";
  await press("Save key");
  assert.equal(box().value, "typed");
  assert.match(made.root.text, /could not be saved/);
});

test("saving an empty box says what to do", async () => {
  const { made, press, posts } = await view([item("a", { state: "needs_you", needs: ["ONE"] })]);
  await press("Set up");
  made.root.all((n) => n.type === "password")[0].value = "  ";
  await press("Save key");
  assert.deepEqual(posts, []);
  assert.match(made.root.text, /Paste the key first/);
});

test("a folder is asked for as a folder, in plain sight", async () => {
  const { made, press, button } = await view([item("f", { state: "needs_you", needs: ["CONNECTOR_ROOT"] })]);
  await press("Set up");
  assert.ok(made.root.text.includes("Folder on this computer"));
  assert.equal(made.root.all((n) => n.type === "password").length, 0);
  assert.ok(button("Save folder"));
});

test("every button says which add-on it is for, to a screen reader", async () => {
  const { made, press } = await view([item("a", { name: "Alpha" }), item("b", { name: "Beta", state: "needs_you", needs: ["K"] })]);
  await press("Set up");
  for (const label of ["Turn on Alpha", "About Alpha", "Set up Beta", "Save key for Beta"]) assert.ok(named(made.root, label), label);
});

test("boxes have ids, so the App can give focus back after a redraw", async () => {
  const { made, press } = await view([item("a", { state: "needs_you", needs: ["ONE", "TWO"] })]);
  await press("Set up");
  const ids = made.root.all((n) => n.tag === "input").map((n) => n.id);
  assert.equal(ids.filter(Boolean).length, 3);
  assert.equal(new Set(ids).size, 3);
});

test("a failed start is said on its own card", async () => {
  const { made, press } = await view([item("a", { name: "Alpha" }), item("b")], { post: async (path) => { if (path.endsWith("enable")) throw new Error("ENOENT"); return { ok: true }; } });
  await press("Turn on");
  const card = made.root.all((n) => n.tag === "article" && n.text.includes("Alpha"))[0];
  assert.match(card.text, /Did not start, so it is still off/);
  assert.equal(card.all((n) => n.attrs.role === "alert").length, 1);
});

test("one that changed since it was turned on says why it is off", async () => {
  const { made } = await view([item("a", { name: "Alpha" })], { more: { changed: ["a"] } });
  assert.match(made.root.text, /Alpha changed and is off until you turn it on again/);
});

test("a service on the internet is not called a program on this computer", async () => {
  const { made, press, asked } = await view([item("a", { details: { command: "https://x.example/mcp", license: "", version: "" } })]);
  await press("About");
  assert.doesNotMatch(made.root.text, /runs on this computer/);
  assert.match(made.root.text, /service on the internet/);
  await press("Turn on");
  assert.doesNotMatch(asked[0], /downloads that program/);
});
