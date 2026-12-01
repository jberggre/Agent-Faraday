import test from "node:test";
import assert from "node:assert/strict";
import { ImproveView, trustedImproveGesture } from "../views/improve.js";

class Node {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.listeners = {};
    this.textContent = "";
    this.hidden = false;
    this.disabled = false;
  }

  append(...nodes) {
    for (const node of nodes) {
      node.parentNode = this;
      this.children.push(node);
    }
  }

  replaceChildren(...nodes) {
    this.children = [];
    this.append(...nodes);
  }

  addEventListener(type, listener) {
    this.listeners[type] = listener;
  }

  setAttribute() {}
}

function find(node, predicate) {
  if (predicate(node)) return node;
  for (const child of node.children) {
    const found = find(child, predicate);
    if (found) return found;
  }
  return null;
}

function card(state = "ready") {
  return {
    id: "card-1",
    state,
    digest: "shown-digest",
    what: "Make the result clearer",
    why: "The measured path is slow.",
    before: 10,
    after: 5,
    files: ["src/result.py"],
    diff: "complete diff body",
    risk: "One measured module changes.",
    checks: [["pytest", "-q"]],
    measure: ["python", "-m", "measure"],
  };
}

test("buttons require a trusted primary gesture on the displayed control", () => {
  const button = {};
  const pressed = { button, pointerId: 3 };
  assert.equal(
    trustedImproveGesture(
      { isTrusted: true, type: "pointerup", button: 0, pointerId: 3, target: button },
      button,
      pressed,
    ),
    true,
  );
  assert.equal(
    trustedImproveGesture(
      { isTrusted: true, type: "pointerup", button: 0, pointerId: 4, target: button },
      button,
      pressed,
    ),
    false,
  );
  assert.equal(
    trustedImproveGesture(
      { isTrusted: false, type: "keydown", key: "Enter", target: button },
      button,
    ),
    false,
  );
});

test("shown card includes the whole diff and a settled Apply press carries its digest", async () => {
  const root = new Node("section");
  const document = { createElement: (tag) => new Node(tag) };
  const calls = [];
  let visible = card();
  const api = {
    async get(path) {
      assert.equal(path, "/improve/cards");
      return { cards: visible ? [visible] : [] };
    },
    async post(path, body) {
      calls.push({ path, body });
      visible = { ...visible, state: "applied" };
      return { ok: true };
    },
  };
  let at = 0;
  const view = new ImproveView({
    document,
    root,
    api,
    clock: () => at,
  });
  await view.load();
  assert.ok(find(root, (node) => node.textContent === "complete diff body"));
  const apply = find(root, (node) => node.dataset.improveAction === "apply");
  assert.ok(apply);

  root.listeners.pointerdown({
    isTrusted: true,
    button: 0,
    pointerId: 3,
    target: apply,
  });
  root.listeners.pointerup({
    isTrusted: true,
    type: "pointerup",
    button: 0,
    pointerId: 3,
    target: apply,
    preventDefault() {},
  });
  await new Promise(setImmediate);
  assert.equal(calls.length, 0);

  at = 801;
  root.listeners.pointerdown({
    isTrusted: true,
    button: 0,
    pointerId: 4,
    target: apply,
  });
  root.listeners.pointerup({
    isTrusted: true,
    type: "pointerup",
    button: 0,
    pointerId: 4,
    target: apply,
    preventDefault() {},
  });
  await new Promise(setImmediate);
  assert.deepEqual(calls, [
    { path: "/improve/apply", body: { id: "card-1", digest: "shown-digest" } },
  ]);
  assert.ok(find(root, (node) => node.dataset.improveAction === "undo"));
});
