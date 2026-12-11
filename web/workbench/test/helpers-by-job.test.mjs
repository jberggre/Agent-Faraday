import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  movedOrder,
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

test("cells draw on with a place, off, and can't with the server's reason", () => {
  const html = renderHelpersByJob({ grid });
  assert.match(html, /aria-pressed="true"[^>]*>1st</);
  assert.match(html, />2nd</);
  assert.match(html, /on, but can&#39;t: can&#39;t review yet: it can edit files|on, but can't: can't review yet: it can edit files/);
  assert.match(html, /class="fa-hj-cell is-cant"/);
  assert.match(html, /never run here/);
  assert.match(html, /last worked 2026-12-09/);
  assert.match(html, /Use Faraday's default|Use Faraday&#39;s default/);
});

test("names, reasons and warnings are escaped", () => {
  const html = renderHelpersByJob({ grid });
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
