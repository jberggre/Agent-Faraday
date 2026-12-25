import test from "node:test";
import assert from "node:assert/strict";
import { compareToBaseline, toBaselineEntries } from "../scripts/lib/placeholderBaseline.ts";

const base = [
  { path: "packages/a/src/x.ts", rule: "placeholder-phrase", text: "// for now keep the old path" },
  { path: "packages/a/src/y.ts", rule: "todo-implement", text: "// TODO: implement retries" },
];

test("an identical current hit matches the baseline and is not added", () => {
  const hits = [{ path: "packages/a/src/x.ts", line: 10, rule: "placeholder-phrase", text: "// for now keep the old path" }];
  const r = compareToBaseline(hits, [base[0]]);
  assert.deepEqual(r.added, []);
});

test("a new hit that is not in the baseline is added and fails the check", () => {
  const hits = [{ path: "packages/a/src/z.ts", line: 3, rule: "not-implemented-throw", text: "throw new Error('not implemented');" }];
  const r = compareToBaseline(hits, base);
  assert.deepEqual(r.added, hits);
});

test("a baseline hit that moved to another line passes, since line numbers are not compared", () => {
  const hits = [{ path: "packages/a/src/x.ts", line: 400, rule: "placeholder-phrase", text: "// for now keep the old path" }];
  const r = compareToBaseline(hits, [base[0]]);
  assert.deepEqual(r.added, []);
  assert.deepEqual(r.removed, []);
});

test("a baseline hit that disappeared passes and is reported as removed", () => {
  const hits = [{ path: "packages/a/src/x.ts", line: 10, rule: "placeholder-phrase", text: "// for now keep the old path" }];
  const r = compareToBaseline(hits, base);
  assert.deepEqual(r.added, []);
  assert.deepEqual(r.removed, [base[1]]);
});

test("a second identical line in the same file is new even though one copy is baselined", () => {
  const one = { path: "packages/a/src/x.ts", line: 10, rule: "placeholder-phrase", text: "// for now keep the old path" };
  const two = { ...one, line: 20 };
  const r = compareToBaseline([one, two], [base[0]]);
  assert.deepEqual(r.added, [two]);
});

test("baseline entries drop line numbers and are sorted stably", () => {
  const entries = toBaselineEntries([
    { path: "b.ts", line: 9, rule: "todo-implement", text: "t" },
    { path: "a.ts", line: 4, rule: "placeholder-phrase", text: "p" },
  ]);
  assert.deepEqual(entries, [
    { path: "a.ts", rule: "placeholder-phrase", text: "p" },
    { path: "b.ts", rule: "todo-implement", text: "t" },
  ]);
});
