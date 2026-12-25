import test from "node:test";
import assert from "node:assert/strict";
import { argumentProblem } from "../packages/kernel/src/argumentCheck.ts";
import { scriptedRun } from "./helpers/scriptedRun.ts";

const schema = { type: "object", required: ["path", "content"], properties: { path: { type: "string" }, content: { type: "string" }, limit: { type: "number" }, allow: { type: "boolean" }, tags: { type: "array" } } };

test("a left-out argument is named, with what to send and in which order", () => {
  assert.equal(argumentProblem("fs_write", schema, { content: "x" }), "Not done: you left out path. Nothing was changed. Send fs_write again with path (string) first, then content (string).");
  assert.equal(argumentProblem("t", schema, { path: null }), "Not done: you left out path and content. Nothing was changed. Send t again with path (string) first, then content (string).");
});

test("a wrongly typed argument is named, and harmless differences pass", () => {
  assert.match(argumentProblem("t", schema, { path: 3, content: "x" }) ?? "", /^Not done: path must be of type string, not number\./);
  assert.match(argumentProblem("t", schema, { path: "a", content: "x", tags: "one" }) ?? "", /tags must be of type array/);
  assert.equal(argumentProblem("t", schema, { path: "a", content: "", limit: "12", allow: null, extra: 1 }), null);
  assert.equal(argumentProblem("t", { type: "object", properties: { v: { type: ["string", "null"] } } }, { v: 1 }), null);
  assert.equal(argumentProblem("t", {}, {}), null);
});

test("a write without a path is refused before the owner is asked", async (t) => {
  const { run } = await scriptedRun(t);
  const { result, asked, requests } = await run([{ calls: [{ name: "fs_write", arguments: { content: "hello" } }] }, { text: "I could not save it." }], { access: "ask", mode: "build" });
  assert.equal(asked.length, 0);
  assert.equal(result.status, "done");
  assert.match(requests[1]!.messages.findLast((m) => m.role === "tool")?.content ?? "", /you left out path\./);
});
