import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  cantGroups,
  jobSummary,
  movedOrder,
  pickedRole,
  renderHelpersByJob,
  renderTeamTabs,
  saveBody,
  toggledOrder,
  undoBody,
} from "../views/helpers-by-job.js";

const grid = {
  helpers: [
    { name: "claude", family: "anthropic", state: "ready", reason: "ready", last_ok: "", last_ok_words: "never run here", off_everywhere: false },
    { name: "qwen", family: "openrouter", state: "ready", reason: "ready", last_ok: "2026-12-09T10:00:00+00:00", last_ok_words: "2026-12-09", off_everywhere: false },
    { name: "<b>x</b>", family: "local", state: "ready", reason: "ready", last_ok: "", last_ok_words: "never run here", off_everywhere: false },
  ],
  roles: [
    {
      role: "review", label: "Reviews code", writes: false, custom: true, order: ["qwen", "claude"],
      cells: {
        qwen: { state: "on", place: 1, reason: "" },
        claude: { state: "on", place: 2, reason: "on, but can't: can't review yet: it can edit files" },
        "<b>x</b>": { state: "off", place: null, reason: "" },
      },
    },
    {
      role: "implement", label: "Builds features", writes: true, custom: false, order: ["claude"],
      cells: {
        claude: { state: "on", place: 1, reason: "" },
        qwen: { state: "cant", place: null, reason: "can't edit files" },
        "<b>x</b>": { state: "cant", place: null, reason: "can't edit files" },
      },
    },
  ],
  warnings: ["Reviews code: <gone> not configured, kept in routing.json and ignored"],
};

test("the picked job shows its helpers in order, the ones to add, and the ones that can't", () => {
  const html = renderHelpersByJob({ grid, job: "review" });
  assert.match(html, /data-action="hj-job" data-role="review" aria-current="true"/);
  assert.match(html, /data-action="hj-job" data-role="implement" aria-current="false"/);
  const order = html.slice(html.indexOf('<ol class="fa-hj-order">'), html.indexOf("</ol>"));
  assert.ok(order.indexOf(">qwen<") < order.indexOf(">claude<"), "qwen is tried first");
  assert.match(order, /On, but can&#39;t: can&#39;t review yet: it can edit files|On, but can't: can't review yet: it can edit files/);
  assert.match(order, /last worked 2026-12-09/);
  assert.match(renderHelpersByJob({ grid, job: "implement" }), /anthropic · never run here/);
  assert.match(html, /class="fa-hj-chip" data-action="hj-toggle" data-role="review" data-helper="&lt;b&gt;x&lt;\/b&gt;"/);
  assert.match(html, /Use Faraday's default|Use Faraday&#39;s default/);
});

test("a job nobody can take folds its helpers away, with each reason said once", () => {
  const html = renderHelpersByJob({ grid, job: "implement" });
  assert.match(html, /2 helpers can&#39;t do this job|2 helpers can't do this job/);
  assert.equal(html.match(/Can&#39;t edit files|Can't edit files/g).length, 1);
  assert.doesNotMatch(html, /fa-hj-chip/);
  assert.match(html, /<span class="fa-hj-source">Faraday&#39;s default<\/span>|<span class="fa-hj-source">Faraday's default<\/span>/);
});

test("the first job is shown until one is picked, and each job says who goes first", () => {
  assert.equal(pickedRole(grid, "").role, "review");
  assert.equal(pickedRole(grid, "nope").role, "review");
  assert.equal(pickedRole(grid, "implement").role, "implement");
  assert.equal(jobSummary(grid.roles[0]), "2 on, qwen first · your order");
  assert.equal(jobSummary({ order: [], custom: false }), "Nobody on");
  assert.deepEqual([...cantGroups(grid.roles[1], grid.helpers)], [["Can't edit files", ["qwen", "<b>x</b>"]]]);
});

test("a job switched off for everyone says Faraday won't hand it out", () => {
  const empty = { ...grid, roles: [{ ...grid.roles[0], order: [], cells: { qwen: { state: "off" }, claude: { state: "off" }, "<b>x</b>": { state: "off" } } }] };
  assert.match(renderHelpersByJob({ grid: empty }), /won&#39;t hand it out|won't hand it out/);
});

test("names, reasons and warnings are escaped", () => {
  const html = renderHelpersByJob({ grid }) + renderHelpersByJob({ grid, job: "implement" });
  assert.doesNotMatch(html, /<b>x<\/b>/);
  assert.doesNotMatch(html, /<gone>/);
  assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/);
});

test("a toggle adds a helper last or takes it off", () => {
  assert.deepEqual(toggledOrder(["qwen"], "claude"), ["qwen", "claude"]);
  assert.deepEqual(toggledOrder(["qwen", "claude"], "qwen"), ["claude"]);
});

test("a move swaps with the neighbour and stops at the ends", () => {
  assert.deepEqual(movedOrder(["a", "b", "c"], "b", -1), ["b", "a", "c"]);
  assert.deepEqual(movedOrder(["a", "b", "c"], "b", 1), ["a", "c", "b"]);
  assert.deepEqual(movedOrder(["a", "b"], "a", -1), ["a", "b"]);
});

test("presses build the right POST bodies", () => {
  assert.deepEqual(saveBody(grid, { action: "hj-toggle", role: "review", helper: "claude" }), { role: "review", helpers: ["qwen"] });
  assert.deepEqual(saveBody(grid, { action: "hj-toggle", role: "implement", helper: "qwen" }), { role: "implement", helpers: ["claude", "qwen"] });
  assert.deepEqual(saveBody(grid, { action: "hj-move", role: "review", helper: "claude", dir: -1 }), { role: "review", helpers: ["claude", "qwen"] });
  assert.equal(saveBody(grid, { action: "hj-move", role: "review", helper: "qwen", dir: -1 }), null);
  assert.deepEqual(saveBody(grid, { action: "hj-reset", role: "review" }), { role: "review", reset: true });
  assert.equal(saveBody(grid, { action: "hj-reset", role: "implement" }), null);
  assert.equal(saveBody(grid, { action: "hj-toggle", role: "juggling", helper: "qwen" }), null);
});

test("undo puts a job back the way it was", () => {
  assert.deepEqual(undoBody(grid, "review"), { role: "review", helpers: ["qwen", "claude"] });
  assert.deepEqual(undoBody(grid, "implement"), { role: "implement", reset: true });
});

test("the Team section has two tabs and the page states its limits", () => {
  assert.match(renderTeamTabs("jobs"), /data-hj-tab="jobs" aria-selected="true"/);
  assert.match(renderTeamTabs("other"), /data-hj-tab="positions" aria-selected="true"/);
  assert.match(renderHelpersByJob({ grid: null }), /Reading the helpers/);
  assert.match(renderHelpersByJob({ error: "no" }), /role="alert"/);
  assert.match(renderHelpersByJob({ grid, notice: "Saved.", undo: { role: "review", reset: true } }), /data-action="hj-undo"/);
  assert.match(renderHelpersByJob({ grid }), /still needs your approval/);
});

test("every hj-* action the page draws is handled by the App", () => {
  const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
  const main = read("app-main.js");
  assert.match(main, /\[data-action\^="hj-"\]/);
  const view = read("views/helpers-by-job.js");
  const drawn = new Set([...view.matchAll(/data-action="(hj-[a-z-]+)"/g)].map((m) => m[1]));
  for (const action of drawn) {
    assert.ok(action === "hj-tab" || action === "hj-undo" || main.includes(`"${action}"`) || view.includes(`action === "${action}"`), action);
  }
  assert.match(read("app-shell.js"), /renderHelpersByJob/);
});
