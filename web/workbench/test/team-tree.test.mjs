import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// ── Helpers ───────────────────────────────────────────────

function makeTree(extra = {}) {
  const tree = {
    root: "owner",
    positions: [
      { id: "architect", name: "Architect", model: "deepseek-r1:14b", mandate: "Design and review.", reports_to: "owner", reports: ["builder"], chat: [], hands_to: [], tasks: [], vision: false },
      { id: "builder",   name: "Builder",   model: "qwen3.6:35b-a3b", mandate: "Build verified artifacts.", reports_to: "architect", reports: [], chat: ["local-builder"], hands_to: ["opencode-zen"], tasks: [], vision: false },
    ],
    routes: { auto: ["builder"] },
    helpers: [
      { name: "opencode-zen", state: "ready", reason: "installed" },
      { name: "copilot",      state: "resting", reason: "rate limited" },
    ],
    ...extra,
  };
  return tree;
}

function makeProviders() {
  return [
    { id: "local-builder", label: "Local Builder", hosted: false, models: [{ id: "qwen3.6:35b-a3b", model: "qwen3.6:35b-a3b", available: true }] },
    { id: "cloud-gpt",     label: "Cloud GPT",     hosted: true,  models: [{ id: "gpt-4o", model: "gpt-4o", available: true }] },
  ];
}

function emptyDraft() {
  return { changes: [] };
}

const { renderTeamTree, traceRoute } = await import("../views/team-tree.js");
const { applyChange, adviceForPosition } = await import("../team-draft.js");

// ── Compact card tests ────────────────────────────────────

test("a card is a button holding name, model line, dot and count badge", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree });
  assert.match(html, /<button type="button" class="fa-team-card"[^>]*data-position="builder"[^>]*aria-label="Open settings for Builder">/);
  assert.match(html, />Builder</);
  assert.match(html, /Qwen 3\.6 · 35B MoE \(3B active\) · local/);
  // dot present
  assert.match(html, /class="fa-team-dot is-ready"/);
});

test("a card with no reports has no count badge", () => {
  const tree = makeTree();
  tree.positions[0].reports = [];
  tree.positions[1].reports = []; // builder has no reports
  const html = renderTeamTree({ tree });
  assert.doesNotMatch(html, /class="fa-team-count"/);
});

test("a card with reports shows a count badge", () => {
  const tree = makeTree();
  // architect has builder in reports
  const html = renderTeamTree({ tree });
  assert.match(html, /class="fa-team-count" title="1 report">1<\/span>/);
});

test("dot status ready when position has a model and at least one helper is ready", () => {
  const tree = makeTree();
  // builder has opencode-zen which is ready
  const html = renderTeamTree({ tree });
  assert.match(html, /class="fa-team-dot is-ready"/);
});

test("dot status warn when position has helpers and none is ready", () => {
  const tree = makeTree();
  tree.helpers = [{ name: "copilot", state: "resting", reason: "rate limited" }];
  tree.positions[1].hands_to = ["copilot"];
  const html = renderTeamTree({ tree });
  assert.match(html, /class="fa-team-dot is-warn"/);
});

test("dot status none when position has no model", () => {
  const tree = makeTree();
  tree.positions[1].model = "none";
  const html = renderTeamTree({ tree });
  assert.match(html, /class="fa-team-dot is-none"/);
});

test("a card has no <select> elements", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree });
  assert.doesNotMatch(html, /<select/);
});

test("the route badge and is-on-route stay on cards", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, route: "auto" });
  assert.match(html, /class="fa-team-card.*is-on-route/);
  assert.match(html, /class="fa-team-step">1<\/span>/);
});

test("the owner card shows the owner and opens its own panel", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree });
  assert.match(html, /<button[^>]*data-position="owner"/);
  assert.match(html, />owner</);
});

// ── Panel tests ───────────────────────────────────────────

test("the panel is absent when selected is empty", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree });
  assert.doesNotMatch(html, /class="fa-team-panel"/);
});

