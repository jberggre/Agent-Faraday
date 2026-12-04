import { describe, it } from "node:test";
import assert from "node:assert/strict";
import * as T from "../team-draft.js";

describe("emptyDraft", () => {
  it("returns a draft with an empty changes array", () => {
    const d = T.emptyDraft();
    assert.deepStrictEqual(d, { changes: [] });
  });
});

describe("applyChange", () => {
  it("last change wins per position and op", () => {
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "model", position: "p1", model: "gpt-4" });
    d = T.applyChange(d, { op: "model", position: "p1", model: "claude" });
    assert.strictEqual(T.draftSize(d), 1);
    const tree = { root: "owner", positions: [{ id: "p1", name: "X" }], routes: [], helpers: [] };
    const out = T.draftedTree(tree, d);
    assert.strictEqual(out.positions[0].model, "claude");
  });

  it("two different ops on one position are both kept", () => {
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "model", position: "p1", model: "gpt-4" });
    d = T.applyChange(d, { op: "hands_to", position: "p1", helpers: ["h1"] });
    assert.strictEqual(T.draftSize(d), 2);
    const tree = { root: "owner", positions: [{ id: "p1", name: "X" }], routes: [], helpers: [] };
    const out = T.draftedTree(tree, d);
    assert.strictEqual(out.positions[0].model, "gpt-4");
    assert.deepStrictEqual(out.positions[0].hands_to, ["h1"]);
  });

  it("add_position keyed by id", () => {
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "add_position", id: "p2", name: "Y", reports_to: "owner", model: "gpt-4", mandate: "", task_id: "t1", task_text: "do" });
    d = T.applyChange(d, { op: "add_position", id: "p2", name: "Z", reports_to: "owner", model: "claude", mandate: "", task_id: "t2", task_text: "fix" });
    assert.strictEqual(T.draftSize(d), 1);
    const tree = { root: "owner", positions: [{ id: "owner", name: "Owner", reports: [] }], routes: [], helpers: [] };
    const out = T.draftedTree(tree, d);
    const p2 = out.positions.find((p) => p.id === "p2");
    assert.strictEqual(p2.name, "Z");
    assert.strictEqual(p2.model, "claude");
  });

  it("does not mutate its input", () => {
    const draft = T.emptyDraft();
    const change = { op: "model", position: "p1", model: "gpt-4" };
    const before = JSON.stringify(draft);
    T.applyChange(draft, change);
    assert.strictEqual(JSON.stringify(draft), before);
  });
});

describe("draftSize", () => {
  it("returns 0 for an empty draft", () => {
    assert.strictEqual(T.draftSize(T.emptyDraft()), 0);
  });

  it("returns the number of changes", () => {
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "model", position: "p1", model: "gpt-4" });
    assert.strictEqual(T.draftSize(d), 1);
    d = T.applyChange(d, { op: "hands_to", position: "p1", helpers: ["h1"] });
    assert.strictEqual(T.draftSize(d), 2);
  });
});

