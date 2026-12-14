import test from "node:test";
import assert from "node:assert/strict";

import { applyRunEvent, pendingQuestion, renderBuildPanel } from "../app-chat.js";

const turn = (extra = {}) => ({ id: "run-1", runId: "run-1", prompt: "Build", status: "running", text: "", steps: [], files: [], approvals: [], ...extra });
const panel = (extra = {}) => renderBuildPanel({ project: { name: "Site", path: "/w" }, turns: [], ...extra });
const asked = { id: "q1", run_id: "run-1", kind: "question", tool: "ask_owner", target: "Which colour?", status: "pending", arguments: { choices: ["red", "<b>blue</b>"] } };

test("a question shows its choices as buttons and never an Allow button", () => {
  const html = panel({ turns: [turn({ approvals: [asked] })], busy: true, listening: true });
  assert.match(html, /Which colour\?/);
  assert.match(html, /data-action="build-answer"[^>]*data-answer="red"/);
  assert.doesNotMatch(html, /data-action="build-approve"/);
  assert.match(html, /data-action="build-skip"/);
  assert.doesNotMatch(html, /<b>blue<\/b>/);
});

test("while a question waits the composer answers it", () => {
  const html = panel({ turns: [turn({ approvals: [asked] })], busy: true, listening: true });
  assert.match(html, /placeholder="Answer in your own words"/);
  assert.match(html, />Answer<\/button>/);
  assert.doesNotMatch(html, /<textarea[^>]* disabled/);
});

test("while a run works the composer adds a note instead of locking", () => {
  const html = panel({ turns: [turn()], busy: true, listening: true });
  assert.match(html, /placeholder="Add a note while Faraday works"/);
  assert.match(html, />Send note<\/button>/);
  assert.match(html, /data-action="build-stop"/);
  assert.doesNotMatch(html, /<textarea[^>]* disabled/);
});

test("the composer stays locked until the run has started", () => {
  assert.match(panel({ busy: true }), /<textarea[^>]* disabled/);
});

test("only a pending question counts", () => {
  assert.equal(pendingQuestion([turn({ approvals: [asked] })])?.id, "q1");
  assert.equal(pendingQuestion([turn({ approvals: [{ ...asked, status: "answered" }] })]), null);
  assert.equal(pendingQuestion([turn({ approvals: [{ ...asked, kind: "write" }] })]), null);
  assert.equal(pendingQuestion([turn({ status: "failed", approvals: [asked] })]), null);
});

test("an answered question says what was answered and the run goes on", () => {
  const before = [turn({ status: "awaiting_approval", approvals: [asked] })];
  const after = applyRunEvent(before, { id: 9, kind: "run.approval", run_id: "run-1", data: { approval_id: "q1", status: "answered", answer: "blue" } });
  assert.equal(after[0].status, "running");
  assert.match(panel({ turns: after }), /You answered: blue/);
});

test("a declined question is not left waiting", () => {
  const before = [turn({ status: "awaiting_approval", approvals: [asked] })];
  const after = applyRunEvent(before, { id: 9, kind: "run.approval", run_id: "run-1", data: { approval_id: "q1", status: "expired" } });
  assert.equal(after[0].status, "running");
});

test("a note the owner added is shown with the turn", () => {
  const after = applyRunEvent([turn()], { id: 3, kind: "run.steer", run_id: "run-1", data: { text: "use <i>metric</i>" } });
  const html = panel({ turns: after });
  assert.match(html, /use &lt;i&gt;metric&lt;\/i&gt;/);
});

test("a missing model and a refused folder say what to do", async () => {
  const { friendlyRunError } = await import("../app-chat.js");
  assert.match(friendlyRunError("no model is configured for agent 'builder'"), /Start Ollama/);
  assert.match(friendlyRunError("workspace is outside the configured roots"), /Settings → Safety → Workspaces/);
});
