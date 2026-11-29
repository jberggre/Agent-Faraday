import test from "node:test";
import assert from "node:assert/strict";

import { revertTurnFlow } from "../components/revert.js";
import { renderBuildPanel } from "../app-chat.js";

function fakeApi({ preview, results }) {
  const calls = [];
  return {
    calls,
    async get(path) { calls.push(["get", path]); return preview; },
    async post(path, body) { calls.push(["post", path, body]); return results.shift(); },
  };
}

test("nothing is written unless the owner confirms", async () => {
  const api = fakeApi({ preview: { can_revert: true, files: ["a.txt"] }, results: [] });
  const out = await revertTurnFlow({ api, runId: "run-1", confirm: () => false });
  assert.deepEqual(out, { message: "", reverted: false });
  assert.equal(api.calls.filter((c) => c[0] === "post").length, 0);
});

test("a clean revert reports the files and marks the turn reverted", async () => {
  const api = fakeApi({ preview: { can_revert: true, files: ["a.txt", "b.txt"] }, results: [{ restored: ["a.txt", "b.txt"], refused: [] }] });
  const out = await revertTurnFlow({ api, runId: "run-1", confirm: () => true });
  assert.equal(out.message, "Reverted 2 files.");
  assert.equal(out.reverted, true);
  assert.deepEqual(api.calls[1], ["post", "/workbench/runs/run-1/rollback", {}]);
});

test("a file changed since the turn is only overwritten after a second yes", async () => {
  const refused = { restored: [], refused: [{ path: "a.txt", reason: "modified since the run" }] };
  const declined = fakeApi({ preview: { can_revert: true, files: ["a.txt"] }, results: [refused] });
  let asked = 0;
  const first = await revertTurnFlow({ api: declined, runId: "r", confirm: () => (++asked === 1) });
  assert.equal(first.reverted, false);
  assert.equal(declined.calls.filter((c) => c[0] === "post").length, 1);

  const accepted = fakeApi({ preview: { can_revert: true, files: ["a.txt"] }, results: [refused, { restored: ["a.txt"], refused: [] }] });
  const second = await revertTurnFlow({ api: accepted, runId: "r", confirm: () => true });
  assert.equal(second.reverted, true);
  assert.deepEqual(accepted.calls[2], ["post", "/workbench/runs/r/rollback", { force: true }]);
});

test("nothing to revert and server errors are reported, not thrown", async () => {
  const none = await revertTurnFlow({ api: fakeApi({ preview: { can_revert: false, files: [] }, results: [] }), runId: "r", confirm: () => true });
  assert.match(none.message, /nothing left to revert/);
  const broken = { get: async () => { throw new Error("boom"); }, post: async () => ({}) };
  const out = await revertTurnFlow({ api: broken, runId: "r", confirm: () => true, describe: (e) => e.message });
  assert.equal(out.message, "Could not revert: boom");
});

test("only a finished turn that changed files shows the revert button", () => {
  const turn = (extra) => ({ id: "run-1", runId: "run-1", prompt: "p", text: "t", ...extra });
  const html = (t) => renderBuildPanel({ projectPath: "/p", turns: [t] });
  assert.match(html(turn({ status: "done", files: ["a.txt"] })), /data-action="revert-turn"/);
  assert.doesNotMatch(html(turn({ status: "done", files: [] })), /revert-turn/);
  assert.doesNotMatch(html(turn({ status: "running", files: ["a.txt"] })), /revert-turn/);
  assert.doesNotMatch(html(turn({ status: "done", files: ["a.txt"], reverted: true })), /revert-turn/);
});