describe("draftedTree", () => {
  it("sets model on a position", () => {
    const tree = { root: "owner", positions: [{ id: "p1", name: "X" }], routes: [], helpers: [] };
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "model", position: "p1", model: "claude" });
    const out = T.draftedTree(tree, d);
    assert.strictEqual(out.positions[0].model, "claude");
  });

  it("sets hands_to on a position", () => {
    const tree = { root: "owner", positions: [{ id: "p1", name: "X" }], routes: [], helpers: [] };
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "hands_to", position: "p1", helpers: ["h1", "h2"] });
    const out = T.draftedTree(tree, d);
    assert.deepStrictEqual(out.positions[0].hands_to, ["h1", "h2"]);
  });

  it("re-orders helpers when hands_to changes", () => {
    const tree = { root: "owner", positions: [{ id: "p1", name: "X", hands_to: ["h3"] }], routes: [], helpers: [] };
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "hands_to", position: "p1", helpers: ["h1", "h2"] });
    const out = T.draftedTree(tree, d);
    assert.deepStrictEqual(out.positions[0].hands_to, ["h1", "h2"]);
  });

  it("moves a card: old parent no longer lists it, new parent does", () => {
    const tree = {
      root: "owner",
      positions: [
        { id: "owner", name: "Owner", reports: ["p1"] },
        { id: "p1", name: "P1", reports_to: "owner", reports: [] },
      ],
      routes: [],
      helpers: [],
    };
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "reports_to", position: "p1", to: "owner" }); // already owner, no-op effectively

    const tree2 = {
      root: "owner",
      positions: [
        { id: "owner", name: "Owner", reports: ["p1"] },
        { id: "p1", name: "P1", reports_to: "owner", reports: [] },
        { id: "p2", name: "P2", reports_to: "owner", reports: [] },
      ],
      routes: [],
      helpers: [],
    };
    let d2 = T.emptyDraft();
    d2 = T.applyChange(d2, { op: "reports_to", position: "p1", to: "p2" });
    const out = T.draftedTree(tree2, d2);

    // p1 should no longer be in owner's reports
    assert.ok(!out.positions.find((p) => p.id === "owner").reports.includes("p1"));
    // p1 should be in p2's reports
    assert.ok(out.positions.find((p) => p.id === "p2").reports.includes("p1"));
    // p1's reports_to should be p2
    assert.strictEqual(out.positions.find((p) => p.id === "p1").reports_to, "p2");
  });

  it("add_position appends a position with correct defaults", () => {
    const tree = { root: "owner", positions: [{ id: "owner", name: "Owner", reports: [] }], routes: [], helpers: [] };
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "add_position", id: "p1", name: "New", reports_to: "owner", model: null, mandate: "", task_id: "t1", task_text: "do" });
    const out = T.draftedTree(tree, d);
    const p1 = out.positions.find((p) => p.id === "p1");
    assert.deepStrictEqual(p1.chat, []);
    assert.deepStrictEqual(p1.hands_to, []);
    assert.deepStrictEqual(p1.tasks, ["t1"]);
    assert.strictEqual(p1.vision, false);
    assert.ok(out.positions.find((p) => p.id === "owner").reports.includes("p1"));
  });

  it("sets the position's chat list", () => {
    const tree = { root: "owner", positions: [{ id: "p1", name: "X" }], routes: [], helpers: [] };
    let d = T.emptyDraft();
    d = T.applyChange(d, { op: "chat", position: "p1", chat: ["a", "b"] });
    const out = T.draftedTree(tree, d);
    assert.deepStrictEqual(out.positions[0].chat, ["a", "b"]);
  });
});

describe("subtreeIds", () => {
  it("returns the id plus every id under it", () => {
    const tree = {
      root: "owner",
      positions: [
        { id: "owner", name: "Owner", reports: ["p1"] },
        { id: "p1", name: "P1", reports_to: "owner", reports: ["p2"] },
        { id: "p2", name: "P2", reports_to: "p1", reports: [] },
      ],
      routes: [],
      helpers: [],
    };
    assert.deepStrictEqual(T.subtreeIds(tree, "owner"), ["owner", "p1", "p2"]);
    assert.deepStrictEqual(T.subtreeIds(tree, "p1"), ["p1", "p2"]);
    assert.deepStrictEqual(T.subtreeIds(tree, "p2"), ["p2"]);
  });

  it("handles unknown id gracefully", () => {
    const tree = { root: "owner", positions: [], routes: [], helpers: [] };
    assert.deepStrictEqual(T.subtreeIds(tree, "x"), ["x"]);
  });
});

describe("reportsToOptions", () => {
  it("returns owner plus non-subtree position ids", () => {
    const tree = {
      root: "owner",
      positions: [
        { id: "owner", name: "Owner", reports: ["p1"] },
        { id: "p1", name: "P1", reports_to: "owner", reports: [] },
        { id: "p2", name: "P2", reports_to: "owner", reports: [] },
      ],
      routes: [],
      helpers: [],
    };
    // p1 can report to owner and p2 (not itself or its subtree)
    assert.deepStrictEqual(T.reportsToOptions(tree, "p1"), ["owner", "p2"]);
  });

  it("leaves out the position's own subtree", () => {
    const tree = {
      root: "owner",
      positions: [
        { id: "owner", name: "Owner", reports: ["p1"] },
        { id: "p1", name: "P1", reports_to: "owner", reports: ["p2"] },
        { id: "p2", name: "P2", reports_to: "p1", reports: [] },
      ],
      routes: [],
      helpers: [],
    };
    // p1 cannot report to itself or p2 (its subtree)
    assert.deepStrictEqual(T.reportsToOptions(tree, "p1"), ["owner"]);
  });

  it("leaves out 'owner' for the owner position itself", () => {
    const tree = {
      root: "owner",
      positions: [
        { id: "owner", name: "Owner", reports: [] },
      ],
      routes: [],
      helpers: [],
    };
    assert.deepStrictEqual(T.reportsToOptions(tree, "owner"), []);
  });
});

