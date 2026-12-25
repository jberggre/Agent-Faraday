// Long runs: how much a local model has to read again, what it keeps in view, and what the owner sees meanwhile.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { scriptedRun, tokensRead, type Reply } from "./helpers/scriptedRun.ts";

/** A step in the runs below adds about 1,000 tokens, so more than this means old text was read again. */
const READ_AGAIN = 5000;
const read = (path: string, extra: Record<string, unknown> = {}): Reply => ({ calls: [{ name: "fs_read", arguments: { path, ...extra } }] });
const range = (path: string, startLine: number, endLine: number): Reply => ({ calls: [{ name: "fs_read_range", arguments: { path, startLine, endLine } }] });
const search = (query: string, path: string): Reply => ({ calls: [{ name: "fs_search", arguments: { query, path } }] });
const lines = (count: number, text: string) => Array.from({ length: count }, (_, i) => `${text} ${i + 1}: some words of ordinary length to fill the line.`).join("\n");

/** Like the 892-second run: instructions first, a big start, then steps of about 800 tokens. */
async function longRun(t: Parameters<typeof scriptedRun>[0], window: number) {
  const env = await scriptedRun(t, undefined, { window });
  mkdirSync(join(env.dir, "docs"));
  writeFileSync(join(env.dir, "docs/TASK.md"), `${lines(120, "Task line")}\nRun this command: node --test test/special.test.mjs\n`);
  for (let i = 0; i < 40; i++) writeFileSync(join(env.dir, `part${i}.txt`), lines(i < 4 ? 70 : 45, `part ${i}`));
  env.service.updateHarness({ maxSteps: 40 });
  const script = [read("docs/TASK.md"), ...Array.from({ length: 38 }, (_, i) => (i % 8 === 7 ? { calls: [{ name: "fs_write", arguments: { path: `out${i}.txt`, content: "x" } }] } : read(`part${i}.txt`))), { text: "FINISHED\nDone." }];
  const out = await env.run(script, { text: "Do the task in docs/TASK.md." });
  const fresh = out.requests.map((request, i) => tokensRead(request, out.requests[i - 1]).fresh);
  const again = fresh.slice(1).filter((tokens) => tokens > READ_AGAIN);
  const largest = Math.max(...out.requests.map((request) => tokensRead(request).all));
  console.log(`window ${window}: ${out.requests.length} calls, ${fresh.reduce((a, b) => a + b, 0)} tokens read, ${again.length} times old text again (${again.join(", ")}), largest request ${largest}`);
  return { ...out, total: fresh.reduce((a, b) => a + b, 0), again, largest };
}

test("a long run reads everything again a few times at most, and never outgrows the window", async (t) => {
  const { again, largest, requests, total } = await longRun(t, 32_768);
  assert.ok(again.length <= 3, `${again.length} times`);
  assert.ok(total < 80_000, `${total} tokens; it was 218,000 when each trim only just got under the limit`);
  assert.ok(largest < 32_768 - 4000, "there is room for a reply");
  assert.ok(requests.at(-1)?.messages.some((m) => /Run this command: node --test/.test(m.content ?? "")), "the task's instructions are still in view at the end");
  assert.deepEqual(requests.at(-1)?.tools, requests[0].tools, "the start of the request never changes");
  assert.equal(new Set(requests.map((r) => r.messages[0].content)).size, 1);
});

test("a bigger window makes it rarer", async (t) => {
  assert.ok((await longRun(t, 65_536)).again.length <= 1);
});

test("a last step that calls a tool is asked once more, without tools", async (t) => {
  const env = await scriptedRun(t);
  env.service.updateHarness({ maxSteps: 2 });
  const { requests, answers, result } = await env.run([read("README.md"), read("README.md"), { text: "FINISHED\nIt is a calculator." }]);
  assert.equal(requests.length, 3);
  assert.deepEqual(requests[2].tools ?? [], []);
  assert.equal(answers.length, 1);
  assert.equal(result.text, "It is a calculator.");
});

test("instructions read again unchanged are pointed to, and shown again once they changed", async (t) => {
  const env = await scriptedRun(t);
  writeFileSync(join(env.dir, "TASK.md"), lines(120, "Task line"));
  const { requests } = await env.run([
    read("TASK.md"), read("TASK.md"),
    { calls: [{ name: "fs_write", arguments: { path: "TASK.md", content: lines(120, "New line") } }] },
    read("TASK.md"), { text: "Done." }, { text: "Done." }, { text: "Done." },
  ], { text: "Follow TASK.md." });
  const tools = (requests.at(-1)?.messages ?? []).filter((m) => m.role === "tool").map((m) => m.content ?? "");
  assert.match(tools[0], /^1\tTask line 1:/);
  assert.match(tools[0], /Task line 120:/, "all of it, not the first and last part");
  assert.match(tools[1], /^\[TASK\.md has not changed/);
  assert.match(tools[3], /New line 120:/);
});

test("a long read stops after a whole line and says where to go on, and small pieces are discouraged", async (t) => {
  const env = await scriptedRun(t, undefined, { window: 32_768 });
  writeFileSync(join(env.dir, "big.txt"), lines(400, "Big line"));
  const { requests } = await env.run([read("big.txt"), range("big.txt", 1, 20), range("big.txt", 21, 40), range("big.txt", 41, 60), search("big line 333", "big.txt"), { text: "Done." }]);
  const tools = (requests.at(-1)?.messages ?? []).filter((m) => m.role === "tool").map((m) => m.content ?? "");
  const next = Number(/\[Cut here: line (\d+) is next, of 400\./.exec(tools[0])?.[1]);
  assert.ok(next > 150, `${next}`);
  assert.match(tools[0], new RegExp(`^${next - 1}\\t`, "m"));
  assert.doesNotMatch(tools[0], new RegExp(`^${next}\\t`, "m"));
  assert.doesNotMatch(tools[2], /small pieces/);
  assert.match(tools[3], /3 small pieces of big\.txt/);
  assert.match(tools[4], /^big\.txt:333: /);
});

test("the owner sees what the model is reading and how long that should take", async (t) => {
  const { events } = await longRun(t, 32_768);
  const notes = events.filter((e) => e.type === "note" && e.data.kind === "model" && !e.data.notes);
  assert.equal(notes.length, 40);
  assert.match(String(notes[0].data.text), /^The model is reading about \d+,000 tokens/);
  assert.ok(notes.some((e) => /which should take about \d+ seconds/.test(String(e.data.text))));
});
