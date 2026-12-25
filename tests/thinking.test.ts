// Thinking first is a choice per local model and per kind of task. It is off unless someone picked it.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { ConfigStore, OllamaAdapter } from "@faraday/kernel";
import { THINKING_MAX_TOKENS } from "../packages/kernel/src/thinking.ts";
import { REPLY_MAX_TOKENS } from "../packages/kernel/src/stepLimit.ts";
import { realPlannerModel } from "../apps/daemon/src/planWiring.ts";
import { asksForNotes, notesOn, scriptedRun } from "./helpers/scriptedRun.ts";
import type { Mind } from "./helpers/scriptedRun.ts";
import { tempDir } from "./helpers.ts";

const read = (path: string) => ({ name: "fs_read", arguments: { path } });

test("no model thinks first until someone picks it, also when the old switch for everything was on", (t) => {
  const tmp = tempDir();
  t.after(() => tmp.cleanup());
  const fresh = new ConfigStore(tmp.dir);
  assert.deepEqual(fresh.config.models.localThinking, {});
  const path = join(fresh.configDir, "models.json");
  const saved = JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;
  writeFileSync(path, JSON.stringify({ ...saved, localThink: true, models: { ...(saved.models as object ?? {}), localThink: true } }));
  assert.deepEqual(new ConfigStore(tmp.dir).config.models.localThinking, {});
});

test("the choice is kept per model, merges with the others, and drops what is not a kind of task", (t) => {
  const tmp = tempDir();
  t.after(() => tmp.cleanup());
  const store = new ConfigStore(tmp.dir);
  store.updateModels({ localThinking: { "one:27b": ["review", "plan"] } });
  store.updateModels({ localThinking: { "two:latest": ["build", "nonsense", "build"] as never } });
  assert.deepEqual(store.config.models.localThinking, { "one:27b": ["plan", "review"], two: ["build"] });
  store.updateModels({ localThinking: { "one:27b": [] } });
  assert.deepEqual(store.config.models.localThinking, { two: ["build"] });
  store.updateModels({ localContextWindow: 16_384 });
  assert.deepEqual(new ConfigStore(tmp.dir).config.models.localThinking, { two: ["build"] }, "it is still there after a restart");
});

test("only the picked model thinks, and only for the picked kinds of task", async (t) => {
  const { service, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { "other:27b": ["ask", "review", "build"], fake: ["review"] } });
  const review = await run([{ text: "Looks fine." }], { mode: "review" });
  assert.equal(review.requests[0].think, true);
  assert.equal(review.requests[0].options?.num_predict, THINKING_MAX_TOKENS, "thinking has an end");
  assert.ok(review.events.some((e) => /thinks before it answers/.test(String(e.data.text))), "the quiet wait is explained");
  const ask = await run([{ text: "Hello." }], { mode: "ask" });
  assert.ok(!ask.events.some((e) => /thinks before it answers/.test(String(e.data.text))));
  assert.equal(ask.requests[0].think, false);
  assert.equal(ask.requests[0].options?.num_predict, REPLY_MAX_TOKENS, "a reply without thinking has an end too");
});

test("a step that spends its whole limit on thinking is asked again without thinking", async (t) => {
  const { service, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { fake: ["review"] } });
  const { result, requests, events } = await run((sent) => (sent.think ? { cut: true } : { text: "The answer." }), { mode: "review" });
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "The answer.");
  assert.deepEqual(requests.map((sent) => sent.think), [true, false]);
  assert.deepEqual(requests[1].messages, requests[0].messages, "the same question, with nothing added");
  assert.ok(events.some((e) => e.type === "note" && /without thinking/.test(String(e.data.text))), "the owner can see why");
});

test("the next step may think again, but after two lost steps the rest of the run goes without", async (t) => {
  const { service, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { fake: ["review"] } });
  let plain = 0;
  const { result, requests } = await run((sent) => {
    if (sent.think) return { cut: true };
    plain++;
    return plain <= 3 ? { calls: [read(`missing-${plain}.txt`)] } : { text: "Done." };
  }, { mode: "review" });
  assert.equal(result.status, "done", result.error);
  assert.deepEqual(requests.map((sent) => sent.think), [true, false, true, false, false, false]);
});

