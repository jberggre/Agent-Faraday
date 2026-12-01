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
