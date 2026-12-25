// A run that goes back and forth between its tests and its code is told to decide in writing, once, and then ends with a
// report instead of using up its steps. The patterns come from eight recorded runs of one small building task.
import test from "node:test";
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { probeSandbox } from "@faraday/sys";
import { LOOKS_MAX, beginDecision, createProgress, failureGroups, observeCheck, observeEdit, observeLook, readDecision, readTestResults, stuckOn } from "../packages/kernel/src/backAndForth.ts";
import type { Progress } from "../packages/kernel/src/backAndForth.ts";
import type { ModelMessage, ModelResponse } from "../packages/kernel/src/models.ts";
import { planNotes } from "../packages/kernel/src/runNotes.ts";
import { REPLY_MAX_TOKENS } from "../packages/kernel/src/stepLimit.ts";
import { readOutput } from "../packages/kernel/src/commandOutput.ts";
import { trimToBudget } from "../packages/kernel/src/context.ts";
import { asksForNotes, notesOn, scriptedRun } from "./helpers/scriptedRun.ts";
import type { Mind, Reply, Sent } from "./helpers/scriptedRun.ts";

const live = (await probeSandbox()).proven ? {} : { skip: "no proven sandbox here" };

test("failing tests are read from the output of common test tools", () => {
  const names = (text: string) => readTestResults(text).names;
  assert.deepEqual(readTestResults("ok 1 - adds\nnot ok 2 - both limited\n  ---\n  duration_ms: 1\n# pass 1\n# fail 1"), { names: ["both limited"], failed: 1 });
  assert.deepEqual(readTestResults("✔ adds (0.3ms)\n✖ both limited (1.21ms)\nℹ pass 1\nℹ fail 1\n\n✖ failing tests:\n\n✖ both limited (1.21ms)"), { names: ["both limited"], failed: 1 });
  assert.deepEqual(names("    not ok 9 - range\n    not ok 22 - null\nnot ok 1 - nextRun"), ["range", "null"], "a group is not a failure of its own");
  assert.deepEqual(names("▶ group\n  ✖ first (1ms)\n✖ group (2ms)\n▶ other\n  ✖ second (1ms)\n✖ other (2ms)"), ["first", "second"]);
  assert.deepEqual(readTestResults("FAILED tests/test_a.py::test_x - assert 1 == 2\n===== 1 failed, 3 passed in 0.1s ====="), { names: ["tests/test_a.py::test_x"], failed: 1 });
  assert.deepEqual(names("--- FAIL: TestSum (0.00s)"), ["TestSum"]);
  assert.deepEqual(names("test sums::adds ... FAILED"), ["sums::adds"]);
  assert.deepEqual(readTestResults("Tests:       1 failed, 4 passed, 5 total").failed, 1);
  assert.deepEqual(readTestResults("Tests:       5 passed, 5 total").failed, 0);
  assert.deepEqual(readTestResults("not ok 3 - later # TODO"), { names: [], failed: null });
  assert.deepEqual(readTestResults("hello\nall is well"), { names: [], failed: null });
});

const check = (progress: Progress, output: string) => observeCheck(progress, { name: "run_command", arguments: { command: "node --test" } }, output);
let version = 0;
const change = (progress: Progress, path = "cron.mjs") => observeEdit(progress, path, `const version = ${version};`, `const version = ${++version};`);

test("the same test failing in three checks with changes in between is going back and forth", () => {
  const progress = createProgress();
  change(progress, "cron.test.mjs");
  check(progress, "not ok 9 - both limited");
  check(progress, "not ok 9 - both limited");
  check(progress, "not ok 9 - both limited");
  assert.equal(stuckOn(progress), null, "looking three times without a change is one check");
  change(progress);
  check(progress, "not ok 9 - both limited");
  assert.equal(stuckOn(progress), null);
  change(progress);
  check(progress, "not ok 9 - both limited");
  assert.deepEqual(stuckOn(progress), { problems: ["both limited"], again: false });
});

test("when only the number of failures is shown, the same number means the same tests", () => {
  const progress = createProgress();
  change(progress);
  check(progress, "# fail 1");
  check(progress, "not ok 9 - both limited");
  change(progress);
  check(progress, "# pass 17\n# fail 1");
  change(progress);
  check(progress, "# pass 17\n# fail 1");
  assert.deepEqual(stuckOn(progress)?.problems, ["both limited"]);
  const nameless = createProgress();
  failThreeTimes(nameless, "# pass 17\n# fail 1");
  assert.deepEqual(stuckOn(nameless)?.problems, ["1 failing test, whose names were not shown"]);
});

