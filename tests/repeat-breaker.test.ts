import assert from "node:assert/strict";
import test from "node:test";
import { createRepeatBreaker } from "../packages/kernel/src/repeatBreaker.ts";

const call = (name: string, args: string, result: string) => ({ name, args, result });

test("the third identical call in a row asks for a different tool", () => {
  const b = createRepeatBreaker();
  assert.deepEqual(b.observe(call("run_check", "{}", "fail")), { action: "continue" });
  assert.deepEqual(b.observe(call("run_check", "{}", "fail")), { action: "continue" });
  const third = b.observe(call("run_check", "{}", "fail"));
  assert.equal(third.action, "switch_tool");
  assert.equal(third.action === "switch_tool" && third.count, 3);
  assert.equal(third.action === "switch_tool" && third.changed, false);
  assert.match(third.action === "switch_tool" ? third.message : "", /run_check/);
  assert.match(third.action === "switch_tool" ? third.message : "", /different tool|different arguments/i);
});

test("a different tool or different arguments in between starts the count again", () => {
  const b = createRepeatBreaker();
  b.observe(call("fs_read", '{"path":"a"}', "x"));
  b.observe(call("fs_read", '{"path":"a"}', "x"));
  assert.deepEqual(b.observe(call("fs_read", '{"path":"b"}', "x")), { action: "continue" });
  b.observe(call("fs_read", '{"path":"b"}', "x"));
  assert.deepEqual(b.observe(call("fs_search", '{"q":"b"}', "x")), { action: "continue" });
  assert.deepEqual(b.observe(call("fs_read", '{"path":"b"}', "x")), { action: "continue" });
});

test("when the same call keeps returning something different the message says the result changed", () => {
  const b = createRepeatBreaker();
  b.observe(call("run_check", "{}", "3 errors"));
  b.observe(call("run_check", "{}", "2 errors"));
  const third = b.observe(call("run_check", "{}", "1 error"));
  assert.equal(third.action === "switch_tool" && third.changed, true);
  assert.match(third.action === "switch_tool" ? third.message : "", /changed/i);
});

test("it keeps asking while the same call goes on, with a growing count, until something else happens", () => {
  const b = createRepeatBreaker();
  for (let i = 0; i < 3; i++) b.observe(call("t", "{}", "r"));
  const fourth = b.observe(call("t", "{}", "r"));
  assert.equal(fourth.action === "switch_tool" && fourth.count, 4);
  assert.deepEqual(b.observe(call("other", "{}", "r")), { action: "continue" });
  assert.deepEqual(b.observe(call("t", "{}", "r")), { action: "continue" });
});

test("the limit can be changed, and reset forgets the history", () => {
  const b = createRepeatBreaker({ limit: 2 });
  b.observe(call("t", "{}", "r"));
  assert.equal(b.observe(call("t", "{}", "r")).action, "switch_tool");
  b.reset();
  assert.deepEqual(b.observe(call("t", "{}", "r")), { action: "continue" });
});

test("arguments that differ only inside a nested value count as different calls", () => {
  const b = createRepeatBreaker();
  b.observe(call("t", '{"a":{"b":1}}', "r"));
  b.observe(call("t", '{"a":{"b":1}}', "r"));
  assert.deepEqual(b.observe(call("t", '{"a":{"b":2}}', "r")), { action: "continue" });
});
