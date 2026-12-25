// A long reading job on a local model: two dozen source files that do not fit in the window together.
import test from "node:test";
import assert from "node:assert/strict";
import { readerModel, sourceFiles, type Habits } from "./helpers/readerModel.ts";
import type { ModelMessage } from "../packages/kernel/src/models.ts";
import { applyNotes, createRunNotes, planNotes, type RunNotes } from "../packages/kernel/src/runNotes.ts";
import { asksForNotes, scriptedRun, tokensRead } from "./helpers/scriptedRun.ts";

/** Files this long give as many requests for notes as the real job had. */
const SIZE = 1.9;
async function readingJob(t: Parameters<typeof scriptedRun>[0], habits: Habits = {}, count = 26) {
  const env = await scriptedRun(t, undefined, { window: 32_768 });
  env.service.updateHarness({ maxSteps: 40 });
  const files = sourceFiles(env.dir, count, habits.exact ? SIZE : 1);
  const { mind, seen } = readerModel(files, habits);
  const out = await env.run(mind, { mode: "review", text: `Read every file and list ten fixes: ${files.join(", ")}` });
  const sizes = out.requests.map((request, i) => tokensRead(request, out.requests[i - 1]));
  const total = sizes.reduce((sum, size) => sum + size.fresh, 0);
  const done = {
    calls: out.requests.length,
    files: new Set(seen.reads.map((read) => read.split("#")[0])).size,
    reads: seen.reads.length,
    repeats: seen.reads.length - new Set(seen.reads).size,
    trims: out.events.filter((e) => e.type === "note" && e.data.kind === "trim").length,
    notes: seen.notes,
    back: seen.back,
    big: sizes.slice(3).filter((size) => size.fresh > 10_000).length,
    largest: Math.max(...sizes.map((size) => size.all)),
    total,
    readSeconds: Math.round(total / 330),
    noteSeconds: Math.round(out.requests.filter(asksForNotes).reduce((sum, _, i) => sum + (seen.written[i] ?? 0), 0) / 3.6 / 34),
  };
  console.log(JSON.stringify({ ...habits, status: out.result.status, ...done }));
  return { ...env, ...out, ...done, seen, paths: files };
}

test("a job over many files reads each part once and finishes", async (t) => {
  const job = await readingJob(t);
  assert.equal(job.result.status, "done", job.result.error);
  assert.equal(job.files, 26);
  assert.equal(job.repeats, 0);
  assert.ok(job.total < 160_000, `${job.total} tokens; it was 312,000, for 8 of the 26 files, when nothing was kept`);
  assert.ok(job.largest < 32_768 - 4000);
  assert.deepEqual(new Set(job.requests.map((r) => JSON.stringify(r.tools))).size, 1, "the start of the request never changes");
});


test("a short job is not asked for notes", async (t) => {
  const job = await readingJob(t, {}, 5);
  assert.equal(job.result.status, "done");
  assert.equal(job.notes + job.trims, 0);
  assert.equal(job.calls, 5);
});

test("a model that answers with a tool call is asked again, and at last without tools", async (t) => {
  const once = await readingJob(t, { ignoresAsk: "once" });
  assert.equal(once.result.status, "done", once.result.error);
  assert.equal(once.repeats, 0);
  const always = await readingJob(t, { ignoresAsk: "always" });
  assert.equal(always.result.status, "done", always.result.error);
  assert.equal(always.repeats, 0);
});

test("many reads in one step share the window", async (t) => {
  const job = await readingJob(t, { together: 6 });
  assert.equal(job.result.status, "done", job.result.error);
  assert.ok(job.largest < 32_768 - 4000);
});

test("a model that does not trust its notes gets a text once more, and then only parts", async (t) => {
  const job = await readingJob(t, { distrustful: true });
  const asked = job.seen.reads.filter((read) => read === "src/module00.ts#1").length;
  assert.equal(asked, 4);
  assert.equal(job.answers.length > 0, true);
  const shown = new Set(job.requests.flatMap((r) => r.messages.filter((m) => m.role === "tool" && /^1\texport function step0x0/.test(m.content ?? "")).map((m) => r.messages.indexOf(m))));
  assert.ok(shown.size <= 2, "the whole text was given twice at most");
  assert.ok(job.requests.some((r) => r.messages.some((m) => /You have already read this, and src\/module00\.ts has not changed\. Your notes on it:\]\nsrc\/module00\.ts: uses slice/.test(m.content ?? ""))));
});