test("a thinking reply cut off halfway its answer goes on without thinking", async (t) => {
  const { service, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { fake: ["review"] } });
  const { result, requests } = await run((sent) => (sent.think ? { text: "The first half", cut: true } : { text: "The answer." }), { mode: "review" });
  assert.equal(result.status, "done", result.error);
  assert.deepEqual(requests.map((sent) => sent.think), [true, false]);
});

test("thinking that takes longer than one reply may take does not end the run either", async (t) => {
  const { service, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { fake: ["review"] }, localTimeoutMs: 5000 });
  const { result, requests } = await run((sent) => (sent.think ? { text: "Too late.", wait: 6500 } : { text: "The answer." }), { mode: "review" });
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "The answer.");
  assert.deepEqual(requests.map((sent) => sent.think), [true, false]);
});

test("notes are always written without thinking", async (t) => {
  const tmp = tempDir();
  t.after(() => tmp.cleanup());
  mkdirSync(join(tmp.dir, "src"));
  for (let i = 0; i < 12; i++) writeFileSync(join(tmp.dir, "src", `f${i}.ts`), `export const v${i} = [\n${`  "some words that fill the file number ${i}",\n`.repeat(90)}];\n`);
  const { service, run } = await scriptedRun(t, tmp.dir, { window: 16_384 });
  await service.connections.setLocalModel({ localThinking: { fake: ["review"] } });
  let next = 0;
  const mind: Mind = (sent) => (asksForNotes(sent) ? { text: notesOn(sent) } : next < 12 ? { calls: [read(`src/f${next++}.ts`)] } : { text: "All read." });
  const { result, requests } = await run(mind, { mode: "review" });
  assert.equal(result.status, "done", result.error);
  const notes = requests.filter(asksForNotes);
  assert.ok(notes.length > 0, "the job was long enough to need notes");
  assert.ok(notes.every((sent) => sent.think === false && sent.options?.num_predict === 900));
  assert.ok(requests.filter((sent) => !asksForNotes(sent)).every((sent) => sent.think === true));
});

test("the planner follows the setting for plans, and also gets its answer when thinking uses up the limit", async (t) => {
  const { service, workspace, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { fake: ["plan"] } });
  const { requests, sessionId } = await run((sent) => (sent.think ? { cut: true } : { text: "The plan." }), { mode: "ask" });
  requests.length = 0;
  assert.ok(workspace);
  assert.equal(await realPlannerModel(service, sessionId)("Make a plan."), "The plan.");
  assert.deepEqual(requests.map((sent) => sent.think), [true, false]);
});

test("a plan whose thinking takes too long is asked again too", async (t) => {
  const { service, run } = await scriptedRun(t);
  await service.connections.setLocalModel({ localThinking: { fake: ["plan"] }, localTimeoutMs: 5000 });
  const { requests, sessionId } = await run((sent) => (sent.think ? { text: "Too late.", wait: 6500 } : { text: "The plan." }), { mode: "ask" });
  requests.length = 0;
  assert.equal(await realPlannerModel(service, sessionId)("Make a plan."), "The plan.");
  assert.deepEqual(requests.map((sent) => sent.think), [true, false]);
});

test("a request can rule thinking out, whatever the setting", async (t) => {
  const { service, workspace, run } = await scriptedRun(t);
  const { requests } = await run([{ text: "Hi." }], { mode: "ask" });
  requests.length = 0;
  const adapter = new OllamaAdapter(service.config.config.models.ollamaUrl, "fake:latest", { thinkFor: ["plan"] });
  await adapter.chat({ messages: [{ role: "user", content: "x" }], tools: [], workspace, mode: "plan", privateMode: true, think: false });
  await adapter.chat({ messages: [{ role: "user", content: "x" }], tools: [], workspace, mode: "plan", privateMode: true });
  assert.deepEqual(requests.map((sent) => sent.think), [false, true]);
});
