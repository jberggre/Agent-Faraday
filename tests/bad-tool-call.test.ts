import test from "node:test";
import assert from "node:assert/strict";
import { scriptedRun } from "./helpers/scriptedRun.ts";

const BAD = "invalid arguments in call to tool \"fs_write\": invalid character 'i' after object key:value pair\nrepair failed to produce valid JSON arguments";

test("a tool call the engine cannot read is asked for again, and the run goes on", async (t) => {
  const { run } = await scriptedRun(t);
  const { result, requests } = await run([{ error: BAD }, { error: BAD }, { text: "Done: nothing needed changing." }], { mode: "ask" });
  assert.equal(result.status, "done");
  assert.equal(requests.length, 3);
  assert.match(requests[1]!.messages.at(-1)?.content ?? "", /could not be read/);
  assert.equal(requests[2]!.messages.filter((m) => /could not be read/.test(m.content ?? "")).length, 1, "the note is not piled up");
});

test("after two more tries the run stops in plain words, without talk of the Demo model", async (t) => {
  const { run } = await scriptedRun(t);
  const { result, requests } = await run([{ error: BAD }], { mode: "ask" });
  assert.equal(result.status, "failed");
  assert.equal(requests.length, 3);
  assert.match(result.error ?? "", /could not fix.*Try again/s);
  assert.doesNotMatch(result.error ?? "", /Demo|FARADAY/);
});

test("other server errors are not retried, and the message leaves out the Demo model", async (t) => {
  const { run } = await scriptedRun(t);
  const { result, requests } = await run([{ error: "out of memory" }], { mode: "ask" });
  assert.equal(requests.length, 1);
  assert.match(result.error ?? "", /out of memory/);
  assert.doesNotMatch(result.error ?? "", /Demo|FARADAY/);
});
