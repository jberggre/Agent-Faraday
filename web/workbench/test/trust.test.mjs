import test from "node:test";
import assert from "node:assert/strict";
import { TrustCard } from "../views/trust.js";

class Node {
  constructor(tag) { Object.assign(this, { tag, children: [], listeners: {}, textContent: "", parentNode: null }); }
  append(...nodes) { for (const node of nodes) { node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  addEventListener(name, run) { this.listeners[name] = run; }
  all(test) { return [...(test(this) ? [this] : []), ...this.children.flatMap((c) => c.all(test))]; }
  get text() { return [this.textContent, ...this.children.map((c) => c.text)].join(" "); }
}
const about = { trusted: false, digest: "d", files: [{ name: "AGENTS.md", text: "<img onerror=x>" }] };
async function card(answer, post = async () => ({ ...about, trusted: true })) {
  const posts = [];
  const made = new TrustCard({
    document: { createElement: (tag) => new Node(tag) },
    api: { get: async () => { if (answer instanceof Error) throw answer; return answer; }, post: async (path, body) => { posts.push(body); return post(); } },
  });
  made.attach(new Node("div"), "/p");
  await new Promise(setImmediate);
  return { made, posts, press: (label) => made.root.all((n) => n.textContent === label)[0].listeners.click() };
}

test("it asks, shows the words as text, and sends what was shown", async () => {
  const { made, posts, press } = await card(about);
  assert.match(made.root.text, /<img onerror=x>/);
  await press("Yes, follow them");
  assert.deepEqual(posts, [{ project: "/p", digest: "d" }]);
  assert.equal(made.root.children.length, 0);
});

test("not now is not yes, and is not asked again this time", async () => {
  const { made, posts, press } = await card(about);
  press("Not now");
  made.attach(new Node("div"), "/p");
  assert.equal(made.root.children.length, 0);
  assert.deepEqual(posts, []);
});

test("nothing is asked for a trusted folder, one without files, or one that cannot be read", async () => {
  for (const answer of [{ ...about, trusted: true }, { ...about, files: [] }, new Error("no")]) {
    assert.equal((await card(answer)).made.root.children.length, 0);
  }
});

test("a slow load for an earlier project never draws onto the current project", async () => {
  let resolveA;
  const made = new TrustCard({
    document: { createElement: (tag) => new Node(tag) },
    api: {
      get: (_path, { project }) => {
        if (project === "/a") return new Promise((resolve) => { resolveA = resolve; });
        return Promise.resolve({ ...about, trusted: true });
      },
      post: async () => ({ ...about, trusted: true }),
    },
  });
  const mount = new Node("div");
  made.attach(mount, "/a");
  made.attach(mount, "/b");
  await new Promise(setImmediate);
  resolveA(about);
  await new Promise(setImmediate);
  assert.equal(made.root.children.length, 0);
});