test("different tests failing one after another, and tests that pass, are progress", () => {
  const progress = createProgress();
  for (const name of ["one", "two", "three", "four"]) {
    change(progress);
    check(progress, `not ok 1 - ${name}`);
  }
  assert.equal(stuckOn(progress), null);
  for (let i = 0; i < 4; i++) {
    change(progress);
    check(progress, "not ok 1 - five");
    change(progress);
    check(progress, "# pass 5\n# fail 0");
  }
  assert.equal(stuckOn(progress), null);
});

test("a change made, undone and made again is going back and forth, one undo is not", () => {
  const progress = createProgress();
  const august = "// next is August\nexpect('2024-08-13');\n";
  const november = "// next is November\nexpect('2024-11-13');\n";
  observeEdit(progress, "cron.test.mjs", august, november);
  observeEdit(progress, "cron.test.mjs", november, august);
  assert.equal(stuckOn(progress), null);
  observeEdit(progress, "cron.test.mjs", `${august}more();\n`, `${november}more();\n`);
  assert.match(stuckOn(progress)?.problems[0] ?? "", /changes to cron\.test\.mjs that were made, undone and made again/);
});

test("the same small addition in two places is not going back and forth", () => {
  const progress = createProgress();
  observeEdit(progress, "a.mjs", "one\n", "one\nimport thing;\n");
  observeEdit(progress, "a.mjs", "one\nimport thing;\n", "one\nimport thing;\nimport thing;\n");
  observeEdit(progress, "a.mjs", "x\n", "x\n});\n");
  observeEdit(progress, "a.mjs", "x\n});\n", "x\n");
  observeEdit(progress, "a.mjs", "x\n", "x\n});\n");
  assert.equal(stuckOn(progress), null);
});

const failThreeTimes = (progress: Progress, output: string, path?: string) => {
  for (let i = 0; i < 3; i++) {
    change(progress, path);
    check(progress, output);
  }
};
const said = (text: string): ModelResponse => ({ text, toolCalls: [], model: "m", kind: "local", tokensIn: 0, tokensOut: 0, costUsd: 0 });

test("after a decision the same failure ends the run, but fewer failures give it more tries", () => {
  const progress = createProgress();
  failThreeTimes(progress, "not ok 1 - one\nnot ok 2 - two\n# fail 2", "cron.test.mjs");
  const { problems, request } = beginDecision(progress, stuckOn(progress)!);
  assert.deepEqual(problems, ["one", "two"]);
  assert.match(request, /- one\n- two\n/);
  assert.ok(readDecision(progress, problems, said("one: the text says 5. WRONG: TEST, make it 5. two: WRONG: CODE, add a check.")));
  for (let i = 0; i < 2; i++) {
    change(progress);
    check(progress, "not ok 1 - one\nnot ok 2 - two\n# fail 2");
  }
  for (let i = 0; i < 2; i++) {
    change(progress);
    check(progress, "not ok 2 - two\n# fail 1");
    assert.equal(stuckOn(progress), null);
  }
  change(progress);
  check(progress, "not ok 2 - two\n# fail 1");
  assert.deepEqual(stuckOn(progress), { problems: ["two"], again: true });
});

test("a run that wrote no tests of its own is asked to decide but not ended", () => {
  const progress = createProgress();
  failThreeTimes(progress, "not ok 1 - an old failure");
  beginDecision(progress, stuckOn(progress)!);
  failThreeTimes(progress, "not ok 1 - an old failure");
  assert.equal(stuckOn(progress), null);
});

test("a failure the model decides to leave is not counted again, and the others still are", () => {
  const progress = createProgress();
  failThreeTimes(progress, "not ok 1 - home page shows\nnot ok 2 - totals", "a.test.mjs");
  const { problems } = beginDecision(progress, stuckOn(progress)!);
  readDecision(progress, problems, said("- home page shows: LEAVE, it failed before I started.\n- totals: the text says 12. WRONG: CODE, include the last line."));
  failThreeTimes(progress, "not ok 1 - home page shows\nnot ok 2 - totals", "a.test.mjs");
  assert.deepEqual(stuckOn(progress), { problems: ["totals"], again: true });
  assert.equal(readDecision(progress, problems, said("")), null);
});