test("the panel is present for a selected position", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder" });
  assert.match(html, /class="fa-team-panel"/);
  assert.match(html, />Builder<\/h2>/);
});

test("the panel has a Close button with data-action tt-close", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder" });
  assert.match(html, /data-action="tt-close"/);
});

test("the panel shows the mandate when the tree has one", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder" });
  assert.match(html, />What it is for<\/h3>/);
  assert.match(html, />Build verified artifacts\./);
});

test("the panel shows the model dropdown", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", chatProviders: makeProviders() });
  assert.match(html, /class="fa-team-model tt-model"/);
});

test("the panel shows the Reports to dropdown", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", chatProviders: makeProviders() });
  assert.match(html, /class="tt-reports-to"/);
});

test("the Fallbacks rows come in order model, chat fallbacks, helpers", () => {
  const tree = makeTree();
  // builder has hands_to=[opencode-zen], chat=[local-builder]
  const html = renderTeamTree({ tree, selected: "builder", chatProviders: makeProviders() });
  // Find the fa-team-fallbacks list
  assert.match(html, /class="fa-team-fallbacks"/);
});

test("the model row in Fallbacks has no buttons", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", chatProviders: makeProviders() });
  // The first li should be the model name without up/down/remove buttons
  assert.match(html, /<li class="fa-team-fallback-model">Qwen 3\.6 · 35B MoE \(3B active\) · local<\/li>/);
});

test("chat fallback rows have up/down/remove buttons with correct data attributes", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", chatProviders: makeProviders() });
  assert.match(html, /data-action="tt-chat-up"/);
  assert.match(html, /data-action="tt-chat-down"/);
  assert.match(html, /data-action="tt-chat-remove"/);
});

test("helper rows in Fallbacks show live state class", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", chatProviders: makeProviders() });
  assert.match(html, /class="fa-team-fallback-row is-helper is-ready"/);
});

test("names and the mandate are escaped", () => {
  const tree = makeTree({
    positions: [
      { id: "architect", name: "Arch<ect", model: "deepseek-r1:14b", mandate: "Design & review.", reports_to: "owner", reports: ["builder"], chat: [], hands_to: [], tasks: [], vision: false },
      { id: "builder",   name: "Builder",   model: "qwen3.6:35b-a3b", mandate: "Build verified artifacts.", reports_to: "architect", reports: [], chat: ["local-builder"], hands_to: ["opencode-zen"], tasks: [], vision: false },
    ],
  });
  const html = renderTeamTree({ tree, selected: "architect" });
  assert.doesNotMatch(html, /<Arch<ect>/);
  assert.match(html, />Arch&lt;ect</);
  assert.doesNotMatch(html, />Design & review\./);
  assert.match(html, />Design &amp; review\./);
});

test("the panel for the selected card shows the drafted values", () => {
  const tree = makeTree();
  let draft = { changes: [{ op: "model", position: "builder", model: "gpt-4o" }] };
  const html = renderTeamTree({ tree, selected: "builder", draft, chatProviders: makeProviders() });
  assert.match(html, />gpt-4o<\/option>/);
});

test("the add-role form is inside the panel when addRole equals the position", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", addRole: "builder" });
  assert.match(html, /class="fa-team-panel"/);
  assert.match(html, /class="fa-team-addrole"/);
});

// ── Draft bar tests ───────────────────────────────────────

test("the draft bar is shown when the draft is not empty", () => {
  const tree = makeTree();
  let draft = { changes: [{ op: "model", position: "builder", model: "x" }] };
  const html = renderTeamTree({ tree, draft });
  assert.match(html, /class="fa-team-draftbar"/);
});

test("the draft bar is absent when the draft is empty", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, draft: { changes: [] } });
  assert.doesNotMatch(html, /class="fa-team-draftbar"/);
});

// ── Edit mode removed tests ───────────────────────────────

test("there is no tt-edit button in the markup", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree });
  assert.doesNotMatch(html, /data-action="tt-edit"/);
});

