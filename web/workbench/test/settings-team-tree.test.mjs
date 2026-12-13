import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderSettingsModal } from "../components/settings-modal.js";
import { renderMiniTeamTree } from "../views/team-tree.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

const tree = {
  root: "owner",
  positions: [
    { id: "architect", name: "Lead Architect", model: "m", reports_to: "owner", reports: ["builder", "sentinel"], hands_to: [] },
    { id: "builder", name: "Senior Builder", model: "m", reports_to: "architect", reports: [], hands_to: [] },
    { id: "sentinel", name: "Cluster Health Sentinel", model: "none", reports_to: "architect", reports: [], hands_to: [], managed_by: "workers" },
  ],
  routes: {},
  helpers: [],
};
const roster = {
  agents: [
    { name: "architect", display_name: "Lead Architect", kind: "model", status: "ready", model: "m", mandate: "Plans.", tasks: [], skills: [] },
    { name: "builder", display_name: "Senior Builder", kind: "model", status: "ready", model: "m", mandate: "Builds.", tasks: [], skills: [] },
  ],
  lint: [],
};

test("the mini tree has initial nodes joined by hierarchy, owner at the top", () => {
  const html = renderMiniTeamTree({ tree });
  assert.match(html, /class="fa-mini-tree"/);
  assert.match(html, /fa-mini-owner[\s\S]*?>OW</);
  // architect sits inside the owner's children, builder inside the architect's
  const owner = html.indexOf("fa-mini-owner");
  const architect = html.indexOf('data-position="architect"');
  const builder = html.indexOf('data-position="builder"');
  assert.ok(owner < architect && architect < builder);
  assert.match(html, /<ul class="fa-mini-children">[\s\S]*data-position="architect"[\s\S]*<ul class="fa-mini-children">[\s\S]*data-position="builder"/);
  assert.match(html, />LA</);
  assert.match(html, /Senior Builder/);
});

test("a worker-managed node shows the info badge", () => {
  const html = renderMiniTeamTree({ tree });
  assert.equal((html.match(/fa-mini-managed/g) || []).length, 1);
});

test("Settings Team shows a concise Team Summary card and Open Team Editor button instead of the duplicate tree/editor", () => {
  const html = renderSettingsModal({ settingsTab: "team", roster, teamTree: tree });
  assert.match(html, /Team Summary/);
  assert.match(html, /2 helpers configured/);
  assert.match(html, /All roles ready/);
  assert.match(html, /data-action="dashboard-section" data-section="team"/);
  assert.match(html, /Open Team Editor/);
  assert.doesNotMatch(html, /fa-mini-tree/);
  assert.doesNotMatch(html, /fa-team-grid/);
  assert.doesNotMatch(html, /data-roster-model/);
});

test("Settings Team reflects helper counts and status from teamTree when helpers are present", () => {
  const treeWithHelpers = {
    ...tree,
    helpers: [
      { name: "claude", state: "ready" },
      { name: "copilot", state: "resting" },
    ],
  };
  const html = renderSettingsModal({ settingsTab: "team", teamTree: treeWithHelpers });
  assert.match(html, /2 helpers configured across 3 roles/);
  assert.match(html, /1 of 2 helpers ready/);
});

test("the app loads the team tree when opening Settings Team and routes to Dashboard Team", () => {
  const main = read("app-main.js");
  assert.match(main, /state\.settingsTab === "team"[^\n]*loadTeam\(\)/);
  assert.match(main, /target\.dataset\.action === "dashboard-section"/);
});
