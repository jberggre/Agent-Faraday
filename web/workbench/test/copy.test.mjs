import test from "node:test";
import assert from "node:assert/strict";

import { bringCopy, dropCopy, openCopy, renderCopyButton, renderCopyPanel, renderTreeChoice, reviewCopy } from "../components/copy.js";
import { applyRunEvent, buildRunRequest, renderApprovalCard, turnFromRun } from "../app-chat.js";
import { renderShell, shellProps } from "../app-shell.js";

function fakeApi(answers) {
  const calls = [];
  const answer = async (...call) => {
    calls.push(call);
    const next = answers.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  return { calls, get: (path) => answer("get", path), post: (path, body) => answer("post", path, body) };
}

test("a request says the App can ask, unless the owner has chosen", () => {
  assert.equal(buildRunRequest({ prompt: "p", workspace: "/w" }).worktree, "ask");
  assert.equal(buildRunRequest({ prompt: "p", workspace: "/w", worktree: "commit" }).worktree, "commit");
  assert.equal(buildRunRequest({ prompt: "p", workspace: "/w", worktree: "off" }).worktree, "off");
  assert.equal(buildRunRequest({ prompt: "p", workspace: "/w", worktree: "../x" }).worktree, "ask");
});

test("a turn remembers its copy from the event and from the stored run", () => {
  const [turn] = applyRunEvent([], { kind: "run.started", run_id: "r", data: { run_id: "r", worktree: "/w/.worktrees/c", worktree_note: "" } });
  assert.equal(turn.worktree, "/w/.worktrees/c");
  assert.equal(turnFromRun({ run: { id: "r", status: "succeeded", worktree: "/w/.worktrees/c" }, events: [] }).worktree, "/w/.worktrees/c");
  assert.equal(turnFromRun({ run: { id: "r", status: "succeeded" }, events: [] }).worktree, "");
});

test("a turn that could not have a copy says why", () => {
  const [turn] = applyRunEvent([], { kind: "run.started", run_id: "r", data: { run_id: "r", worktree: "", worktree_note: "working in the project folder itself: this project uses submodules" } });
  assert.ok(turn.notices.some((text) => text.includes("submodules")));
});

test("the button is only there for the latest turn, with a copy, when nothing runs", () => {
  const turn = { runId: "r<1>", worktree: "/w/c" };
  assert.match(renderCopyButton([turn]), /data-run-id="r&lt;1&gt;"/);
  assert.equal(renderCopyButton([turn], true), "");
  assert.equal(renderCopyButton([{ runId: "r" }]), "");
  assert.equal(renderCopyButton([turn, { runId: "later" }]), "");
  assert.equal(renderCopyButton(null), "");
});

test("opening reads and writes nothing", async () => {
  const api = fakeApi([{ files: ["a.txt"], diff: "+x", digest: "d" }]);
  const copy = await openCopy({ api, runId: "run/1" });
  assert.deepEqual(api.calls, [["get", "/workbench/runs/run%2F1/copy"]]);
  assert.deepEqual([copy.files, copy.digest, copy.loaded], [["a.txt"], "d", true]);
});

test("bringing sends exactly what was shown, then shows what is left", async () => {
  const api = fakeApi([{ files: ["a.txt"] }, { files: [], diff: "", digest: "e" }]);
  const next = await bringCopy({ api, copy: { runId: "r", digest: "d", files: ["a.txt"] } });
  assert.deepEqual(api.calls[0], ["post", "/workbench/runs/r/copy/bring", { digest: "d" }]);
  assert.match(next.message, /Brought 1 file into your project\. Nothing was committed\./);
  assert.deepEqual(next.files, []);
});

test("a refused bring gives the reason and reads the work again", async () => {
  const api = fakeApi([new Error("you have uncommitted edits in a.txt"), { files: ["a.txt"], diff: "+y", digest: "new" }]);
  const next = await bringCopy({ api, copy: { runId: "r", digest: "old", files: ["a.txt"] }, describe: (e) => e.message });
  assert.equal(next.message, "Nothing was changed: you have uncommitted edits in a.txt");
  assert.equal(next.digest, "new");
});

test("a lost answer is not reported as nothing changed when the project now has the work", async () => {
  const api = fakeApi([Object.assign(new Error("timed out"), { name: "AbortError" }), { files: [], diff: "", digest: "e" }]);
  const next = await bringCopy({ api, copy: { runId: "r", digest: "d", files: ["a.txt"] }, describe: (e) => e.message });
  assert.doesNotMatch(next.message, /Nothing was changed/);
});

test("removing asks first and keeps the branch", async () => {
  const none = fakeApi([]);
  const copy = { runId: "r", loaded: true, files: [] };
  assert.equal(await dropCopy({ api: none, copy, confirm: () => false }), copy);
  assert.equal(none.calls.length, 0);
  const api = fakeApi([{ branch: "faraday/conv-x" }]);
  const next = await dropCopy({ api, copy, confirm: () => true });
  assert.match(next.message, /faraday\/conv-x is kept/);
});

test("the panel offers removal only when nothing would be left behind", () => {
  const waiting = renderCopyPanel({ runId: "r", loaded: true, files: ["a<b>.txt"], diff: "+<script>" });
  assert.match(waiting, /copy-bring/);
  assert.doesNotMatch(waiting, /copy-drop/);
  assert.doesNotMatch(waiting, /<script>|a<b>/);
  const clean = renderCopyPanel({ runId: "r", loaded: true, files: [] });
  assert.match(clean, /copy-drop/);
  assert.doesNotMatch(clean, /copy-bring/);
  const failed = renderCopyPanel({ runId: "r", loaded: false, files: [], message: "no" });
  assert.doesNotMatch(failed, /copy-drop|copy-bring/);
  assert.equal(renderCopyPanel(null), "");
  assert.match(renderCopyPanel({ runId: "r", loaded: true, files: ["a"], busy: true }), /copy-bring"[^>]*disabled/);
});

test("the choice card names the reason and offers both places and neither", () => {
  const html = renderTreeChoice({ message: "this project has 2 uncommitted changes, which a copy would leave out" });
  for (const choice of ["off", "commit", ""]) assert.match(html, new RegExp(`data-choice="${choice}"`));
  assert.match(html, /2 uncommitted changes/);
  assert.equal(renderTreeChoice(null), "");
});

test("the project page shows the button, the panel and the choice", () => {
  const props = {
    route: { tab: "build", project: "/w" }, projects: [{ path: "/w", name: "w" }],
    turns: [{ runId: "r", worktree: "/w/c", status: "done", prompt: "p" }],
    activeCopy: { runId: "r", loaded: true, files: ["a.txt"], diff: "+x" },
    treeChoice: { message: "this project has 1 uncommitted change" },
  };
  const html = renderShell(props);
  for (const part of ["copy-open", "copy-bring", "tree-choice"]) assert.ok(html.includes(part), part);
});

test("another project's copy or choice is never shown", () => {
  const state = { route: { tab: "build", project: "/b" }, activeCopy: { project: "/a" }, treeChoice: { project: "/a" } };
  assert.equal(shellProps(state).activeCopy, null);
  assert.equal(shellProps(state).treeChoice, null);
  assert.ok(shellProps({ ...state, activeCopy: { project: "/b" } }).activeCopy);
});

test("guarded copy hides changes until cloud review approves", async () => {
  const hiddenHtml = renderCopyPanel({
    runId: "r",
    loaded: true,
    withheld: true,
    files: [],
    review: { guarded: true, approved: false },
  });
  assert.match(hiddenHtml, /copy-review/);
  assert.doesNotMatch(hiddenHtml, /copy-bring/);
  assert.match(hiddenHtml, /guarded/i);

  const api = fakeApi([
    { approved: true, provider: "copilot-review" },
    { files: ["a.txt"], diff: "+ok", digest: "d", withheld: false, review: { guarded: true, approved: true, provider: "copilot-review" } },
  ]);
  const next = await reviewCopy({ api, copy: { runId: "r" } });
  assert.deepEqual(api.calls[0], ["post", "/workbench/runs/r/copy/review", {}]);
  assert.equal(next.withheld, false);
  assert.deepEqual(next.files, ["a.txt"]);
  assert.match(next.message, /copilot-review/);
});

const event = (kind, data) => ({ kind, run_id: "r", data: { run_id: "r", ...data } });
const run = (...events) => events.reduce(applyRunEvent, [])[0];

test("what the finished report adds is shown even when the answer was streamed", () => {
  const turn = run(event("run.started", {}), event("run.delta", { text: "done" }), event("run.done", { text: "done\n\n1 changed file is in this conversation's own copy" }));
  assert.match(turn.text, /own copy/);
});

test("a streamed answer longer than a cut report is kept whole", () => {
  const long = "x".repeat(13000);
  assert.equal(run(event("run.started", {}), event("run.delta", { text: long }), event("run.done", { text: long.slice(0, 12000) })).text.length, 13000);
});

test("a run that ends with no report keeps what was streamed", () => {
  assert.equal(run(event("run.started", {}), event("run.delta", { text: "half" }), event("run.cancelled", { text: "" })).text, "half");
});

test("asking to commit does not read as asking to change a file", () => {
  const html = renderApprovalCard({ id: "a", tool: "git_commit", kind: "write", target: "calc.py", status: "pending" }, "r");
  assert.match(html, /wants to commit calc\.py/);
});

test("every button the click handler acts on is one it listens for", async () => {
  const { readFileSync } = await import("node:fs");
  const source = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const start = source.indexOf('root?.addEventListener("click"');
  const body = source.slice(start, source.indexOf("\nroot?.addEventListener(", start + 10));
  const selector = body.split("\n")[1];
  const acted = [...body.matchAll(/dataset\.action === "([a-z-]+)"/g)].map((match) => match[1]);
  assert.ok(acted.length > 20);
  assert.deepEqual(acted.filter((name) => !selector.includes(`[data-action="${name}"]`)), []);
});
