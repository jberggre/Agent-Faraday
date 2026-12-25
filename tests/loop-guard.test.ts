import test from "node:test";
import assert from "node:assert/strict";
import { capToolResult, createGuard, observeToolCall } from "../packages/kernel/src/loopGuard.ts";

const look = (i: number) => ({ name: "fs_search", argsKey: `{"query":"needle${i}"}` });

test("createGuard starts with every counter at zero", () => {
  const guard = createGuard();
  assert.equal(guard.explorationStreak, 0);
  assert.deepEqual(guard.recentLooks, []);
  assert.equal(guard.explorationNudges, 0);
  assert.equal(guard.verifyNudges, 0);
  assert.equal(guard.contextTrims, 0);
  assert.equal(guard.unverifiedEdit, false);
});

test("looks at the code: no nudge before the tenth, a nudge at ten, a stronger one at twenty, stop at thirty", () => {
  const guard = createGuard();
  for (let i = 1; i <= 9; i++) {
    assert.deepEqual(observeToolCall(guard, look(i), false), { nudge: null, stop: false }, `look ${i}`);
  }
  const ten = observeToolCall(guard, look(10), false);
  assert.equal(ten.stop, false);
  assert.match(ten.nudge ?? "", /^You have looked at the code 10 times in a row without changing anything\. You have enough context\. Write the code now with fs_write or fs_patch, then run the check\./);
  for (let i = 11; i <= 19; i++) {
    assert.match(observeToolCall(guard, look(i), false).nudge ?? "", /looked at the code \d+ times in a row/, `look ${i}`);
  }
  const twenty = observeToolCall(guard, look(20), false);
  assert.equal(twenty.stop, false);
  assert.match(twenty.nudge ?? "", /looked at the code 20 times in a row without changing anything\. Stop reading\./);
  for (let i = 21; i <= 29; i++) observeToolCall(guard, look(i), false);
  assert.equal(guard.explorationStreak, 29);
  const thirty = observeToolCall(guard, look(30), false);
  assert.deepEqual(thirty, { nudge: null, stop: true });
  assert.equal(guard.explorationStreak, 30);
  assert.equal(guard.recentLooks.length, 4, "only the last four looks are kept");
});

test("a write resets the streak and clears the recent looks", () => {
  const guard = createGuard();
  for (let i = 1; i <= 12; i++) observeToolCall(guard, look(i), false);
  assert.equal(guard.recentLooks.length, 4);
  assert.deepEqual(observeToolCall(guard, { name: "fs_write", argsKey: "{}" }, true), { nudge: null, stop: false });
  assert.equal(guard.explorationStreak, 0);
  assert.deepEqual(guard.recentLooks, []);
  assert.equal(observeToolCall(guard, look(13), false).nudge, null, "the next look starts a new streak");
});

test("web lookups neither extend nor reset the streak", () => {
  const guard = createGuard();
  for (let i = 1; i <= 9; i++) observeToolCall(guard, look(i), false);
  assert.deepEqual(observeToolCall(guard, { name: "web_search", argsKey: "{}" }, false), { nudge: null, stop: false });
  assert.equal(guard.explorationStreak, 9);
  assert.match(observeToolCall(guard, look(10), false).nudge ?? "", /10 times/);
});

test("the subagent wording never tells a read-only helper to write", () => {
  const guard = createGuard();
  for (let i = 1; i <= 9; i++) observeToolCall(guard, look(i), false, "subagent");
  const ten = observeToolCall(guard, look(10), false, "subagent");
  assert.match(ten.nudge ?? "", /looked at the code 10 times in a row/);
  assert.doesNotMatch(ten.nudge ?? "", /fs_write|fs_patch/);
  for (let i = 11; i <= 19; i++) observeToolCall(guard, look(i), false, "subagent");
  assert.doesNotMatch(observeToolCall(guard, look(20), false, "subagent").nudge ?? "", /fs_write|fs_patch/);
});

test("a long tool result keeps its first and last parts and says how many characters were cut", () => {
  const text = `FIRST-LINE\n${"m".repeat(10_000)}\nLAST-FAILURE`;
  const capped = capToolResult(text);
  assert.ok(capped.length <= 6000, `capped length ${capped.length}`);
  assert.ok(capped.startsWith("FIRST-LINE"));
  assert.ok(capped.endsWith("LAST-FAILURE"));
  const match = /\[\.\.\. (\d+) characters omitted \.\.\.\]/.exec(capped);
  assert.ok(match, "the cut is stated");
  assert.equal(capToolResult("short"), "short");
});