describe("helperOptions", () => {
  it("leaves out helpers already in hands_to", () => {
    const tree = {
      root: "owner",
      positions: [{ id: "p1", name: "P1", hands_to: ["h1"] }],
      routes: [],
      helpers: [
        { name: "h1", state: "available", reason: null },
        { name: "h2", state: "available", reason: null },
      ],
    };
    const opts = T.helperOptions(tree, "p1");
    assert.strictEqual(opts.length, 1);
    assert.strictEqual(opts[0].name, "h2");
  });

  it("disables blocked helpers and includes their reason", () => {
    const tree = {
      root: "owner",
      positions: [{ id: "p1", name: "P1", hands_to: [] }],
      routes: [],
      helpers: [
        { name: "h1", state: "blocked", reason: "overloaded" },
        { name: "h2", state: "available", reason: null },
      ],
    };
    const opts = T.helperOptions(tree, "p1");
    assert.strictEqual(opts.length, 2);
    const blocked = opts.find((o) => o.name === "h1");
    assert.ok(blocked.disabled);
    assert.strictEqual(blocked.reason, "overloaded");
    const avail = opts.find((o) => o.name === "h2");
    assert.strictEqual(avail.disabled, false);
  });

  it("returns empty for unknown position", () => {
    const tree = { root: "owner", positions: [], routes: [], helpers: [] };
    assert.deepStrictEqual(T.helperOptions(tree, "x"), []);
  });
});

describe("moveItem", () => {
  it("moves an item up", () => {
    assert.deepStrictEqual(T.moveItem(["a", "b", "c"], 2, -1), ["a", "c", "b"]);
  });

  it("moves an item down", () => {
    assert.deepStrictEqual(T.moveItem(["a", "b", "c"], 0, 1), ["b", "a", "c"]);
  });

  it("returns unchanged when out of range (clamped)", () => {
    assert.deepStrictEqual(T.moveItem(["a", "b"], -5, -1), ["a", "b"]);
    assert.deepStrictEqual(T.moveItem(["a", "b"], 5, 1), ["a", "b"]);
  });

  it("returns empty for empty list", () => {
    assert.deepStrictEqual(T.moveItem([], 0, 1), []);
  });
});

describe("removeItem", () => {
  it("removes the item at index", () => {
    assert.deepStrictEqual(T.removeItem(["a", "b", "c"], 1), ["a", "c"]);
  });

  it("handles out of range (clamped)", () => {
    const list = ["a", "b"];
    assert.deepStrictEqual(T.removeItem(list, -5), ["b"]);
    assert.deepStrictEqual(T.removeItem(list, 5), ["a"]);
  });

  it("returns empty for empty list", () => {
    assert.deepStrictEqual(T.removeItem([], 0), []);
  });
});

// ── editing a helper chain starts from the chain on screen ──

const chainTree = () => ({
  root: "owner",
  positions: [
    { id: "builder", name: "Builder", model: "m", reports_to: "owner", reports: [], chat: [], hands_to: ["a", "b", "c"], tasks: [], vision: false },
  ],
  helpers: [{ name: "a", state: "ready" }, { name: "b", state: "ready" }, { name: "c", state: "ready" }, { name: "d", state: "ready" }],
  routes: {},
});

it("editHands: the first move down re-orders the chain that is on screen, it does not empty it", () => {
  const draft = T.editHands(chainTree(), T.emptyDraft(), "builder", { kind: "down", index: 0 });
  assert.deepEqual(draft.changes, [{ op: "hands_to", position: "builder", helpers: ["b", "a", "c"] }]);
});

it("editHands: remove and add start from the drafted chain and keep the rest", () => {
  const tree = chainTree();
  let draft = T.editHands(tree, T.emptyDraft(), "builder", { kind: "remove", index: 1 });
  assert.deepEqual(draft.changes[0].helpers, ["a", "c"]);
  draft = T.editHands(tree, draft, "builder", { kind: "add", helper: "d" });
  assert.deepEqual(draft.changes[0].helpers, ["a", "c", "d"]);
  draft = T.editHands(tree, draft, "builder", { kind: "up", index: 2 });
  assert.deepEqual(draft.changes[0].helpers, ["a", "d", "c"]);
});

