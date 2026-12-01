import test from "node:test";
import assert from "node:assert/strict";
import { SetupPanel } from "../views/setup.js";

class Node {
  constructor(tag, doc = null) {
    Object.assign(this, {
      tag,
      doc,
      children: [],
      listeners: {},
      textContent: "",
      value: "",
      attrs: {},
      parentNode: null,
      hidden: false,
      disabled: false,
      open: false,
    });
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node.parentNode) node.parentNode.children = node.parentNode.children.filter((c) => c !== node);
      node.parentNode = this;
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentNode = null;
    this.children = [];
    this.append(...nodes);
  }
  addEventListener(name, run) { (this.listeners[name] ||= []).push(run); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  focus() { if (this.doc) this.doc.activeElement = this; }
  all(check) { return [...(check(this) ? [this] : []), ...this.children.flatMap((c) => c.all(check))]; }
  get tagName() { return this.tag.toUpperCase(); }
  get text() { return [this.textContent, ...this.children.map((c) => c.text)].join(" "); }
}

const settle = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };
const outside = (root) => root.all(() => true).filter((n) => n.tag !== "details" && !inDetails(n)).map((n) => n.textContent).join(" ");
function inDetails(n) { for (let p = n; p; p = p.parentNode) if (p.tag === "details") return true; return false; }

const ITEM = {
  id: "connector:alpha",
  name: "Alpha",
  publisher: "Acme",
  can: ["Read files", "List folders"],
  leaves_computer: ["Folder names"],
  details: { command: "npx -y alpha@1.0.0" },
};

const ALL_STEPS = [
  { kind: "about", env: "", title: "About Alpha", text: "Check what it uses.", link: "", done: false },
  { kind: "key", env: "ALPHA_KEY", title: "API key", text: "Paste your key.", link: "https://example.com/key", done: false },
  { kind: "value", env: "ALPHA_URL", title: "Server address", text: "Enter the address.", link: "", done: false },
  { kind: "folder", env: "ALPHA_DIR", title: "Choose a folder", text: "Pick the workspace.", link: "", done: false },
  { kind: "test", env: "", title: "Test Alpha", text: "Make sure it starts.", link: "", done: false },
];

function createPanel({
  item = ITEM,
  steps = ALL_STEPS,
  get = null,
  post = async () => ({ ok: true, tools: ["one"] }),
  onDone = () => {},
  runsWhere = () => "Its program runs on this computer, outside the sandbox.",
  openLink = null,
} = {}) {
  const doc = { activeElement: null, createElement: (tag) => new Node(tag, doc) };
  const gets = [];
  const posts = [];
  const waits = [];
  const openedLinks = [];
  let doneCount = 0;

  const panel = new SetupPanel({
    document: doc,
    item,
    runsWhere,
    openLink: openLink || ((url) => openedLinks.push(url)),
    onDone: () => { doneCount += 1; return onDone(); },
    api: {
      get: async (path, query) => {
        gets.push([path, query]);
        if (get) return get(path, query);
        if (path === "/addons/setup") return { ok: true, id: item.id, name: item.name, steps };
        if (path === "/addons/folders") {
          return { path: "/place/user", parent: "", folders: [{ name: "docs", path: "/place/user/docs" }], ok_to_choose: true };
        }
        return {};
      },
      post: async (path, body, options) => {
        posts.push([path, body]);
        waits.push(options?.timeoutMs);
        return post(path, body, options);
      },
    },
  });

  const button = (label) => panel.root.all((n) => n.tag === "button" && n.textContent === label)[0];
  const press = async (label) => {
    const b = button(label);
    assert.ok(b, `no button "${label}" in: ${panel.root.text}`);
    assert.equal(b.disabled, false, `button "${label}" is disabled`);
    for (const run of b.listeners.click || []) await run({ target: b, preventDefault() {} });
    await settle();
  };

  return {
    panel,
    doc,
    gets,
    posts,
    waits,
    openedLinks,
    doneCount: () => doneCount,
    button,
    press,
  };
}