test("advice comes once, and only when the run's own tests fail", () => {
  const old = createProgress();
  change(old);
  assert.equal(check(old, "not ok 1 - one"), null);
  const own = createProgress();
  change(own, "cron.test.mjs");
  assert.equal(check(own, "# pass 3\n# fail 0"), null);
  assert.match(check(own, "not ok 1 - one") ?? "", /before you change anything.*test or the code is wrong/i);
  assert.equal(check(own, "not ok 1 - one"), null);
});

test("a decision stays when old messages are removed", () => {
  const messages: ModelMessage[] = [{ role: "system", content: "s" }, { role: "user", content: "task" }];
  for (let i = 0; i < 12; i++) {
    messages.push({ role: "assistant", content: "", toolCalls: [{ id: `c${i}`, name: "run_command", arguments: { command: "x" } }] }, { role: "tool", toolCallId: `c${i}`, toolName: "run_command", content: "output ".repeat(200) });
    if (i === 2) messages.push({ role: "assistant", content: "WRONG: TEST", keep: true });
  }
  const at = messages.findIndex((message) => message.keep);
  const plan = planNotes(messages, 1, { window: 8000, target: 1500, reserved: 0, keep: new Set() });
  assert.ok(plan && plan.drop.has(at - 1) && !plan.drop.has(at) && plan.drop.has(at + 1));
  const trimmed = trimToBudget(messages, 1200, 0, { anchorIndex: 1 });
  assert.ok(trimmed.noted && trimmed.messages.some((message) => message.keep));
});

test("a search with few hits shows enough below each to see why a test failed, one with many stays short", () => {
  const output = Array.from({ length: 9 }, (_, i) => wrongTime(i + 1)).join("\n");
  assert.match(readOutput("cmd_1", output, { find: "not ok 7" }), /- 2024-01-16T12:00/);
  assert.equal(readOutput("cmd_1", output, { find: "not ok" }).split("\n").length, 1 + 9 * 3);
});

// Failures as node's own test runner prints them, from the recorded run in which 30 of 53 tests failed for two reasons.
const failure = (n: number, name: string, error: string): string => `    not ok ${n} - ${name}\n      ---\n      duration_ms: 0.5\n      type: 'test'\n      location: '/w/cron.test.mjs:${n}:3'\n      failureType: 'testCodeFailure'\n      error: |-\n${error.split("\n").map((line) => `        ${line}`).join("\n")}\n        \n      code: 'ERR_ASSERTION'\n      stack: |-\n        TestContext.<anonymous> (file:///w/cron.test.mjs:${n}:12)\n      ...`;
const wrongTime = (n: number): string => failure(n, `time ${n}`, `Expected values to be strictly deep-equal:\n+ actual - expected\n\n+ 2024-01-${10 + n}T12:00:00.000Z\n- 2024-01-${9 + n}T12:00:00.000Z`);
const wrongError = (n: number): string => failure(n, `throws ${n}`, `The input did not match the regular expression /field ${n}/. Input:\n\n'Error: from must be a valid Date'`);
const manyFailures = `TAP version 13\n    ok 1 - fine\n${[2, 3, 4].map(wrongTime).join("\n")}\n${[5, 6, 7, 8, 9].map(wrongError).join("\n")}\nnot ok 1 - nextRun\n  ---\n  type: 'suite'\n  failureType: 'subtestsFailed'\n  error: '8 subtests failed'\n  ...\n# pass 1\n# fail 8`;

test("failures are put together by what they say, the largest group first", () => {
  const groups = failureGroups(manyFailures);
  assert.deepEqual(groups.map((group) => group.names.length), [5, 3]);
  assert.match(groups[0].example, /Input: 'Error: from must be a valid Date'/);
  assert.match(groups[1].example, /\+ 2024-01-12T12:00:00\.000Z - 2024-01-11T12:00:00\.000Z/);
  const spec = "✖ failing tests:\n\ntest at a.test.mjs:2:1\n✖ one (1.2ms)\n  TypeError: x is not a function\n      at y (z)\n\ntest at a.test.mjs:5:1\n✖ two (0.2ms)\n  TypeError: x is not a function\n      at y (z)";
  assert.deepEqual(failureGroups(spec), [{ names: ["one", "two"], example: "TypeError: x is not a function" }]);
  assert.deepEqual(failureGroups("FAILED t.py::test_a - KeyError: 'b'\nFAILED t.py::test_c - KeyError: 'b'").map((group) => group.names), [["t.py::test_a", "t.py::test_c"]]);
  assert.deepEqual(failureGroups("not ok 1 - one\n# fail 1"), []);
});