it("editHands: adding a helper already in the chain, or an unknown position, changes nothing", () => {
  const tree = chainTree();
  assert.deepEqual(T.editHands(tree, T.emptyDraft(), "builder", { kind: "add", helper: "a" }).changes, []);
  assert.deepEqual(T.editHands(tree, T.emptyDraft(), "nobody", { kind: "down", index: 0 }).changes, []);
});

// ── what the Apply button sends ──

it("applyRequest names the preview by the id the server gave it, and the typed phrase", () => {
  assert.deepEqual(T.applyRequest({ preview_id: "p1", confirm: "APPLY TEAM" }, " APPLY TEAM "), { preview_id: "p1", confirm: "APPLY TEAM" });
  assert.equal(T.applyRequest(null, "APPLY TEAM"), null);
  assert.equal(T.applyRequest({ id: "wrong-key" }, "APPLY TEAM"), null);
  assert.equal(T.applyRequest({ preview_id: "p1" }, "   "), null);
});

it("the app sends applyRequest, never a made-up preview key", async () => {
  const { readFileSync } = await import("node:fs");
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.doesNotMatch(main, /teamPreview\?\.id/);
  assert.match(main, /applyRequest\(state\.teamPreview/);
});

// ── editChat: same pattern as editHands but for the chat provider chain ──

const chatTree = () => ({
  root: "owner",
  positions: [
    { id: "builder", name: "Builder", model: "m", reports_to: "owner", reports: [], chat: ["p1", "p2"], hands_to: [], tasks: [], vision: false },
  ],
  helpers: [],
  routes: {},
});

const providers = [
  { id: "p1", model: "qwen3.6:35b-a3b", hosted: false },
  { id: "p2", model: "claude-sonnet", hosted: true },
  { id: "p3", model: "gpt-4o", hosted: true },
  { id: "p4", model: "llama3.1:8b", hosted: false },
];

it("editChat: the first move down re-orders the on-screen chain", () => {
  const draft = T.editChat(chatTree(), T.emptyDraft(), "builder", { kind: "down", index: 0 });
  assert.deepEqual(draft.changes, [{ op: "chat", position: "builder", chat: ["p2", "p1"] }]);
});

it("editChat: remove and add start from the drafted chain and keep the rest", () => {
  const tree = chatTree();
  let draft = T.editChat(tree, T.emptyDraft(), "builder", { kind: "remove", index: 0 });
  assert.deepEqual(draft.changes[0].chat, ["p2"]);
  draft = T.editChat(tree, draft, "builder", { kind: "add", provider: "p3" });
  assert.deepEqual(draft.changes[0].chat, ["p2", "p3"]);
});

it("editChat: adding a present provider is a no-op", () => {
  const tree = chatTree();
  assert.deepEqual(T.editChat(tree, T.emptyDraft(), "builder", { kind: "add", provider: "p1" }).changes, []);
});

it("editChat: unknown position changes nothing", () => {
  const tree = chatTree();
  assert.deepEqual(T.editChat(tree, T.emptyDraft(), "nobody", { kind: "down", index: 0 }).changes, []);
});

// ── chatOptions ──

it("chatOptions returns providers not already in the position's chat", () => {
  const tree = { root: "owner", positions: [{ id: "p1", name: "X", chat: ["p1"] }], routes: [], helpers: [] };
  assert.deepStrictEqual(T.chatOptions(tree, "p1", providers), ["p2", "p3", "p4"]);
});

it("chatOptions returns all when chat is empty", () => {
  const tree = { root: "owner", positions: [{ id: "p1", name: "X", chat: [] }], routes: [], helpers: [] };
  assert.deepStrictEqual(T.chatOptions(tree, "p1", providers), ["p1", "p2", "p3", "p4"]);
});

it("chatOptions returns empty for unknown position", () => {
  const tree = { root: "owner", positions: [], routes: [], helpers: [] };
  assert.deepStrictEqual(T.chatOptions(tree, "x", providers), []);
});

// ── modelLabel ──

it("modelLabel returns 'local' for a non-hosted provider match", () => {
  assert.strictEqual(T.modelLabel("qwen3.6:35b-a3b", providers), "Qwen 3.6 · 35B MoE (3B active) · local");
});

it("modelLabel returns 'cloud' for a hosted provider match", () => {
  assert.strictEqual(T.modelLabel("claude-sonnet", providers), "claude-sonnet · cloud");
});

it("modelLabel returns 'local' when model not found in catalogue", () => {
  assert.strictEqual(T.modelLabel("unknown-model", providers), "unknown-model · local");
});

it("modelLabel returns 'no model' for empty string", () => {
  assert.strictEqual(T.modelLabel("", providers), "no model");
});

it("modelLabel returns 'no model' for 'none'", () => {
  assert.strictEqual(T.modelLabel("none", providers), "no model");
});

it("modelLabel returns 'no model' for null", () => {
  assert.strictEqual(T.modelLabel(null, providers), "no model");
});

// ── helperOptions for images positions ───────────────────────

const imagesTree = () => ({
  root: "owner",
  positions: [
    { id: "images", name: "Images", kind: "images", model: null, reports_to: "owner", reports: [], chat: [], hands_to: [], tasks: [], vision: false, options: ["provider-a", "provider-b", "provider-c"] },
  ],
  helpers: [{ name: "opencode-zen", state: "ready" }],
  routes: {},
});

it("helperOptions for an images position uses position.options, not tree.helpers", () => {
  const tree = imagesTree();
  const opts = T.helperOptions(tree, "images");
  assert.strictEqual(opts.length, 3);
  assert.deepStrictEqual(opts.map((o) => o.name), ["provider-a", "provider-b", "provider-c"]);
  assert.ok(opts.every((o) => !o.disabled));
});

it("helperOptions for an images position excludes what is already in hands_to", () => {
  const tree = imagesTree();
  tree.positions[0].hands_to = ["provider-a"];
  const opts = T.helperOptions(tree, "images");
  assert.strictEqual(opts.length, 2);
  assert.deepStrictEqual(opts.map((o) => o.name), ["provider-b", "provider-c"]);
});

it("helperOptions for an images position returns empty when all options are taken", () => {
  const tree = imagesTree();
  tree.positions[0].hands_to = ["provider-a", "provider-b", "provider-c"];
  const opts = T.helperOptions(tree, "images");
  assert.strictEqual(opts.length, 0);
});

it("helperOptions for an images position returns empty when options is missing", () => {
  const tree = imagesTree();
  delete tree.positions[0].options;
  const opts = T.helperOptions(tree, "images");
  assert.strictEqual(opts.length, 0);
});

// ── editHands on an images position reorders its chain ───────

it("editHands: a drafted hands_to on an images position reorders its chain", () => {
  const tree = imagesTree();
  let draft = T.editHands(tree, T.emptyDraft(), "images", { kind: "add", helper: "provider-b" });
  assert.deepEqual(draft.changes, [{ op: "hands_to", position: "images", helpers: ["provider-b"] }]);
  draft = T.editHands(tree, draft, "images", { kind: "add", helper: "provider-a" });
  assert.deepEqual(draft.changes[0].helpers, ["provider-b", "provider-a"]);
  draft = T.editHands(tree, draft, "images", { kind: "up", index: 1 });
  assert.deepEqual(draft.changes[0].helpers, ["provider-a", "provider-b"]);
});

it("helperOptions for an images position come from options (not helpers)", () => {
  const tree = imagesTree();
  // provider-c is not in hands_to yet
  const opts = T.helperOptions(tree, "images");
  assert.ok(opts.some((o) => o.name === "provider-c"));
});

it("modelLabel reads the catalogue as the server sends it (providers holding models), so a cloud model says cloud", () => {
  const providers = [
    { id: "ollama", hosted: false, models: [{ id: "ollama:qwen3.6:35b-a3b", model: "qwen3.6:35b-a3b" }] },
    { id: "openai", hosted: true, models: [{ id: "openai:deepseek-flash", model: "deepseek-flash" }] },
  ];
  assert.equal(T.modelLabel("deepseek-flash", providers), "deepseek-flash · cloud");
  assert.equal(T.modelLabel("qwen3.6:35b-a3b", providers), "Qwen 3.6 · 35B MoE (3B active) · local");
  assert.equal(T.modelLabel("deepseek-flash", [{ model: "deepseek-flash", hosted: true }]), "deepseek-flash · cloud");
});