test("root is a section with aria-label Set up NAME and status role", () => {
  const { panel } = createPanel();
  assert.equal(panel.root.tag, "section");
  assert.equal(panel.root.getAttribute("aria-label"), "Set up Alpha");
  assert.equal(panel.root.all((n) => n.getAttribute("role") === "status").length, 1);
});

test("opens on about when nothing of key, folder, or value is done yet and shows only about controls", async () => {
  const { panel, gets, button } = createPanel();
  await panel.start();
  await settle();
  assert.deepEqual(gets, [["/addons/setup", { id: "connector:alpha" }]]);
  assert.match(panel.root.text, /Step 1 of 5/);
  const h4 = panel.root.all((n) => n.tag === "h4")[0];
  assert.equal(h4.textContent, "About Alpha");
  assert.equal(h4.tabIndex, -1);
  for (const words of [
    "Check what it uses.",
    "What it can do",
    "Read files",
    "List folders",
    "What leaves this computer",
    "Folder names",
    "outside the sandbox",
    "By Acme",
    "It runs: npx -y alpha@1.0.0",
  ]) {
    assert.ok(panel.root.text.includes(words), words);
  }
  assert.equal(panel.root.all((n) => n.tag === "input").length, 0);
  assert.equal(button("Try it"), undefined);
  assert.equal(button("Back").disabled, true);
  assert.equal(button("Next").disabled, false);
});

test("opens on about even when the server sends about with done: true", async () => {
  const steps = ALL_STEPS.map((s) => (s.kind === "about" ? { ...s, done: true } : s));
  const { panel } = createPanel({ steps });
  await panel.start();
  await settle();
  assert.match(panel.root.text, /Step 1 of 5/);
  assert.equal(panel.root.all((n) => n.tag === "h4")[0].textContent, "About Alpha");
});

test("leaving halfway opens on the first step that is not done and skips about", async () => {
  const steps = ALL_STEPS.map((s) => (s.kind === "key" ? { ...s, done: true } : s));
  const { panel } = createPanel({ steps });
  await panel.start();
  await settle();
  assert.match(panel.root.text, /Step 3 of 5/);
  assert.equal(panel.root.all((n) => n.tag === "h4")[0].textContent, "Server address");
});

test("when only test is left it opens directly on test, and when all are done it opens on the last step", async () => {
  const steps = ALL_STEPS.map((s) => (s.kind === "test" ? s : s.kind === "about" ? s : { ...s, done: true }));
  const { panel, button } = createPanel({ steps });
  await panel.start();
  await settle();
  assert.match(panel.root.text, /Step 5 of 5/);
  assert.ok(button("Try it"));

  const allDone = ALL_STEPS.map((s) => ({ ...s, done: true }));
  const last = createPanel({ steps: allDone });
  await last.panel.start();
  await settle();
  assert.match(last.panel.root.text, /Step 5 of 5/);
  assert.ok(last.button("Try it"));
});

test("key step configures password input, https link, clears before sending, and never leaks the saved value", async () => {
  let release;
  const { panel, posts, openedLinks, press, button } = createPanel({
    steps: [ALL_STEPS[1], ALL_STEPS[4]],
    post: () => new Promise((done) => { release = () => done({ ok: true }); }),
  });
  await panel.start();
  await settle();

  const input = panel.root.all((n) => n.tag === "input")[0];
  assert.equal(input.type, "password");
  assert.equal(input.autocomplete, "off");
  assert.equal(input.spellcheck, false);

  const link = panel.root.all((n) => n.tag === "a")[0];
  assert.equal(link.textContent, "Where to get it");
  assert.equal(link.getAttribute("href"), "https://example.com/key");
  assert.equal(link.getAttribute("target"), "_blank");
  assert.equal(link.getAttribute("rel"), "noopener noreferrer");
  await link.listeners.click[0]({ preventDefault() {} });
  assert.deepEqual(openedLinks, ["https://example.com/key"]);

  input.value = "top-secret-123";
  const saving = press("Save and go on");
  await settle();
  assert.equal(input.value, "", "cleared before the request is sent");
  assert.equal(button("Save and go on").disabled, true);
  release();
  await saving;
  await settle();

  assert.deepEqual(posts, [["/workbench/connectors/secret", { env: "ALPHA_KEY", env_name: "ALPHA_KEY", value: "top-secret-123" }]]);
  assert.match(panel.root.text, /Step 2 of 2/);
  assert.doesNotMatch(panel.root.text, /top-secret-123/);
  assert.equal(panel.root.all((n) => n.value === "top-secret-123").length, 0);
});