test("with many failures the advice asks for shared causes, shows the reasons, and says not to look tests up one by one", () => {
  const progress = createProgress();
  change(progress, "cron.test.mjs");
  const advice = check(progress, manyFailures) ?? "";
  assert.match(advice, /8 tests fail/);
  assert.match(advice, /one or two (?:shared )?causes/);
  assert.match(advice, /do not look the tests up one by one/i);
  assert.match(advice, /- 5 tests, for example "throws 5"[^\n]*from must be a valid Date/);
  assert.doesNotMatch(advice, /one short line for each failing test/);
  assert.ok(advice.length < 2000, `${advice.length} characters`);
  const partly = createProgress();
  change(partly, "cron.test.mjs");
  assert.doesNotMatch(check(partly, `${wrongTime(1)}\n# fail 14`) ?? "", /This is what they say/, "one reason for 14 failures says too little");
  const few = createProgress();
  change(few, "cron.test.mjs");
  assert.match(check(few, "not ok 1 - one\n# fail 1") ?? "", /one short line for each failing test/);
  const counted = createProgress();
  change(counted, "cron.test.mjs");
  assert.match(check(counted, "# pass 23\n# fail 30") ?? "", /30 tests fail/);
});

const look = (progress: Progress) => observeLook(progress, { name: "process", arguments: { action: "logs", id: "cmd_1", find: "not ok 4" } });

test("looking the same failures up again and again without a change asks for a decision, and then ends the run", () => {
  const progress = createProgress();
  change(progress, "cron.test.mjs");
  look(progress);
  check(progress, manyFailures);
  for (let i = 0; i < LOOKS_MAX - 1; i++) look(progress);
  assert.equal(stuckOn(progress), null);
  look(progress);
  const stuck = stuckOn(progress)!;
  assert.equal(stuck.again, false);
  const { problems, request } = beginDecision(progress, stuck);
  assert.match(request, /5 tests, for example "throws 5"/, "it gets the reasons it was looking for");
  assert.match(request, /one or two/);
  readDecision(progress, problems, said("Shared cause: the helper gives no hour, so every date is invalid. WRONG: TEST, give it defaults."));
  assert.equal(stuckOn(progress), null);
  for (let i = 0; i < LOOKS_MAX; i++) look(progress);
  assert.equal(stuckOn(progress)?.again, true);
  change(progress);
  assert.equal(stuckOn(progress), null, "a change starts the count again");
});

test("running the same failing tests again without a change counts as a look, reading a log of something else does not", () => {
  const progress = createProgress();
  change(progress, "cron.test.mjs");
  for (let i = 0; i <= LOOKS_MAX; i++) check(progress, "not ok 1 - one\n# fail 1");
  assert.equal(stuckOn(progress)?.again, false);
  const passing = createProgress();
  change(passing, "cron.test.mjs");
  check(passing, "# pass 4\n# fail 0");
  for (let i = 0; i < LOOKS_MAX * 2; i++) look(passing);
  assert.equal(stuckOn(passing), null);
  const listing = createProgress();
  change(listing, "cron.test.mjs");
  check(listing, "not ok 1 - one\n# fail 1");
  for (let i = 0; i < LOOKS_MAX * 2; i++) observeLook(listing, { name: "process", arguments: { action: "list" } });
  assert.equal(stuckOn(listing), null);
});

// The whole run, with a real test command and a stand-in that behaves like the recorded model: it changes its test's
// expected value to and fro without a word, and sees the mistake only when it has to write it down.

const SPEC = "`total(a, b)` returns a plus b, plus 1 when both are odd.\n";
const testFile = (expected: number) => `import test from "node:test";\nimport assert from "node:assert/strict";\nimport { total } from "./total.mjs";\ntest("both odd", () => {\n  assert.equal(total(3, 5), ${expected}, "three and five");\n});\n`;
const write = (path: string, content: string): Reply => ({ calls: [{ name: "fs_write", arguments: { path, content } }] });
const runTests: Reply = { calls: [{ name: "run_command", arguments: { command: 'node --test --test-reporter=tap total.test.mjs 2>&1 | grep -E "not ok|# fail"' } }] };
const last = (sent: Sent): string => sent.messages.at(-1)?.content ?? "";

