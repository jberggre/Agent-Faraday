import test from "node:test";
import assert from "node:assert/strict";

import { openReview, renderReviewPanel } from "../components/review.js";
import { renderBuildPanel } from "../app-chat.js";
import { renderShell, shellProps } from "../app-shell.js";

const found = {
  runId: "r", ending: "It finished.", model: "m", steps: 3, seconds: 9, notes: ["It did <b> twice"], advice: ["Say more"],
  changed: ["a.txt"], asked: [{ what: "x", answer: "refused" }],
  timeline: [{ at: 1, what: "Read <a>", ok: true, times: 3 }, { at: null, what: "Ran x", ok: false, times: 1 }],
};

test("the panel shows every part and escapes it", () => {
  const html = renderReviewPanel(found);
  for (const part of ["It finished.", "m, 3 steps, 9 s.", "&lt;b&gt;", "Say more", "a.txt", "x: refused", "Read &lt;a&gt; ×3", "is-bad"]) {
    assert.ok(html.includes(part), part);
  }
  assert.doesNotMatch(html, /<b>/);
});

test("nothing, damaged and waiting are all readable", () => {
  assert.equal(renderReviewPanel(null), "");
  assert.match(renderReviewPanel({ runId: "r", notes: "x", timeline: [null] }), /What happened/);
  assert.match(renderReviewPanel({ runId: "r", message: "Looking…" }), /Looking/);
});

test("only a finished turn has the button", () => {
  const html = (status) => renderBuildPanel({ project: { path: "/w" }, turns: [{ runId: "r\"1", status, prompt: "p" }] });
  for (const status of ["done", "failed", "cancelled"]) assert.match(html(status), /data-action="review-open" data-run-id="r&quot;1"/);
  assert.doesNotMatch(html("running"), /review-open/);
});

test("opening reads one route and says why when it cannot", async () => {
  const calls = [];
  const ok = await openReview({ api: { get: async (path) => (calls.push(path), { ending: "x" }) }, runId: "a/b" });
  assert.deepEqual([calls, ok.ending, ok.runId], [["/workbench/runs/a%2Fb/review"], "x", "a/b"]);
  const bad = await openReview({ api: { get: async () => { throw new Error("gone"); } }, runId: "r", describe: (e) => e.message });
  assert.equal(bad.message, "Could not read it: gone");
});

test("it is on its own project's page only", () => {
  const state = { route: { tab: "build", project: "/w" }, projects: [{ path: "/w", name: "w" }], activeReview: { ...found, project: "/w" } };
  assert.match(renderShell(shellProps(state)), /fa-app-review/);
  assert.doesNotMatch(renderShell(shellProps({ ...state, activeReview: { ...found, project: "/b" } })), /fa-app-review/);
});