test("Where to get it link is shown only when link starts with https://", async () => {
  for (const badLink of ["", "http://example.com", "javascript:alert(1)", "ftp://example.com"]) {
    const { panel } = createPanel({ steps: [{ ...ALL_STEPS[1], link: badLink }] });
    await panel.start();
    await settle();
    assert.equal(panel.root.all((n) => n.tag === "a").length, 0, badLink);
  }
});

test("puts the typed text back only if saving failed and hides the secret from errors", async () => {
  const { panel, press } = createPanel({
    steps: [ALL_STEPS[1], ALL_STEPS[4]],
    post: async () => { throw new Error("rejected top-secret-123"); },
  });
  await panel.start();
  await settle();
  const input = panel.root.all((n) => n.tag === "input")[0];
  input.value = "top-secret-123";
  await press("Save and go on");
  assert.equal(input.value, "top-secret-123");
  assert.match(panel.root.text, /Step 1 of 2/);
  assert.doesNotMatch(panel.root.text, /top-secret-123/);
});

test("done key step says Saved. Leave it empty to keep it. and empty press advances without a request", async () => {
  const { panel, posts, press } = createPanel({
    steps: [{ ...ALL_STEPS[1], done: true }, ALL_STEPS[4]],
  });
  await panel.start();
  await settle();
  await press("Back");
  assert.match(panel.root.text, /Saved\. Leave it empty to keep it\./);
  await press("Save and go on");
  assert.deepEqual(posts, []);
  assert.match(panel.root.text, /Step 2 of 2/);
});

test("undone key step with empty input does not post and stays on step", async () => {
  const { panel, posts, press } = createPanel({ steps: [ALL_STEPS[1], ALL_STEPS[4]] });
  await panel.start();
  await settle();
  await press("Save and go on");
  assert.deepEqual(posts, []);
  assert.match(panel.root.text, /Step 1 of 2/);
});

test("value step uses a text input and clears on save", async () => {
  const { panel, posts, press } = createPanel({ steps: [ALL_STEPS[2], ALL_STEPS[4]] });
  await panel.start();
  await settle();
  const input = panel.root.all((n) => n.tag === "input")[0];
  assert.equal(input.type, "text");
  assert.equal(input.autocomplete, "off");
  assert.equal(input.spellcheck, false);
  input.value = "https://mcp.example";
  await press("Save and go on");
  assert.deepEqual(posts, [["/workbench/connectors/secret", { env: "ALPHA_URL", env_name: "ALPHA_URL", value: "https://mcp.example" }]]);
  assert.match(panel.root.text, /Step 2 of 2/);
  assert.doesNotMatch(panel.root.text, /https:\/\/mcp\.example/);
});

test("saving a key or choosing a folder counts as done locally so Next works after Back", async () => {
  const { panel, button, press } = createPanel({
    steps: [ALL_STEPS[1], ALL_STEPS[3], ALL_STEPS[4]],
  });
  await panel.start();
  await settle();
  panel.root.all((n) => n.tag === "input")[0].value = "secret-123";
  await press("Save and go on");
  assert.match(panel.root.text, /Step 2 of 3/);

  await press("Back");
  assert.match(panel.root.text, /Step 1 of 3/);
  assert.match(panel.root.text, /Saved\. Leave it empty to keep it\./);
  assert.equal(button("Next").disabled, false);
  await press("Next");
  assert.match(panel.root.text, /Step 2 of 3/);

  await press("Use this folder");
  assert.match(panel.root.text, /Step 3 of 3/);
  await press("Back");
  assert.match(panel.root.text, /Step 2 of 3/);
  assert.equal(button("Next").disabled, false);
  await press("Next");
  assert.match(panel.root.text, /Step 3 of 3/);
});

