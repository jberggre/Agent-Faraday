import test from "node:test";
import assert from "node:assert/strict";

import { renderTeamTree, renderMiniTeamTree } from "../views/team-tree.js";
import { applyChange, draftedTree, emptyDraft } from "../team-draft.js";

// The tree as faraday_ops.workbench.team_tree.build() serves it: the front desk
// is shown under the owner, while its reports_to (who gets the requests it
// cannot place) stays the Lead Architect.
function makeTree() {
  return {
    root: "owner",
    positions: [
      { id: "architect", name: "Lead Architect", model: "m", reports_to: "owner", shown_under: "owner", front_desk: false, reports: ["builder", "dispatcher"], chat: [], hands_to: [], tasks: ["design_review"], vision: false },
      { id: "builder", name: "Senior Builder", model: "m", reports_to: "architect", shown_under: "architect", front_desk: false, reports: [], chat: [], hands_to: [], tasks: ["verified_artifact"], vision: false },
      { id: "dispatcher", name: "Front Desk", model: "m", reports_to: "architect", shown_under: "owner", front_desk: true, reports: ["sentinel"], chat: [], hands_to: [], tasks: ["route_request"], vision: false },
      { id: "sentinel", name: "Cluster Health Sentinel", model: "none", reports_to: "dispatcher", shown_under: "dispatcher", front_desk: false, reports: [], chat: [], hands_to: [], tasks: [], vision: false, managed_by: "workers" },
    ],
    routes: {},
    helpers: [],
  };
}

// The ids of the cards in the first <ul> under the owner card, in order.
function topLevelIds(html) {
  const afterOwner = html.split('class="fa-team-card fa-team-owner')[1];
  const ids = [];
  let depth = 0;
  for (const m of afterOwner.matchAll(/<ul class="fa-team-children">|<\/ul>|data-position="([^"]+)"/g)) {
    if (m[0].startsWith("<ul")) depth += 1;
    else if (m[0] === "</ul>") depth -= 1;
    else if (depth === 1 && !ids.includes(m[1])) ids.push(m[1]);
  }
  return ids;
}

test("the Team page shows the front desk first, directly under the owner", () => {
  const html = renderTeamTree({ tree: makeTree() });
  assert.deepEqual(topLevelIds(html), ["dispatcher", "architect"]);
});

test("the front desk keeps the seats that report to it under it", () => {
  const html = renderTeamTree({ tree: makeTree() });
  const desk = html.indexOf('data-position="dispatcher"');
  const sentinel = html.indexOf('data-position="sentinel"');
  const architect = html.indexOf('data-position="architect"');
  assert.ok(desk < sentinel && sentinel < architect);
});

test("the front desk card says it routes requests", () => {
  const html = renderTeamTree({ tree: makeTree() });
  assert.match(html, /data-position="dispatcher"[^>]*title="Your front desk: it sends each request to the right seat"/);
});

test("the front desk panel says where its stuck requests go, not Reports to", () => {
  const html = renderTeamTree({ tree: makeTree(), selected: "dispatcher" });
  assert.match(html, /Requests it can't place go to/);
  assert.doesNotMatch(html, /<label>Reports to<br>/);
  // Its line still points at the Lead Architect.
  assert.match(html, /<option value="architect" selected>/);
});

test("other panels still say Reports to", () => {
  const html = renderTeamTree({ tree: makeTree(), selected: "builder" });
  assert.match(html, /<label>Reports to<br>/);
});

test("the mini tree in Settings also puts the front desk first under the owner", () => {
  const html = renderMiniTeamTree({ tree: makeTree() });
  const desk = html.indexOf('data-position="dispatcher"');
  const architect = html.indexOf('data-position="architect"');
  assert.ok(desk !== -1 && desk < architect);
  // The sentinel stays nested under the front desk.
  assert.ok(html.indexOf('data-position="sentinel"') > desk);
  assert.ok(html.indexOf('data-position="sentinel"') < architect);
});

test("a tree from an older server, with no shown_under, draws as before", () => {
  const tree = makeTree();
  for (const p of tree.positions) {
    delete p.shown_under;
    delete p.front_desk;
  }
  const html = renderTeamTree({ tree });
  assert.deepEqual(topLevelIds(html), ["architect"]);
});

test("changing where the front desk's stuck requests go keeps it under the owner", () => {
  const draft = applyChange(emptyDraft(), { op: "reports_to", position: "dispatcher", to: "owner" });
  const out = draftedTree(makeTree(), draft);
  const desk = out.positions.find((p) => p.id === "dispatcher");
  assert.equal(desk.reports_to, "owner");
  assert.equal(desk.shown_under, "owner");
});

test("moving any other seat moves where it is drawn too", () => {
  const draft = applyChange(emptyDraft(), { op: "reports_to", position: "builder", to: "dispatcher" });
  const out = draftedTree(makeTree(), draft);
  const builder = out.positions.find((p) => p.id === "builder");
  assert.equal(builder.reports_to, "dispatcher");
  assert.equal(builder.shown_under, "dispatcher");
});

test("a new seat is drawn under the seat it reports to", () => {
  const draft = applyChange(emptyDraft(), { op: "add_position", id: "scribe", name: "Scribe", reports_to: "architect", model: null, mandate: "", task_id: "t", task_text: "do" });
  const out = draftedTree(makeTree(), draft);
  assert.equal(out.positions.find((p) => p.id === "scribe").shown_under, "architect");
});
