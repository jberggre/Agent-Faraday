import test from "node:test";
import assert from "node:assert/strict";
import { ServicesView, connectorBody } from "../views/services.js";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], listeners: {}, textContent: "", value: "", className: "", disabled: false, parentNode: null }); }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  addEventListener(name, run) { this.listeners[name] = run; }
  setAttribute() {}
  all(test) { return [...(test(this) ? [this] : []), ...this.children.flatMap((c) => c.all(test))]; }
  get text() { return [this.textContent, ...this.children.map((c) => c.text)].join(" "); }
}
const button = (view, label) => view.root.all((n) => n.tag === "button" && n.textContent === label)[0];
const row = (extra) => ({ id: "notes", name: "<img onerror=x>", kind: "mcp", summary: "s", mcp: { command: ["prog", "-y"] }, missing_env: [], installed: false, enabled: false, owner: true, ...extra });

async function view(rows, { post = async () => ({ ok: true }), confirm = () => true, accounts = { accounts: [], problems: [] } } = {}) {
  const posts = [];
  const api = {
    get: async (path) => { if (path === "/connectors") return { rows }; if (accounts instanceof Error) throw accounts; return accounts; },
    post: async (path, body) => { posts.push([path, body]); return post(path, body); },
  };
  const made = new ServicesView({ document: { createElement: (tag) => new Node(tag) }, api, confirm });
  made.attach(new Node("div"));
  await new Promise(setImmediate);
  return { made, posts };
}

test("turning one on asks first, installs, then starts it", async () => {
  const { made, posts } = await view([row()], { post: async (p) => (p.endsWith("enable") ? { ok: true, tools: ["a", "b"] } : { ok: true }) });
  await button(made, "Turn on").listeners.click();
  assert.deepEqual(posts.map(([p]) => p), ["/connectors/install", "/connectors/enable"]);
  assert.match(made.said.textContent, /2 tools/);
  const no = await view([row()], { confirm: () => false });
  await button(no.made, "Turn on").listeners.click();
  assert.deepEqual(no.posts, []);
});

test("a service that needs a key cannot be turned on, and the key is not kept", async () => {
  const { made, posts } = await view([row({ missing_env: ["NOTES_KEY"] })]);
  assert.equal(button(made, "Turn on").disabled, true);
  const input = made.root.all((n) => n.tag === "input" && n.type === "password")[0];
  input.value = "top" + "-hush";
  await button(made, "Save key").listeners.click();
  assert.equal(posts[0][0], "/workbench/connectors/secret");
  assert.equal(input.value, "");
  assert.doesNotMatch(made.root.text, /top-hush/);
});

test("the owner is told when turning one on downloads a program", async () => {
  const asked = [];
  const { made } = await view([row({ mcp: { command: "npx", args: ["-y", "x"] } })], { confirm: (text) => { asked.push(text); return false; } });
  await button(made, "Turn on").listeners.click();
  assert.match(asked[0], /downloads/);
});

test("names are text, never markup, and a failure is said", async () => {
  const { made } = await view([row({ enabled: true })], { post: async () => { throw new Error("it did not start"); } });
  assert.match(made.root.text, /<img onerror=x>/);
  await button(made, "Turn off").listeners.click();
  assert.match(made.said.textContent, /did not start/);
  assert.equal(button(made, "Turn off").disabled, false);
});

test("accounts that could not be read are not shown as none", async () => {
  const { made } = await view([], { accounts: new Error("no socket") });
  assert.match(made.root.text, /could not be read: no socket/);
  assert.doesNotMatch(made.root.text, /No account is connected/);
  const damaged = await view([], { accounts: { accounts: [], problems: ["x: unreadable"] } });
  assert.match(damaged.made.root.text, /x: unreadable/);
});

test("the page being redrawn keeps what was typed", async () => {
  const { made } = await view([]);
  const name = made.root.all((n) => n.tag === "input")[0];
  name.value = "half typed";
  made.attach(new Node("div"));
  assert.equal(made.root.all((n) => n.tag === "input")[0], name);
  assert.equal(name.value, "half typed");
});

test("an address or a program, never both", () => {
  assert.deepEqual(connectorBody({ name: " N ", url: "https://x.example.com", command: "ignored", needs: "A_KEY\n\n" }), {
    name: "N", summary: "", needs: ["A_KEY"], url: "https://x.example.com",
  });
  assert.deepEqual(connectorBody({ name: "N", command: "prog", args: "-y\n x " }).args, ["-y", "x"]);
});