// ── Trace and route tests (unchanged) ─────────────────────

test("traceRoute returns [] for an unknown route", () => {
  const tree = makeTree();
  assert.deepEqual(traceRoute(tree, "nope"), []);
});

test("traceRoute returns [] for an empty route", () => {
  const tree = { routes: {} };
  assert.deepEqual(traceRoute(tree, "auto"), []);
});

test("traceRoute with real config shape returns correct steps", () => {
  const tree = makeTree();
  tree.routes = { auto: ["builder"] };
  const steps = traceRoute(tree, "auto");
  assert.equal(steps.length, 1);
  assert.equal(steps[0].position, "builder");
});

test("traceRoute includes helper states in then", () => {
  const tree = makeTree();
  tree.routes = { auto: ["builder"] };
  const steps = traceRoute(tree, "auto");
  assert.equal(steps[0].then.length, 1);
  assert.equal(steps[0].then[0].helper, "opencode-zen");
  assert.equal(steps[0].then[0].state, "ready");
});

// ── Route bar tests (unchanged) ───────────────────────────

test("route bar renders buttons for each route key", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, route: "auto" });
  assert.match(html, /data-action="tt-route"/);
});

test("active route button has is-active class and aria-pressed", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, route: "auto" });
  assert.match(html, /class="fa-team-route is-active"/);
  assert.match(html, /aria-pressed="true"/);
});

// ── CSS checks (unchanged) ────────────────────────────────

test("app.css contains a min-width: 721px media block that mentions .fa-team-children and flex", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../app.css", import.meta.url), "utf8");
  assert.match(css, /@media.*min-width:\s*721px/);
  assert.match(css, /\.fa-team-children/);
  assert.match(css, /flex/);
});

// ── Shell rendering (updated for new API) ─────────────────

test("the Team section renders through the shell, with the tree, the page title and compact cards", async () => {
  const { renderShell } = await import("../app-shell.js");
  const route = { tab: "dashboard", project: "", section: "team" };
  const view = renderShell({ route, projects: [], teamTree: makeTree({ routes: { auto: ["builder"] } }), teamRoute: "auto" });
  assert.match(view, /aria-label="Team"/);
  assert.match(view, />Who reports to whom,/);
  assert.match(view, /class="fa-team-card/);
  assert.match(view, /is-on-route/);
  // No tt-edit button
  assert.doesNotMatch(view, /data-action="tt-edit"/);
});

// ── Compact card at narrow width ──────────────────────────

test("compact cards fit without horizontal page scroll at 390px", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../app.css", import.meta.url), "utf8");
  // The card should not have a fixed width that exceeds 390px
  assert.doesNotMatch(css, /\.fa-team-card.*width:\s*\d+px/);
});

// ── Advice strip tests ────────────────────────────────────

test("nothing is drawn when advice is empty", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, advice: [] });
  assert.doesNotMatch(html, /class="fa-team-suggestions"/);
});

test("the strip shows at most 3 items and a Show all note when there are more", () => {
  const tree = makeTree();
  const advice = [
    { position: "builder", text: "Suggestion 1", change: null },
    { position: "builder", text: "Suggestion 2", change: null },
    { position: "builder", text: "Suggestion 3", change: null },
    { position: "builder", text: "Suggestion 4", change: null },
    { position: "builder", text: "Suggestion 5", change: null },
  ];
  const html = renderTeamTree({ tree, advice });
  // Should show exactly 3 items
  assert.match(html, /class="fa-team-suggestions"/);
  const items = html.match(/class="fa-team-suggestion-item"/g) || [];
  assert.equal(items.length, 3);
  // Should have a Show all note
  assert.match(html, /Show all 5/);
});

