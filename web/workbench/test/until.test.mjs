import test from "node:test";
import assert from "node:assert/strict";

import { applyRunEvent, buildRunRequest, renderBuildPanel } from "../app-chat.js";
import { shellProps } from "../app-shell.js";

const event = (kind, data) => ({ kind, run_id: "r", data: { run_id: "r", ...data } });
const run = (...events) => events.reduce(applyRunEvent, []);

test("a request carries a check only when there is one", () => {
  assert.equal("until" in buildRunRequest({ prompt: "p", workspace: "/w", until: "  " }), false);
  assert.equal(buildRunRequest({ prompt: "p", workspace: "/w", until: " pytest -q " }).until, "pytest -q");
});

test("each check is a step that says how it went", () => {
  const turns = run(event("run.started", {}), event("run.check", { command: "pytest -q", ok: false }), event("run.check", { command: "pytest -q", ok: true }));
  const html = renderBuildPanel({ project: { path: "/w" }, turns });
  assert.match(html, /Checked: pytest -q did not pass/);
  assert.match(html, /Checked: pytest -q passed/);
});

test("the answer of a try that failed its check is not joined to the next one", () => {
  const [turn] = run(event("run.started", {}), event("run.delta", { text: "all good" }), event("run.check", { command: "c", ok: false }), event("run.delta", { text: "now" }));
  assert.equal(turn.text, "now");
});

test("the field is offered before a run, kept as typed, escaped, and not shown while one works", () => {
  const html = renderBuildPanel({ project: { path: "/w" }, until: 'a "b" <c>' });
  assert.match(html, /id="build-until"[^>]*value="a &quot;b&quot; &lt;c&gt;"/);
  assert.match(html, /fa-app-until" open/);
  assert.doesNotMatch(renderBuildPanel({ project: { path: "/w" }, busy: true }), /build-until/);
  assert.doesNotMatch(renderBuildPanel({ project: { path: "/w" } }), /fa-app-until" open/);
});

test("a check typed for one project is not sent for another", () => {
  const state = { route: { project: "/b" }, untilByProject: { "/a": "rm" } };
  assert.equal(shellProps(state).until, "");
});
