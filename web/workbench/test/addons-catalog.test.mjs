import test from "node:test";
import assert from "node:assert/strict";
import { AddonsView } from "../views/addons.js";
import { renderConnectionsHub } from "../views/connections-hub.js";
import { readFileSync } from "node:fs";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], listeners: {}, textContent: "", value: "", attrs: {}, parentNode: null, hidden: false, disabled: false, open: false }); }
  append(...nodes) { for (const node of nodes) { if (node.parentNode) node.parentNode.children = node.parentNode.children.filter((c) => c !== node); node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { for (const c of this.children) c.parentNode = null; this.children = []; this.append(...nodes); }
  addEventListener(name, run) { (this.listeners[name] ||= []).push(run); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  focus() {}
  all(test) { return [...(test(this) ? [this] : []), ...this.children.flatMap((c) => c.all(test))]; }
  get tagName() { return this.tag.toUpperCase(); }
  get text() { return [this.textContent, ...this.children.map((c) => c.text)].join(" "); }
}
const item = (id, more = {}) => ({
  id: `connector:${id}`, kind: "connector", name: id, summary: `${id} summary`, publisher: "Someone", group: "code",
  label: "not_started", checked_at: "", state: "off", needs: [], can: ["Look at pages"], leaves_computer: ["Page addresses"],
  source: "https://github.com/a/b", details: { command: `npx -y ${id}@1.0.0`, license: "MIT", version: "1.0.0" }, ...more,
});
function defaultSteps(target) {
  const needs = Array.isArray(target?.needs) ? target.needs : [];
  const steps = needs.map((env) => ({
    kind: /_(ROOT|DIR|FOLDER|PATH)$/.test(env) ? "folder" : "key",
    env,
    title: /_(ROOT|DIR|FOLDER|PATH)$/.test(env) ? "Folder on this computer" : "Key",
    text: "",
    link: "",
    done: false,
  }));
  steps.push({ kind: "test", env: "", title: "Test", text: "", link: "", done: false });
  return steps;
}
async function view(items, { more = {}, post = async () => ({ ok: true, tools: ["a"] }), confirm = () => true, setup = null, folders = null } = {}) {
  const gets = [], posts = [], asked = [], waits = [];
  let now = 1000;
  const mount = new Node("div");
  const made = new AddonsView({
    document: { createElement: (tag) => new Node(tag) },
    confirm: (text) => { asked.push(text); return confirm(text); },
    clock: () => now,
    api: {
      get: async (path, query) => {
        gets.push(path);
        if (path === "/addons/setup") {
          const found = (Array.isArray(items) ? items : []).find((entry) => entry.id === query?.id);
          const steps = setup ? (typeof setup === "function" ? setup(query?.id, found) : setup) : defaultSteps(found);
          return { ok: true, id: query?.id, name: found?.name || "", steps };
        }
        if (path === "/addons/folders") {
          return folders || { path: "/home/user", parent: "", folders: [{ name: "docs", path: "/home/user/docs" }], ok_to_choose: true };
        }
        if (items instanceof Error) throw items;
        return { ok: true, items, found_skills: 0, gone: [], problems: [], ...more };
      },
      post: async (path, body, options) => { posts.push([path, body]); waits.push(options?.timeoutMs); return post(path, body); },
    },
  });
  made.attach(mount);
  const settle = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };
  await settle();
  const fire = async (node, name, event = {}) => { for (const run of node.listeners[name] || []) await run({ target: node, preventDefault() {}, ...event }); await settle(); };
  const button = (label) => made.root.all((n) => n.tag === "button" && n.textContent === label)[0];
  const press = async (label) => { const b = button(label); assert.ok(b, `no button "${label}" in: ${made.root.text}`); await fire(b, "click"); };
  const search = async (words) => { const box = made.root.all((n) => n.tag === "input" && n.type === "search")[0]; box.value = words; await fire(box, "input"); };
  return { made, mount, gets, posts, asked, waits, press, button, search, fire, settle, tick: (ms) => { now += ms; } };
}
const outside = (root) => root.all(() => true).filter((n) => n.tag !== "details" && !inDetails(n)).map((n) => n.textContent).join(" ");
function inDetails(n) { for (let p = n; p; p = p.parentNode) if (p.tag === "details") return true; return false; }

const cards = (made) => made.root.all((n) => n.tag === "article").map((n) => n.all((c) => c.tag === "h4")[0]?.textContent);
const mixed = () => [
  item("on-one", { state: "on" }),
  item("off-one"),
  item("needs-one", { state: "needs_you", needs: ["N_KEY"] }),
  item("built", { state: "built_in", label: "faraday", details: { command: "", license: "", version: "" } }),
];

test("Catalog shows everything you can add", async () => {
  const { made } = await view(mixed());
  made.setViewFilter("catalog");
  assert.deepEqual(cards(made).sort(), ["built", "needs-one", "off-one", "on-one"]);
});

test("Installed shows only what is on or built in", async () => {
  const { made } = await view(mixed());
  made.setViewFilter("installed");
  assert.deepEqual(cards(made).sort(), ["built", "on-one"]);
  made.setViewFilter("catalog");
  assert.equal(cards(made).length, 4);
});

test("Installed with nothing on says so and offers the catalog", async () => {
  const { made, fire } = await view([item("a"), item("b")]);
  made.setViewFilter("installed");
  assert.deepEqual(cards(made), []);
  assert.match(made.root.text, /Nothing is installed yet/);
  const back = made.root.all((n) => n.tag === "button" && n.textContent === "Show the catalog")[0];
  assert.ok(back, "no way back to the catalog");
  let chosen = "";
  made.onShowCatalog = (v) => { chosen = v || "catalog"; };
  await fire(back, "click");
  assert.equal(chosen, "catalog");
  assert.equal(cards(made).length, 2);
});

test("the Installed view still honours the search", async () => {
  const { made, search } = await view(mixed());
  made.setViewFilter("installed");
  await search("built");
  assert.deepEqual(cards(made), ["built"]);
});

test("the chosen view survives the page being drawn again", async () => {
  const { made, tick } = await view(mixed());
  made.setViewFilter("installed");
  made.render();
  assert.deepEqual(cards(made).sort(), ["built", "on-one"]);
});

test("focusItem opens that item's card; advanced also opens its Details", async () => {
  const { made } = await view(mixed());
  assert.equal(made.focusItem("connector:on-one", "manage"), true);
  const open = made.root.all((n) => n.tag === "button" && n.getAttribute("aria-expanded") === "true");
  assert.equal(open.length, 1);
  assert.match(open[0].getAttribute("aria-label"), /on-one/);
  assert.equal(made.focusItem("connector:off-one", "advanced"), true);
  const details = made.root.all((n) => n.tag === "details" && n.open === true);
  assert.ok(details.length >= 1, "Details not opened");
  assert.equal(made.focusItem("connector:nope", "manage"), false);
});

test("focusItem turn-on starts the same confirmed turn-on as the card button", async () => {
  const { made, asked, posts, settle } = await view(mixed());
  assert.equal(made.focusItem("connector:off-one", "turn-on"), true);
  await settle();
  assert.equal(asked.length, 1);
  assert.deepEqual(posts, [["/addons/setup/test", { id: "connector:off-one" }]]);
});

test("the featured card's buttons name the item and do their own job, not the developer-tools toggle", () => {
  const off = renderConnectionsHub({ activeTab: "tools", addonsItems: [{ id: "connector:playwright", name: "Browser (Playwright)", summary: "s", state: "off" }] });
  assert.match(off, /data-action="addon-feature" data-addon-id="connector:playwright" data-mode="turn-on"[^>]*>Turn on</);
  assert.match(off, /data-action="addon-feature" data-addon-id="connector:playwright" data-mode="advanced"[^>]*>Advanced</);
  const featured = off.slice(off.indexOf("fa-market-featured"), off.indexOf('id="fa-app-addons"'));
  assert.doesNotMatch(featured, /toggle-dev-tools/);
  const on = renderConnectionsHub({ activeTab: "tools", addonsItems: [{ id: "connector:playwright", name: "Browser (Playwright)", summary: "s", state: "on" }] });
  assert.match(on, /data-mode="manage"[^>]*>Manage</);
});

test("the Catalog and Installed buttons show which is chosen", () => {
  const html = renderConnectionsHub({ activeTab: "tools", marketViewFilter: "installed", addonsItems: [] });
  assert.match(html, /data-filter="installed" aria-selected="true"/);
  assert.match(html, /data-filter="catalog" aria-selected="false"/);
});

test("app-main sends the featured buttons and the view toggle to the add-ons list", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /dataset\.action === "addon-feature"[\s\S]{0,500}addons\.focusItem\(/);
  assert.match(main, /dataset\.action === "market-view-filter"[\s\S]{0,600}addons\.setViewFilter\(/);
  assert.match(main, /\[data-action="addon-feature"\]/);
});

test("focusItem twice leaves the card open instead of toggling it shut", async () => {
  const { made } = await view(mixed());
  made.focusItem("connector:on-one", "manage");
  made.focusItem("connector:on-one", "manage");
  const open = made.root.all((n) => n.tag === "button" && n.getAttribute("aria-expanded") === "true");
  assert.equal(open.length, 1);
});

test("focusItem on an item the Installed view hides switches back to the catalog so the card can be seen", async () => {
  const { made } = await view(mixed());
  let told = "";
  made.onShowCatalog = (v) => { told = v; };
  made.setViewFilter("installed");
  assert.equal(made.focusItem("connector:off-one", "manage"), true);
  assert.equal(told, "catalog");
  assert.ok(cards(made).includes("off-one"));
});

test("the shell hands the chosen Catalog or Installed view to the Connections page", async () => {
  const { renderShell, shellProps } = await import("../app-shell.js");
  assert.equal(shellProps({ marketViewFilter: "installed" }).marketViewFilter, "installed");
  const html = renderShell({ route: { tab: "connections", project: "" }, projects: [], connectionsTab: "tools", marketViewFilter: "installed", addonsItems: [] });
  assert.match(html, /data-filter="installed" aria-selected="true"/);
});

test("app-main starts on the catalog and links the list's Show the catalog button to the page", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /marketViewFilter: "catalog"/);
  assert.match(main, /addons\.onShowCatalog = /);
  assert.match(main, /addons\.attach\(.*\);\s*addons\.setViewFilter\(state\.marketViewFilter/);
});

test("the Installed view hides the featured card when its add-on is not installed", () => {
  const off = [{ id: "connector:playwright", name: "Browser (Playwright)", summary: "s", state: "off" }];
  const installed = renderConnectionsHub({ activeTab: "tools", marketViewFilter: "installed", addonsItems: off });
  assert.doesNotMatch(installed, /fa-market-featured"/);
  const catalog = renderConnectionsHub({ activeTab: "tools", marketViewFilter: "catalog", addonsItems: off });
  assert.match(catalog, /fa-market-featured"/);
  const on = [{ ...off[0], state: "on" }];
  assert.match(renderConnectionsHub({ activeTab: "tools", marketViewFilter: "installed", addonsItems: on }), /fa-market-featured"/);
});