test("folder step navigates without a typed path and posts chosen folder", async () => {
  const tree = {
    "": { path: "/place", parent: "", folders: [{ name: "projects", path: "/place/projects" }], ok_to_choose: false },
    "/place/projects": { path: "/place/projects", parent: "/place", folders: [{ name: "app", path: "/place/projects/app" }], ok_to_choose: true },
    "/place": { path: "/place", parent: "", folders: [{ name: "projects", path: "/place/projects" }], ok_to_choose: false },
  };
  const { panel, gets, posts, button, press } = createPanel({
    steps: [ALL_STEPS[3], ALL_STEPS[4]],
    get: async (path, query) => {
      if (path === "/addons/setup") return { ok: true, id: ITEM.id, name: ITEM.name, steps: [ALL_STEPS[3], ALL_STEPS[4]] };
      if (path === "/addons/folders") return tree[query.path || ""];
      return {};
    },
  });
  await panel.start();
  await settle();
  assert.equal(panel.root.all((n) => n.tag === "input").length, 0);
  assert.deepEqual(gets[1], ["/addons/folders", { path: "" }]);
  assert.match(panel.root.text, /\/place/);
  assert.equal(button("Up").disabled, true);
  assert.equal(button("Use this folder").disabled, true);
  assert.equal(button("Next").disabled, true);

  await press("projects");
  assert.match(panel.root.text, /\/place\/projects/);
  assert.equal(button("Up").disabled, false);
  assert.equal(button("Use this folder").disabled, false);

  await press("Up");
  assert.equal(button("Up").disabled, true);
  assert.equal(button("Use this folder").disabled, true);

  await press("projects");
  await press("Use this folder");
  assert.deepEqual(posts, [["/addons/setup/folder", { id: "connector:alpha", env: "ALPHA_DIR", path: "/place/projects" }]]);
  assert.match(panel.root.text, /Step 2 of 2/);
});

test("a slower answer for a folder listing never replaces a later one", async () => {
  const waiting = [];
  const { panel, button } = createPanel({
    steps: [ALL_STEPS[3], ALL_STEPS[4]],
    get: async (path, query) => {
      if (path === "/addons/setup") return { ok: true, id: ITEM.id, name: ITEM.name, steps: [ALL_STEPS[3], ALL_STEPS[4]] };
      if (query.path === "") {
        return {
          path: "/place",
          parent: "",
          folders: [{ name: "Slow", path: "/place/slow" }, { name: "Fast", path: "/place/fast" }],
          ok_to_choose: false,
        };
      }
      return new Promise((done) => waiting.push(done));
    },
  });
  await panel.start();
  await settle();
  await button("Slow").listeners.click[0]();
  await settle();
  await button("Fast").listeners.click[0]();
  await settle();
  waiting[1]({ path: "/place/fast", parent: "/place", folders: [], ok_to_choose: true });
  await settle();
  waiting[0]({ path: "/place/slow", parent: "/place", folders: [], ok_to_choose: false });
  await settle();
  assert.match(panel.root.text, /\/place\/fast/);
  assert.doesNotMatch(panel.root.text, /\/place\/slow/);
});

test("test step waits with 290s timeout, shows tool count, and calls onDone", async () => {
  let release;
  const { panel, posts, waits, doneCount, press } = createPanel({
    steps: [ALL_STEPS[4]],
    post: () => new Promise((done) => { release = () => done({ ok: true, tools: ["only"] }); }),
  });
  await panel.start();
  await settle();
  const running = press("Try it");
  await settle();
  assert.match(panel.root.text, /Starting Alpha\. This can take a few minutes the first time\./);
  release();
  await running;
  await settle();
  assert.deepEqual(posts, [["/addons/setup/test", { id: "connector:alpha" }]]);
  assert.equal(waits[0], 290_000);
  assert.match(panel.root.text, /Alpha is on\. It offers 1 tool\./);
  assert.equal(doneCount(), 1);
});

test("test step pluralizes tools when zero or many", async () => {
  const { panel, press } = createPanel({
    steps: [ALL_STEPS[4]],
    post: async () => ({ ok: true, tools: ["a", "b", "c"] }),
  });
  await panel.start();
  await settle();
  await press("Try it");
  assert.match(panel.root.text, /Alpha is on\. It offers 3 tools\./);
});