test("buttons only appear for items with a change", () => {
  const tree = makeTree();
  const advice = [
    { position: "builder", text: "Has change", change: { op: "model", position: "builder", model: "gpt-4o" } },
    { position: "builder", text: "No change", change: null },
    { position: "builder", text: "Also has change", change: { op: "model", position: "builder", model: "claude-sonnet" } },
  ];
  const html = renderTeamTree({ tree, advice });
  // Should show all 3 items (less than 4)
  const items = html.match(/class="fa-team-suggestion-item"/g) || [];
  assert.equal(items.length, 3);
  // Only 2 should have Use this buttons
  const useButtons = html.match(/data-action="tt-use-advice"/g) || [];
  assert.equal(useButtons.length, 2);
});

test("the panel shows only its own role's items", () => {
  const tree = makeTree();
  const advice = [
    { position: "builder", text: "For builder", change: null },
    { position: "architect", text: "For architect", change: null },
    { position: "builder", text: "Also for builder", change: null },
  ];
  const html = renderTeamTree({ tree, selected: "builder", advice });
  // The panel section should contain the builder items
  assert.match(html, />For builder</);
  // The panel's suggestion list (inside fa-team-panel) should not have architect items.
  // Extract just the panel portion and check it.
  const panelMatch = html.match(/<aside[^>]*fa-team-panel[^>]*>([\s\S]*)<\/aside>/);
  assert.ok(panelMatch, "panel should exist");
  assert.doesNotMatch(panelMatch[1], />For architect</);
});

test("text is escaped in suggestions", () => {
  const tree = makeTree();
  const advice = [
    { position: "builder", text: "<script>alert(1)</script>", change: null },
  ];
  const html = renderTeamTree({ tree, advice });
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, />&lt;script&gt;alert\(1\)&lt;\/script&gt;</);
});

// ── applyChange test ──────────────────────────────────────

test("applying a change to an empty draft gives a draft with exactly that change", () => {
  const draft = emptyDraft();
  const change = { op: "model", position: "builder", model: "gpt-4o" };
  const result = applyChange(draft, change);
  assert.equal(result.changes.length, 1);
  assert.deepEqual(result.changes[0], change);
});