test("after a file changed, reading it again gives the new text; a small part is always given", async (t) => {
  const env = await scriptedRun(t, undefined, { window: 32_768 });
  const [file] = sourceFiles(env.dir, 1);
  const read = { calls: [{ name: "fs_read", arguments: { path: file } }] };
  const out = await env.run([
    read, read,
    { calls: [{ name: "fs_read_range", arguments: { path: file, startLine: 1, endLine: 10 } }] },
    { calls: [{ name: "fs_patch", arguments: { path: file, oldString: "export function step0x0(", newString: "export function renamed(" } }] },
    read, { text: "Done." }, { text: "Done." }, { text: "Done." },
  ]);
  const tools = (out.requests.at(-1)?.messages ?? []).filter((m) => m.role === "tool").map((m) => m.content ?? "");
  assert.match(tools[1], /has not changed, and these lines are still above/);
  assert.match(tools[2], /^1\texport function step0x0/);
  assert.match(tools[4], /^1\texport function renamed\(/);
});

test("a job too long for one run goes on from its notes when it is sent again", async (t) => {
  const job = await readingJob(t, {}, 60);
  assert.equal(job.result.status, "failed");
  const { mind, seen } = readerModel(job.paths);
  const next = await job.run(mind, { mode: "review", text: job.record?.prompt });
  assert.equal(next.result.status, "done", next.result.error);
  const twice = seen.reads.filter((read) => job.seen.reads.includes(read));
  assert.ok(twice.length < 15, `${twice.length} parts read twice; the last few were not in the notes yet`);
});

test("a report that needs exact lines is written from the notes, well within the steps", async (t) => {
  const job = await readingJob(t, { exact: true }, 25);
  assert.equal(job.result.status, "done", job.result.error);
  assert.equal(job.files, 25);
  assert.equal(job.back, 0, "it was 14 times, and all 40 steps, when the notes had no exact lines");
  assert.ok(job.calls - job.notes <= 32, `${job.calls - job.notes} steps`);
  assert.ok(job.noteSeconds < 300, `${job.noteSeconds} s writing notes; it was 489`);
  const last = job.requests.at(-1)?.messages.map((m) => m.content ?? "").join("\n") ?? "";
  for (let i = 0; i < 25; i++) assert.ok(last.includes(`const flaw = input.slice(0, limit * ${i}); // never checked`), `the exact line of file ${i}, also after the notes were shortened`);
});

/** One round of notes on `lines` of a.ts, with `written` as the model's reply. */
function noteOn(state: RunNotes, written: string, path = "src/a.ts", lines = 40): ModelMessage[] {
  const messages: ModelMessage[] = [
    { role: "system", content: "s" }, { role: "user", content: "p" },
    { role: "assistant", content: "", toolCalls: [{ id: "1", name: "fs_read", arguments: { path } }] },
    { role: "tool", toolCallId: "1", toolName: "fs_read", content: Array.from({ length: lines }, (_, i) => `${i + 1}\tcode ${i + 1} of ${path} ${"x".repeat(60)}`).join("\n") },
    { role: "assistant", content: "next" },
  ];
  const plan = planNotes(messages, 1, { window: 2000, target: 0, reserved: 0, keep: new Set() });
  assert.ok(plan);
  return applyNotes(state, messages, plan, written, { window: 2000 });
}
const quoted = (text: string) => text.split("\n").filter((line) => line.startsWith("    | ")).map((line) => Number.parseInt(line.slice(6), 10));

test("the exact lines come from the file, however the model writes the place", () => {
  const cases: Array<[string, number[]]> = [
    ["FINDING src/a.ts:12 never checked", [12]],
    ["- **FINDING** `src/a.ts`: lines 12-14: never checked", [12, 13, 14]],
    ["FINDING a.ts:L3 short name", [3]],
    ["FINDING src/a.ts:30-90 too many", [30, 31, 32, 33, 34, 35]],
    ["FINDING src/a.ts:4-5,20-21 two places", [4, 5, 20, 21]],
    ["FINDING src/a.ts:8  \nthe reason on its own line", [8]],
    ["FINDING src/a.ts:900 not there", []],
    ["FINDING src/other.ts:3 another file", []],
    ["src/a.ts: a finding at line 5", []],
  ];
  for (const [written, want] of cases) {
    const state = createRunNotes();
    noteOn(state, written);
    // Six long lines do not fit in the 400 characters of a quote.
    assert.deepEqual(quoted(state.blocks[0].bare), want.slice(0, 5), written);
  }
});

test("a finding in text that has not been dropped yet is quoted too", () => {
  const state = createRunNotes();
  const read = (id: string, from: number): ModelMessage[] => [
    { role: "assistant", content: "", toolCalls: [{ id, name: "fs_read", arguments: { path: "src/a.ts", offset: from } }] },
    { role: "tool", toolCallId: id, toolName: "fs_read", content: Array.from({ length: 30 }, (_, i) => `${from + i}\tcode ${from + i} ${"x".repeat(60)}`).join("\n") },
  ];
  const messages: ModelMessage[] = [{ role: "system", content: "s" }, { role: "user", content: "p" }, ...read("1", 1), ...read("2", 31), { role: "assistant", content: "next" }];
  const plan = planNotes(messages, 1, { window: 2000, target: 700, reserved: 0, keep: new Set() });
  assert.deepEqual([...(plan?.drop ?? [])], [2, 3], "the newest read stays");
  assert.ok(plan);
  applyNotes(state, messages, plan, "FINDING src/a.ts:40 why\n\nsrc/a.ts: rest", { window: 2000 });
  assert.deepEqual(quoted(state.blocks[0].bare), [40]);
});

test("shortening the notes leaves the findings whole", () => {
  const state = createRunNotes();
  const long = "word ".repeat(80);
  for (let i = 0; i < 4; i++) noteOn(state, `FINDING src/f${i}.ts:7 why it is wrong\nsrc/f${i}.ts: ${long}`, `src/f${i}.ts`);
  const first = state.blocks[0].text;
  assert.match(first, /FINDING src\/f0\.ts:7 why it is wrong\n    \| 7\tcode 7 of src\/f0\.ts x{60}\n/);
  assert.ok(!first.includes(long.trim()), "the rest was cut");
});