test("test failure shows words, closed Details with detail, says It is still off., becomes Try again, and Back works", async () => {
  const { panel, button, press } = createPanel({
    steps: [ALL_STEPS[0], ALL_STEPS[4]],
    post: async () => ({ ok: false, words: "The key was refused.", detail: "HTTP 401 unauthorized" }),
  });
  await panel.start();
  await settle();
  await press("Next");
  await press("Try it");
  assert.match(outside(panel.root), /The key was refused\./);
  assert.match(outside(panel.root), /It is still off\./);
  assert.doesNotMatch(outside(panel.root), /HTTP 401/);
  const details = panel.root.all((n) => n.tag === "details")[0];
  assert.ok(details);
  assert.equal(details.open, false);
  assert.equal(details.all((n) => n.tag === "summary")[0].textContent, "Details");
  assert.match(details.text, /HTTP 401 unauthorized/);
  assert.ok(button("Try again"));
  await press("Back");
  assert.match(panel.root.text, /Step 1 of 2/);
});

test("Next is disabled on undone key, value, or folder steps and focus moves to h4 on step change", async () => {
  const { panel, doc, button, press } = createPanel({
    steps: [ALL_STEPS[0], ALL_STEPS[1], ALL_STEPS[4]],
  });
  await panel.start();
  await settle();
  assert.equal(button("Next").disabled, false);
  await press("Next");
  const keyTitle = panel.root.all((n) => n.tag === "h4")[0];
  assert.equal(doc.activeElement, keyTitle);
  assert.equal(keyTitle.tabIndex, -1);
  assert.equal(button("Next").disabled, true);

  await press("Back");
  const aboutTitle = panel.root.all((n) => n.tag === "h4")[0];
  assert.equal(doc.activeElement, aboutTitle);
  assert.equal(aboutTitle.tabIndex, -1);
});

test("one request at a time: a second press while busy does nothing", async () => {
  let release;
  const { panel, posts, button } = createPanel({
    steps: [ALL_STEPS[4]],
    post: () => new Promise((done) => { release = () => done({ ok: true, tools: [] }); }),
  });
  await panel.start();
  await settle();
  const btn = button("Try it");
  btn.listeners.click[0]();
  btn.listeners.click[0]();
  await settle();
  assert.equal(posts.length, 1);
  assert.equal(btn.disabled, true);
  release();
  await settle();
  assert.equal(btn.disabled, false);
});

test("everything from the server is drawn as text", async () => {
  const xss = "<img onerror=1>";
  const bold = "<b>bad</b>";
  const { panel, press } = createPanel({
    item: { ...ITEM, name: xss, publisher: bold },
    steps: [
      { kind: "folder", env: "D", title: bold, text: xss, link: "", done: false },
      { kind: "test", env: "", title: "Test", text: "", link: "", done: false },
    ],
    get: async (path) => {
      if (path === "/addons/setup") {
        return {
          ok: true,
          id: ITEM.id,
          name: xss,
          steps: [
            { kind: "folder", env: "D", title: bold, text: xss, link: "", done: false },
            { kind: "test", env: "", title: "Test", text: "", link: "", done: false },
          ],
        };
      }
      return { path: `/tmp/${xss}`, parent: "", folders: [{ name: bold, path: `/tmp/${bold}` }], ok_to_choose: true };
    },
    post: async (path) => (path.endsWith("/folder") ? { ok: true } : { ok: false, words: xss, detail: bold }),
  });
  await panel.start();
  await settle();
  assert.ok(panel.root.text.includes(xss));
  assert.ok(panel.root.text.includes(bold));
  await press("Use this folder");
  await press("Try it");
  assert.ok(panel.root.text.includes(xss));
  assert.ok(panel.root.text.includes(bold));
  assert.equal(panel.root.all((n) => n.tag === "img" || n.tag === "b").length, 0);
  assert.equal(panel.root.all((n) => "innerHTML" in n).length, 0);
});