function waverer(decide: (sent: Sent) => Reply | null, after: Reply[] = []): Mind {
  const start = [{ calls: [{ name: "fs_read", arguments: { path: "SPEC.md" } }] }, write("total.mjs", "export const total = (a, b) => a + b + (a % 2 && b % 2 ? 1 : 0);\n"), write("total.test.mjs", testFile(8)), runTests];
  let turn = 0;
  let decided = false;
  return (sent) => {
    if (/last step|This run ends here/.test(last(sent))) return { text: /# fail 0/.test(last(sent)) ? "FINISHED\nAll tests pass." : "NOT FINISHED\nThe test expects 8 or 10. By the text it should be 9." };
    if (/^Stop: you are going back and forth/.test(last(sent)) || /^That call was not run/.test(last(sent))) {
      const reply = decide(sent);
      if (reply) {
        decided = Boolean(reply.text);
        return reply;
      }
    }
    if (decided && after.length > 0) return after.shift()!;
    if (start.length > 0) return start.shift()!;
    turn++;
    return turn % 2 === 1 ? write("total.test.mjs", testFile(turn % 4 === 1 ? 10 : 8)) : runTests;
  };
}
const about = { text: "Read SPEC.md and do what it says. Run your tests, then stop and report." };
const DECISION = "both odd: the text says a plus b, plus 1 when both are odd. 3 + 5 + 1 = 9. WRONG: TEST, expect 9.";

test("a run that wavers decides in writing and finishes", live, async (t) => {
  const env = await scriptedRun(t);
  writeFileSync(join(env.dir, "SPEC.md"), SPEC);
  const { result, requests, events } = await env.run(waverer(() => ({ text: DECISION }), [write("total.test.mjs", testFile(9)), runTests, { text: "Done. The test passes." }]), about);
  assert.equal(result.status, "done", result.error);
  assert.ok(requests.length < 15, `${requests.length} requests`);
  const asked = requests.findIndex((sent) => /^Stop: you are going back and forth/.test(last(sent)));
  assert.match(last(requests[asked]), /- both odd/);
  assert.deepEqual(requests[asked].tools, requests[asked - 1].tools, "the start of the request stays the same, so it need not be read again");
  assert.deepEqual(requests[asked].messages.slice(0, requests[asked - 1].messages.length), requests[asked - 1].messages);
  assert.ok(requests[asked + 1].messages.some((message) => message.role === "assistant" && message.content === DECISION));
  assert.ok(events.some((event) => event.type === "note" && event.data.kind === "stuck"));
});

test("the decision is still there after old output was removed to make room", live, async (t) => {
  const env = await scriptedRun(t, undefined, { window: 16_384 });
  env.service.updateHarness({ maxSteps: 40 });
  writeFileSync(join(env.dir, "SPEC.md"), SPEC);
  const long = (n: number): Reply => ({ calls: [{ name: "run_command", arguments: { command: `seq ${n}000 ${n}900` } }] });
  const wavers = waverer(() => ({ text: DECISION }), [write("total.test.mjs", testFile(9)), ...[1, 2, 3, 4, 5, 6, 7, 8, 9].map(long), runTests, { text: "Done." }]);
  const { requests, events } = await env.run((sent) => (asksForNotes(sent) ? { text: notesOn(sent) } : wavers(sent)), about);
  const asked = requests.findIndex((sent) => /^Stop: you are going back and forth/.test(last(sent)));
  const beforeIt = requests[asked].messages.length - 1;
  assert.ok(events.some((event) => event.data.kind === "trim"));
  assert.ok(!JSON.stringify(requests.at(-1)?.messages).includes(JSON.stringify(requests[asked].messages[beforeIt].content).slice(1, 60)), "the messages around the decision are gone");
  assert.ok(requests.at(-1)?.messages.some((message) => message.content === DECISION));
});

test("a run that still wavers after its decision stops early and reports", live, async (t) => {
  const env = await scriptedRun(t);
  writeFileSync(join(env.dir, "SPEC.md"), SPEC);
  const { result, requests } = await env.run(waverer(() => ({ text: DECISION })), about);
  assert.equal(result.status, "failed");
  assert.match(result.error ?? "", /^Stopped going back and forth: both odd/);
  assert.match(result.text, /^Not finished: it kept coming back to the same problem \(both odd\)/);
  assert.match(result.text, /By the text it should be 9/);
  assert.ok(requests.length < 25, `${requests.length} requests`);
  const next = await env.run([{ text: "Done." }], about);
  assert.match(last(next.requests[0]), /Its own report:.*By the text it should be 9/s, "the next attempt gets the report");
});

test("a tool call instead of a decision is not run, and it is asked once more", live, async (t) => {
  const env = await scriptedRun(t);
  writeFileSync(join(env.dir, "SPEC.md"), SPEC);
  let asked = 0;
  const { events, requests } = await env.run(waverer(() => (asked++ === 0 ? { calls: [{ name: "run_command", arguments: { command: "touch should-not-run" } }] } : { text: DECISION }), [write("total.test.mjs", testFile(9)), runTests, { text: "Done." }]), about);
  assert.equal(asked, 2);
  assert.match(last(requests.find((sent) => /^That call was not run/.test(last(sent)))!), /decision only/);
  assert.ok(!events.some((event) => event.type === "tool.requested" && JSON.stringify(event.data).includes("should-not-run")));
});

test("when the steps run out right after the last change, Faraday runs the tests itself before the report", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 5 });
  const replies = [write("total.mjs", "export const total = (a, b) => a + b;\n"), write("total.test.mjs", testFile(9)), runTests, write("total.mjs", "export const total = (a, b) => a + b + 1;\n")];
  const { result, requests } = await env.run((sent) => (/last step/.test(last(sent)) ? { text: /# fail 0/.test(last(sent)) ? "FINISHED\nAll tests pass." : "NOT FINISHED\nUnknown." } : replies.shift()!), about);
  assert.match(last(requests.at(-1)!), /^Faraday ran your tests once more after your last change:.*# fail 0/s);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "All tests pass.");
});

test("the advice is kept in the run's events, and searching the log over and over gets the reasons and one decision", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 40 });
  const tests = `import test from "node:test";\nimport assert from "node:assert/strict";\nimport { total } from "./total.mjs";\nfor (let i = 0; i < 24; i++) test(\`sum \${i}\`, () => assert.equal(total(i, 0), i));\n`;
  const start = [write("total.mjs", "export const total = () => { throw new Error('no numbers given'); };\n"), write("total.test.mjs", tests), { calls: [{ name: "run_command", arguments: { command: "node --test --test-reporter=tap total.test.mjs" } }] }];
  let n = 0;
  let decided = false;
  const { requests, events, result } = await env.run((sent) => {
    if (/^Stop: /.test(last(sent))) {
      decided = true;
      return { text: "Shared cause: total throws instead of adding. WRONG: CODE, return a + b." };
    }
    if (start.length > 0) return start.shift()!;
    if (decided) return n++ > 90 ? { text: "Done. All tests pass." } : (n = 91, write("total.mjs", "export const total = (a, b) => a + b;\n"));
    return { calls: [{ name: "process", arguments: { action: "logs", id: "cmd_1", find: `not ok ${++n}` } }] };
  }, about);
  const advice = events.find((event) => event.type === "note" && event.data.kind === "advice");
  assert.match(String(advice?.data.text), /24 tests fail/);
  assert.ok(requests.some((sent) => last(sent).includes(String(advice?.data.text))), "the note is what the model was told");
  const asked = requests.find((sent) => /^Stop: /.test(last(sent)))!;
  assert.match(last(asked), /24 tests, for example "sum 0".*no numbers given/);
  assert.ok(requests.length < 16, `${requests.length} requests`);
  assert.notEqual(result.text, "");
});

test("a reply may not run on to the end of the window, but a second long one gets all the room", async (t) => {
  const env = await scriptedRun(t);
  let n = 0;
  const { requests, events, result } = await env.run(() => (n++ === 0 ? { text: "a very long file", cut: true } : n === 2 ? { calls: [{ name: "fs_list", arguments: {} }] } : { text: "Done." }), about);
  assert.equal(result.status, "done", result.error);
  assert.deepEqual(requests.map((sent) => sent.options?.num_predict), [REPLY_MAX_TOKENS, undefined, REPLY_MAX_TOKENS]);
  assert.match(last(requests[1]), /shorter/);
  assert.ok(events.some((event) => event.data.kind === "retry" && typeof event.data.tokens === "number"));
});
