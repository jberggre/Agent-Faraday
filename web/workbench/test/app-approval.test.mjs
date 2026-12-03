import test from "node:test";
import assert from "node:assert/strict";
import { renderApprovalCard } from "../app-chat.js";

const card = (extra) => renderApprovalCard({ id: "ap", run_id: "r", kind: "delegate", status: "pending", target: "copilot", ...extra });

test("the owner sees all of what leaves, as text", () => {
  const html = card({ diff: "write a reply\n<BEGIN OWNER SKILL DATA: x>\nbody\n<script>1</script>", reason: "sends your prompt", network: true });
  assert.match(html, /OWNER SKILL DATA: x/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /Uses the network/);
  assert.match(html, /sends your prompt/);
});

test("an approval loaded from a saved run shows the same", () => {
  assert.match(card({ preview: { diff: "+ new line", command: ["rm", "-r", "x"] } }), /\+ new line/);
  assert.match(card({ preview: { command: ["rm", "-r", "x"] } }), /rm -r x/);
});

test("no sandbox is said, and a decided card is short", () => {
  assert.match(card({ kind: "shell", sandbox: "off" }), /No sandbox/);
  assert.doesNotMatch(card({ status: "approved", diff: "long text" }), /long text/);
});

test("a card for a run that waits for the owner says so, for a question too", () => {
  const note = "Faraday is paused here and has let go of the graphics card. It does nothing until you answer, and will wait up to 4 hours.";
  assert.match(card({ kind: "write", tool: "fs_write", waiting: true, waiting_note: note }), /paused here and has let go of the graphics card/);
  assert.match(card({ kind: "question", target: "Which colour?", waiting_note: note }), /will wait up to 4 hours/);
  assert.doesNotMatch(card({ kind: "write", tool: "fs_write" }), /paused here/);
});

test("an approval card never offers to allow the rest of the run", () => {
  for (const kind of ["write", "shell", "network", "delegate"]) {
    const html = card({ kind, tool: "x" });
    assert.doesNotMatch(html, /data-for-run|this run/);
  }
  assert.match(card({ kind: "write", tool: "fs_write", status: "approved", auto: true }), /in the plan you approved/);
});

test("a change the owner approved with the plan says so", () => {
  assert.match(card({ kind: "write", status: "approved", auto: true }), /in the plan you approved/);
  assert.doesNotMatch(card({ kind: "write", status: "approved" }), /in the plan you approved/);
});

test("an approval that ran out still shows what was proposed", () => {
  const html = card({ kind: "write", tool: "fs_write", status: "expired", proposed: { diff: "+ <h1>my page</h1>" } });
  assert.match(html, /What Faraday was about to do/);
  assert.match(html, /&lt;h1&gt;my page/);
  assert.match(card({ kind: "write", status: "expired", proposed: { arguments: { content: "whole page" } } }), /whole page/);
  assert.doesNotMatch(card({ kind: "write", status: "approved", proposed: { diff: "x" } }), /About to do|about to do/);
  assert.doesNotMatch(card({ kind: "write", status: "expired" }), /about to do/);
});
