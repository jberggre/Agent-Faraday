import test from "node:test";
import assert from "node:assert/strict";
import { LessonsView } from "../views/lessons.js";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], listeners: {}, textContent: "", parentNode: null }); }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  addEventListener(name, run) { this.listeners[name] = run; }
  all(test) { return [...(test(this) ? [this] : []), ...this.children.flatMap((c) => c.all(test))]; }
  get text() { return [this.textContent, ...this.children.map((c) => c.text)].join(" "); }
}
const lesson = {
  id: "a1", project: "/home/o/shop", tried: "<img onerror=x>", verdict: "hurt", reason: "a check regressed",
  before: null, after: null, outcome: "", times: 2, last_at: "2026-11-30T10:00:00+00:00", files: ["notes.txt"],
};
async function view(answer, post = async () => ({ ok: true })) {
  const gets = [], posts = [];
  let now = 1000;
  const mount = new Node("div");
  const made = new LessonsView({
    document: { createElement: (tag) => new Node(tag) },
    clock: () => now,
    api: {
      get: async (path) => { gets.push(path); if (answer instanceof Error) throw answer; return { lessons: answer }; },
      post: async (path, body) => { posts.push([path, body]); return post(); },
    },
  });
  made.attach(mount);
  await new Promise(setImmediate);
  const press = async (label) => {
    const button = made.root.all((n) => n.tag === "button" && n.textContent === label)[0];
    assert.ok(button, `no button ${label}`);
    await button.listeners.click();
    await new Promise(setImmediate);
  };
  return { made, mount, gets, posts, press, tick: (ms) => { now += ms; } };
}

test("each lesson shows what was tried, the result, the project and the date, as text", async () => {
  const { made, gets } = await view([lesson]);
  assert.deepEqual(gets, ["/improve/lessons"]);
  for (const words of ["What Faraday learned", "<img onerror=x>", "a check regressed", "2026-11-30", "shop", "2 times"]) {
    assert.ok(made.root.text.includes(words), words);
  }
  assert.equal(made.root.all((n) => n.tag === "img").length, 0);
});

test("what the owner did is said", async () => {
  const { made } = await view([{ ...lesson, verdict: "helped", before: 4, after: 2, outcome: "undone" }]);
  assert.match(made.root.text, /Helped/);
  assert.match(made.root.text, /4 to 2/);
  assert.match(made.root.text, /You undid it/);
});

test("forget needs two presses", async () => {
  const { made, posts, press } = await view([lesson]);
  await press("Forget");
  assert.deepEqual(posts, []);
  await press("Press again to forget");
  assert.deepEqual(posts, [["/improve/lessons/forget", { id: "a1" }]]);
  assert.equal(made.root.children.length, 0);
});

test("forgetting one leaves the others", async () => {
  const { made, press } = await view([lesson, { ...lesson, id: "a2", tried: "second way" }]);
  await press("Forget");
  await press("Press again to forget");
  assert.ok(made.root.text.includes("second way"));
  assert.ok(!made.root.text.includes("<img"));
});

test("nothing is drawn when there are no lessons or they cannot be read", async () => {
  for (const answer of [[], new Error("no"), null, "odd"]) {
    assert.equal((await view(answer)).made.root.children.length, 0);
  }
});

test("the App redrawing does not load again or undo a first press, until the list is old", async () => {
  const { made, gets, posts, press, tick } = await view([lesson]);
  await press("Forget");
  made.attach(new Node("div"));
  await new Promise(setImmediate);
  assert.equal(gets.length, 1);
  await press("Press again to forget");
  assert.equal(posts.length, 1);
  tick(31_000);
  made.attach(new Node("div"));
  await new Promise(setImmediate);
  assert.equal(gets.length, 2);
  made.attach(null);
  assert.equal(gets.length, 2);
});

test("a first press is forgotten after a while, so the list can be read again", async () => {
  const { made, gets, posts, press, tick } = await view([lesson]);
  await press("Forget");
  tick(31_000);
  made.attach(new Node("div"));
  await new Promise(setImmediate);
  assert.equal(gets.length, 2);
  await press("Forget");
  assert.deepEqual(posts, []);
});

test("a failed forget keeps the lesson and says so", async () => {
  const { made, press } = await view([lesson], async () => { throw new Error("the service is away"); });
  await press("Forget");
  await press("Press again to forget");
  assert.match(made.root.text, /the service is away/);
  assert.ok(made.root.text.includes("<img onerror=x>"));
});
