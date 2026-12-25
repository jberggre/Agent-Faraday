// A run that uses all its steps keeps the last one for a report, and is only marked done when the work really is.
import test from "node:test";
import assert from "node:assert/strict";
import { probeSandbox } from "@faraday/sys";
import { command, scriptedRun, type Reply } from "./helpers/scriptedRun.ts";

const live = (await probeSandbox()).proven ? {} : { skip: "no proven sandbox here" };
const edit = (path: string): Reply => ({ calls: [{ name: "fs_write", arguments: { path, content: `${path}\n` } }] });
const run = (text: string): Reply => ({ calls: [command(text)] });

test("the last step is a request for a report, and an unfinished run says so instead of done", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 3 });
  const { result, requests, record, events } = await env.run([edit("a.txt"), run("cat a.txt"), { text: "NOT FINISHED\nWrote a.txt. Still to do: b.txt. Next: write b.txt." }]);
  assert.equal(requests.length, 3);
  assert.deepEqual(requests[2].tools, requests[0].tools, "the start of the request stays the same, so it need not be read again");
  assert.match(requests[2].messages.at(-1)?.content ?? "", /last step.*NOT FINISHED/s);
  assert.equal(result.status, "failed");
  assert.match(result.error ?? "", /^Step limit reached \(3 steps\)\. .*picks up from there/);
  assert.match(result.text, /Still to do: b\.txt/);
  assert.equal(record?.status, "failed");
  assert.ok(events.some((e) => e.type === "assistant.message" && /Still to do: b\.txt/.test(String(e.data.text))));
  assert.equal(events.some((e) => e.type === "turn.finished"), false);
});

test("a run that finishes on its last step is done, without the marker word", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 3 });
  const { result } = await env.run([edit("a.txt"), run("cat a.txt"), { text: "**FINISHED**\nWrote a.txt and checked it." }]);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Wrote a.txt and checked it.");
});

test("a claim to be finished does not count while the last change is unchecked", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 2 });
  const { result } = await env.run([edit("a.mjs"), { text: "FINISHED\nAll good." }]);
  assert.equal(result.status, "failed");
  assert.match(result.text, /not checked/);
});

test("when the model gives no report, Faraday writes one from what happened, and runs nothing more", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 4 });
  const { result, answers } = await env.run([edit("a.txt"), run("echo first"), run("exit 3"), run("echo extra")]);
  assert.equal(answers.length, 3, "the fourth call did not run");
  assert.equal(result.status, "failed");
  assert.match(result.text, /a\.txt/);
  assert.match(result.text, /echo first/);
  assert.match(result.text, /Failed:\n- .*exit 3/);
});

test("the next attempt gets the report and does not repeat finished work", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 2 });
  await env.run([run("echo once >> ran.txt"), { text: "NOT FINISHED\nThe count is made. Next: write the summary." }]);
  const again = await env.run([{ text: "Done." }]);
  const sent = again.requests[0].messages.at(-1)?.content ?? "";
  assert.match(sent, /Already done, do not repeat:/);
  assert.match(sent, /Its own report:.*write the summary/s);
  assert.equal(again.result.status, "done", again.result.error);
});

test("a long run is told when it is close to the end", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 14 });
  const { requests } = await env.run([...Array.from({ length: 13 }, (_, i) => run(`echo ${i}`)), { text: "NOT FINISHED\nNext: more." }]);
  assert.equal(requests.filter((r) => /steps left/.test(r.messages.at(-1)?.content ?? "")).length, 1);
});

test("a mission goes on to its next turn after a turn that ran out of steps", live, async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 2 });
  env.script([run("echo one >> ran.txt"), { text: "NOT FINISHED\nNext: two." }, { text: "MISSION COMPLETE" }]);
  const mission = env.service.runners.create({ objective: "Do two things.", workspaceId: env.workspace.id, mode: "build", access: "auto", route: "private", maxTurns: 3 });
  env.service.runners.start(mission.id);
  const end = Date.now() + 20_000;
  while (env.service.runners.get(mission.id)?.status === "running" && Date.now() < end) await new Promise((r) => setTimeout(r, 50));
  const after = env.service.runners.get(mission.id);
  assert.notEqual(after?.status, "failed", after?.lastError);
  assert.ok((after?.turns ?? 0) >= 2);
});

test("an answer given just before the last step is kept, and said to be untested, instead of nudged away", async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 3 });
  const answer = "I wrote a.mjs with the list you asked for. Open it in any editor.";
  const { result, requests, record } = await env.run([edit("a.mjs"), { text: answer }, { text: "NOT FINISHED\nNothing more." }]);
  assert.equal(result.status, "done", result.error);
  assert.equal(record?.status, "done");
  assert.ok(result.text.startsWith(answer), result.text);
  assert.match(result.text, /Not tested/);
  assert.equal(requests.length, 2);
});
