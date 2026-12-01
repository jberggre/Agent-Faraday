import test from "node:test";
import assert from "node:assert/strict";
import { OutboxView, trustedSendGesture } from "../views/outbox.js";

class Node {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.listeners = {};
    this.textContent = "";
    this.value = "";
    this.disabled = false;
    this.hidden = false;
    Object.defineProperty(this, "innerHTML", {
      set() {
        throw new Error("unsafe HTML rendering");
      },
    });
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
}

function find(node, predicate) {
  if (predicate(node)) return node;
  for (const child of node.children) {
    const found = find(child, predicate);
    if (found) return found;
  }
  return null;
}

function sampleDraft() {
  return {
    id: "draft-1",
    account: "acct",
    from_address: "owner@example.com",
    to: ["person@example.com"],
    cc: [],
    bcc: [],
    subject: "<unsafe subject>",
    body: "Whole body",
    state: "draft",
    digest: "digest-one",
    new_recipients: ["person@example.com"],
  };
}

test("send accepts only one trusted primary pointer or non-repeating key gesture", () => {
  const button = {};
  const pointer = { button, pointerId: 1 };
  assert.equal(trustedSendGesture({ isTrusted: true, type: "pointerup", button: 0, pointerId: 1, target: button }, button, pointer), true);
  assert.equal(trustedSendGesture({ isTrusted: true, type: "pointerup", button: 2, pointerId: 1, target: button }, button, pointer), false);
  assert.equal(trustedSendGesture({ isTrusted: true, type: "pointerup", button: 0, pointerId: 1, target: button }, button), false);
  assert.equal(trustedSendGesture({ isTrusted: true, type: "keydown", key: "Enter", target: button }, button), true);
  assert.equal(trustedSendGesture({ isTrusted: true, type: "keydown", key: " ", repeat: true, target: button }, button), false);
  assert.equal(trustedSendGesture({ isTrusted: false, type: "pointerup", button: 0, target: button }, button), false);
  assert.equal(trustedSendGesture({ isTrusted: true, type: "click", target: button }, button), false);
});

test("unsaved fields disable sending and the displayed digest is sent once", async () => {
  const root = new Node("section");
  const document = { createElement: (tag) => new Node(tag) };
  let draft = sampleDraft();
  const posts = [];
  const api = {
    async get(path) {
      assert.equal(path, "/outbox");
      return { drafts: [draft] };
    },
    async post(path, body) {
      posts.push({ path, body });
      if (path === "/outbox/edit") {
        draft = { ...draft, ...body.changes, digest: "digest-two", new_recipients: [] };
      }
      if (path === "/outbox/send") draft = { ...draft, state: "sent" };
      return { ok: true };
    },
  };
  let at = 0;
  const view = new OutboxView({ document, root, api, clock: () => at });
  await view.load();
  const send = find(root, (node) => node.dataset.outboxAction === "send");
  const save = find(root, (node) => node.dataset.outboxAction === "save");
  const body = find(root, (node) => node.dataset.outboxField === "body");
  assert.equal(body.value, "Whole body");
  assert.equal(save.disabled, true);
  const subject = find(root, (node) => node.dataset.outboxField === "subject");
  assert.equal(subject.value, "<unsafe subject>");

  body.value = "Edited body";
  root.listeners.input({ target: body });
  assert.equal(send.disabled, true);
  assert.equal(save.disabled, false);
  await view.onAction({ target: save, isTrusted: true });
  assert.equal(posts[0].path, "/outbox/edit");
  assert.equal(posts[0].body.digest, "digest-one");
  assert.equal(posts[0].body.changes.body, "Edited body");

  const refreshedSend = find(root, (node) => node.dataset.outboxAction === "send");
  const press = async () => {
    const common = { isTrusted: true, button: 0, pointerId: 7, target: refreshedSend, preventDefault() {} };
    root.listeners.pointerdown({ ...common, type: "pointerdown" });
    root.listeners.pointerup({ ...common, type: "pointerup" });
    await new Promise(setImmediate);
  };
  // The page just moved: a press already on its way must not land on a Send that slid under it.
  await press();
  assert.equal(posts.length, 1);
  at += 801;
  await view.load();
  assert.equal(find(root, (node) => node.dataset.outboxAction === "send"), refreshedSend, "an unchanged list is left alone");
  await press();
  assert.equal(posts[1].path, "/outbox/send");
  assert.deepEqual(posts[1].body, { id: "draft-1", digest: "digest-two" });
  assert.equal(root.hidden, true);
  assert.equal(refreshedSend.disabled, true);
});

test("synthetic events and unsaved content cannot call the send route", async () => {
  const root = new Node("section");
  const document = { createElement: (tag) => new Node(tag) };
  const posts = [];
  const api = {
    async get() {
      return { drafts: [sampleDraft()] };
    },
    async post(path) {
      posts.push(path);
      return { ok: true };
    },
  };
  const view = new OutboxView({ document, root, api });
  await view.load();
  const send = find(root, (node) => node.dataset.outboxAction === "send");
  view.onSendGesture({
    isTrusted: false,
    type: "pointerup",
    button: 0,
    target: send,
    preventDefault() {},
  });
  view.onSendGesture({
    isTrusted: true,
    type: "pointerup",
    button: 0,
    pointerId: 4,
    target: send,
    preventDefault() {},
  });
  await view.onAction({ target: send, isTrusted: true });
  assert.deepEqual(posts, []);
});

test("an address shows where it is really delivered, as the server says", async () => {
  const [shown, sent] = ["exämple.com", "xn--exmple-cua.com"].map((domain) => ["pat", domain].join("@"));
  const root = new Node("section");
  const draft = { ...sampleDraft(), to: [shown], cc: [], bcc: [], delivered: { [shown]: sent } };
  const view = new OutboxView({ document: { createElement: (tag) => new Node(tag) }, root, api: { get: async () => ({ drafts: [draft] }) } });
  await view.load();
  const marks = find(root, (node) => node.className === "outbox-recipient-marks");
  assert.ok(marks.textContent.includes(`${shown} (${sent})`));
});