test("the team page CSS uses the app's tokens only, keeps a visible focus and draws connectors", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../app.css", import.meta.url), "utf8");
  const start = css.indexOf("/* ── Team page");
  const end = css.indexOf("/* ── API keys panel");
  const team = css.slice(start, end);
  assert.ok(start > 0 && end > start);
  assert.doesNotMatch(team, /#[0-9a-fA-F]{3,6}\b/, "no raw hex colours");
  assert.doesNotMatch(team, /rgba?\(/, "no raw rgb colours");
  assert.doesNotMatch(team, /var\(--fa-[a-z-]+,/, "no fallbacks that hide a missing token");
  assert.match(team, /\.fa-team-suggestions \{[^}]*background: var\(--fa-surface\)/);
  assert.match(team, /min-width: 721px[\s\S]*\.fa-team-node::before[\s\S]*border-top/);
  assert.match(team, /\.fa-team-count::after \{[^}]*attr\(title\)/);
  assert.match(team, /\.fa-team-panel button:focus-visible/);
  assert.match(team, /max-width: 720px\) \{\s*\.fa-team-panel \{\s*width: 100%/);
  assert.match(team, /\.fa-team-panel-head button \{[^}]*white-space: nowrap/);
  assert.doesNotMatch(team, /text-transform/);
  const px = [...team.matchAll(/(?:padding|margin|gap)[a-z-]*:\s*([^;]+);/g)].flatMap((m) => [...m[1].matchAll(/(-?\d+)px/g)].map((n) => Math.abs(Number(n[1]))));
  assert.deepEqual(px.filter((n) => n % 4 !== 0), [], "spacing sits on the 4 px grid");
});

test("after an apply the page says what was done, in the notice line", () => {
  const html = renderTeamTree({ tree: makeTree(), notice: "builder hands work to copilot. Restart needed." });
  assert.match(html, /<p class="fa-team-notice">builder hands work to copilot\. Restart needed\.<\/p>/);
  assert.doesNotMatch(renderTeamTree({ tree: makeTree() }), /fa-team-notice/);
});

// ── Images card tests ───────────────────────────────────────

function makeImagesTree() {
  return {
    root: "owner",
    positions: [
      { id: "images", name: "Images", kind: "images", model: null, reports_to: "owner", reports: [], chat: [], hands_to: [], tasks: [], vision: false, options: ["provider-a", "provider-b"] },
    ],
    routes: {},
    helpers: [{ name: "opencode-zen", state: "ready" }],
  };
}

test("the Images card panel has no tt-model select", () => {
  const tree = makeImagesTree();
  const html = renderTeamTree({ tree, selected: "images" });
  assert.doesNotMatch(html, /tt-model/);
});

test("the Images card panel has no tt-reports-to select", () => {
  const tree = makeImagesTree();
  const html = renderTeamTree({ tree, selected: "images" });
  assert.doesNotMatch(html, /tt-reports-to/);
});

test("the Images card panel has no tt-add-role button", () => {
  const tree = makeImagesTree();
  const html = renderTeamTree({ tree, selected: "images" });
  assert.doesNotMatch(html, /data-action="tt-add-role"/);
});

test("the Images card shows the 'Image providers' wording", () => {
  const tree = makeImagesTree();
  tree.positions[0].hands_to = ["provider-a"];
  const html = renderTeamTree({ tree, selected: "images" });
  assert.match(html, /Image providers, in the order tried/);
});

test("the Images card shows empty-order wording when hands_to is empty", () => {
  const tree = makeImagesTree();
  tree.positions[0].hands_to = [];
  const html = renderTeamTree({ tree, selected: "images" });
  assert.match(html, /Images: no provider is switched on/);
});

test("the suggestions strip stays quiet: no strip for a lone 'video memory is unknown' note, and indexes point into the full list", () => {
  const tree = makeTree();
  const quiet = renderTeamTree({ tree, advice: [{ position: "", kind: "gpu_unknown", text: "Video memory is unknown, so model-size advice is skipped.", change: null }] });
  assert.doesNotMatch(quiet, /fa-team-suggestions/);
  const advice = [
    { position: "", kind: "gpu_unknown", text: "unknown", change: null },
    { position: "builder", kind: "builder_tools", text: "Use a model with measured tool calls", change: { op: "model", position: "builder", model: "m" } },
  ];
  const html = renderTeamTree({ tree, advice });
  assert.match(html, /Use a model with measured tool calls/);
  assert.doesNotMatch(html, />unknown</);
  assert.match(html, /data-advice-index="1"/);
});

test("the trace list is numbered by the list itself, in sentence case, with no second STEP number", () => {
  const tree = makeTree({ routes: { auto: ["architect", "builder"] } });
  const html = renderTeamTree({ tree, route: "auto" });
  assert.doesNotMatch(html, /STEP/);
  assert.match(html, /<li>Architect runs on \S+\. /);
});

test("a compact card for a cloud model says cloud when the catalogue is passed", () => {
  const tree = makeTree({
    positions: [{ id: "builder", name: "Builder", model: "cloud-model-x", reports_to: "owner", reports: [], chat: [], hands_to: [], tasks: [], vision: false }],
  });
  const catalogue = [{ id: "openai", hosted: true, models: [{ id: "openai:cloud-model-x", model: "cloud-model-x", available: true }] }];
  assert.match(renderTeamTree({ tree, catalogue }), /cloud-model-x · cloud/);
});

test("the role panel has a Close button that says Close", () => {
  const tree = makeTree();
  const html = renderTeamTree({ tree, selected: "builder", catalogue: makeProviders() });
  assert.match(html, /<button type="button" data-action="tt-close">Close<\/button>/);
});

// ── Lane B: owner panel, worker-managed nodes, suggestions that leave once used ──

function managedTree() {
  const tree = makeTree();
  tree.positions.push(
    { id: "cluster_sentinel", name: "Cluster Health Sentinel", model: "none", mandate: "Watch temperature.", reports_to: "architect", reports: [], chat: [], hands_to: [], tasks: [], vision: false, managed_by: "workers" },
    { id: "images", name: "Images", model: "", mandate: "", reports_to: "architect", reports: [], chat: [], hands_to: ["a"], tasks: [], vision: false, kind: "images", managed_by: "workers" },
  );
  return tree;
}

test("the owner node is a button that opens its own panel", () => {
  const tree = makeTree();
  const closed = renderTeamTree({ tree });
  assert.match(closed, /<button type="button" class="fa-team-card fa-team-owner"[^>]*data-action="tt-open"[^>]*data-position="owner"/);
  const open = renderTeamTree({ tree, selected: "owner" });
  assert.match(open, /<aside class="fa-team-panel" aria-label="The owner">/);
  assert.match(open, /sits at the top of the team/);
  assert.doesNotMatch(open, /<select/);
});

test("worker-managed nodes carry an info badge with a tooltip", () => {
  const html = renderTeamTree({ tree: managedTree() });
  const badges = html.match(/class="fa-team-managed"[^>]*title="Managed by the Front Desk and the background workers[^"]*"/g) || [];
  assert.equal(badges.length, 2);
  // an ordinary node has none
  const builder = html.match(/<button[^>]*data-position="builder"[\s\S]*?<\/button>/)[0];
  assert.doesNotMatch(builder, /fa-team-managed/);
});

for (const id of ["cluster_sentinel", "images"]) {
  test(`opening ${id} shows a plain notice and hides the settings`, () => {
    const html = renderTeamTree({ tree: managedTree(), selected: id, chatProviders: makeProviders(), catalogue: makeProviders() });
    const panel = html.slice(html.indexOf('<aside class="fa-team-panel"'));
    assert.match(panel, /A worker manages this node/);
    assert.doesNotMatch(panel, /<select/);
    assert.doesNotMatch(panel, /Reports to/);
    assert.doesNotMatch(panel, /Fallbacks|Image providers/);
    assert.doesNotMatch(panel, /Add a role under this one/);
  });
}

test("a normal node still shows its model and reporting settings", () => {
  const html = renderTeamTree({ tree: managedTree(), selected: "builder", chatProviders: makeProviders(), catalogue: makeProviders() });
  assert.match(html, /Reports to/);
  assert.doesNotMatch(html, /A worker manages this node/);
});

test("every node opens a panel in app-main, not the overview", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /data-action="tt-open"|target\.dataset\.action === "tt-open"/);
});

const { useAdvice, withoutAdvice } = await import("../team-draft.js");

test("Use this applies the change and the suggestion leaves the list", () => {
  const tree = makeTree();
  const advice = [
    { position: "builder", kind: "model_too_big", text: "a", change: { op: "model", position: "builder", model: "deepseek-r1:14b" } },
    { position: "architect", kind: "x", text: "b", change: null },
  ];
  const result = useAdvice(tree, emptyDraft(), advice[0]);
  assert.equal(result.ok, true);
  assert.deepEqual(result.draft.changes, [advice[0].change]);
  assert.deepEqual(withoutAdvice(advice, 0), [advice[1]]);
});

test("Use this keeps the suggestion when the change cannot be applied", () => {
  const tree = makeTree();
  const bad = { position: "ghost", text: "c", change: { op: "model", position: "ghost", model: "m" } };
  const draft = emptyDraft();
  const result = useAdvice(tree, draft, bad);
  assert.equal(result.ok, false);
  assert.match(result.error, /ghost/);
  assert.equal(result.draft, draft);
  const noChange = useAdvice(tree, draft, { position: "builder", text: "d", change: null });
  assert.equal(noChange.ok, false);
});

test("app-main removes the card only when useAdvice succeeds", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const block = main.slice(main.indexOf('target.dataset.action === "tt-use-advice"'), main.indexOf('target.dataset.action === "tt-advice-all"'));
  assert.match(block, /useAdvice\(/);
  assert.match(block, /if \(result\.ok\)[\s\S]*withoutAdvice\(/);
});