test("damaged answers show The steps could not be read. and never throw", async () => {
  for (const damaged of [
    null,
    {},
    { ok: true },
    { ok: true, steps: "bad" },
    { ok: true, steps: [] },
    { ok: true, steps: [{ title: "Missing kind" }] },
  ]) {
    const { panel } = createPanel({ get: async () => damaged });
    await panel.start();
    await settle();
    assert.match(panel.root.text, /The steps could not be read\./);
  }
});

test("an error from the api shows its message and leaves the panel usable", async () => {
  let fail = true;
  const { panel, press } = createPanel({
    get: async (path) => {
      if (fail) throw new Error("service unavailable");
      if (path === "/addons/setup") return { ok: true, id: ITEM.id, name: ITEM.name, steps: [ALL_STEPS[0]] };
      return {};
    },
  });
  await panel.start();
  await settle();
  assert.match(panel.root.text, /service unavailable/);
  fail = false;
  await press("Try again");
  assert.match(panel.root.text, /Step 1 of 1/);
});

test("a key typed with spaces round it is never put in an error", async () => {
  const p = createPanel({ steps: [ALL_STEPS[1]], post: async () => { throw new Error("rejected sk-12345"); } });
  await p.panel.start();
  await settle();
  p.panel.currentInput.value = "  sk-12345  ";
  await p.press("Save and go on");
  assert.doesNotMatch(p.panel.statusEl.textContent, /sk-12345/);
});

test("a key that failed to save does not come back into a closed panel", async () => {
  let fail;
  const p = createPanel({ steps: [ALL_STEPS[1]], post: () => new Promise((_ok, no) => { fail = no; }) });
  await p.panel.start();
  await settle();
  const input = p.panel.currentInput;
  input.value = "sk-12345";
  const pressed = p.press("Save and go on");
  await settle();
  p.panel.clearInput();
  fail(new Error("no"));
  await pressed;
  await settle();
  assert.equal(input.value, "");
  assert.equal(p.panel.hasTypedValue(), false);
});

test("a folder answer never speaks for another step", async () => {
  let answer;
  const steps = [ALL_STEPS[1], { ...ALL_STEPS[3] }].map((s, n) => (n === 0 ? { ...s, done: true } : s));
  const p = createPanel({ steps, get: (path) => (path === "/addons/setup" ? { ok: true, id: "x", name: "Alpha", steps } : new Promise((_ok, no) => { answer = no; })) });
  await p.panel.start();
  await settle();
  await p.press("Back");
  p.panel.setStatus("Paste the key first.");
  answer(new Error("folders failed"));
  await settle();
  assert.equal(p.panel.statusEl.textContent, "Paste the key first.");
});

test("trying it keeps the keyboard on the button, and another card's work locks this panel", async () => {
  const p = createPanel({ steps: [ALL_STEPS[4]], post: async () => { throw new Error("no"); } });
  await p.panel.start();
  await settle();
  const first = p.panel.testBtn;
  first.focus();
  await p.press(first.textContent);
  assert.notEqual(p.panel.testBtn, first);
  assert.equal(p.doc.activeElement, p.panel.testBtn);
  let locked = true;
  p.panel.isBusy = () => locked;
  const before = p.posts.length;
  p.panel.syncControls();
  assert.equal(p.panel.testBtn.disabled, true);
  await p.panel.handleTest(ALL_STEPS[4]);
  assert.equal(p.posts.length, before);
  locked = false;
  p.panel.syncControls();
  assert.equal(p.panel.testBtn.disabled, false);
});

test("going up a folder keeps the keyboard on a folder button", async () => {
  const p = createPanel({
    steps: [ALL_STEPS[3]],
    get: (path, query) => (path === "/addons/setup" ? { ok: true, id: "x", name: "Alpha", steps: [ALL_STEPS[3]] }
      : { path: query?.path || "/place/a/b", parent: query?.path ? "/place" : "/place/a", folders: [{ name: "docs", path: "/place/user/docs" }], ok_to_choose: true }),
  });
  await p.panel.start();
  await settle();
  p.panel.upBtn.focus();
  await p.press("Up");
  assert.equal(p.doc.activeElement, p.panel.upBtn);
  assert.equal(p.panel.upBtn.disabled, false);
});
