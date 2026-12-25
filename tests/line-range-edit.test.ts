import assert from "node:assert/strict";
import test from "node:test";
import { applyLineRangeEdit, hashLines } from "../packages/kernel/src/lineRangeEdit.ts";

const SRC = "one\ntwo\nthree\nfour\n";

test("hashLines is 12 hex chars, stable, and depends on the text of the range", () => {
  const h = hashLines(SRC, 2, 3);
  assert.match(h, /^[0-9a-f]{12}$/);
  assert.equal(h, hashLines(SRC, 2, 3));
  assert.notEqual(h, hashLines(SRC, 2, 2));
  assert.notEqual(h, hashLines("one\ntwo\nthreeX\nfour\n", 2, 3));
});

test("replaces one line", () => {
  const r = applyLineRangeEdit(SRC, { startLine: 2, endLine: 2, replacement: "TWO" });
  assert.deepEqual(r, { ok: true, text: "one\nTWO\nthree\nfour\n", removedLines: 1, addedLines: 1 });
});

test("replaces a range with more or fewer lines; one trailing newline in the replacement is ignored", () => {
  const more = applyLineRangeEdit(SRC, { startLine: 2, endLine: 3, replacement: "a\nb\nc\n" });
  assert.equal(more.ok && more.text, "one\na\nb\nc\nfour\n");
  assert.equal(more.ok && more.addedLines, 3);
  assert.equal(more.ok && more.removedLines, 2);
  const fewer = applyLineRangeEdit(SRC, { startLine: 1, endLine: 4, replacement: "only" });
  assert.equal(fewer.ok && fewer.text, "only\n");
});

test("an empty replacement deletes the lines", () => {
  const r = applyLineRangeEdit(SRC, { startLine: 2, endLine: 3, replacement: "" });
  assert.equal(r.ok && r.text, "one\nfour\n");
  assert.equal(r.ok && r.addedLines, 0);
});

test("endLine = startLine - 1 inserts before startLine without removing anything", () => {
  const r = applyLineRangeEdit(SRC, { startLine: 3, endLine: 2, replacement: "new" });
  assert.equal(r.ok && r.text, "one\ntwo\nnew\nthree\nfour\n");
  assert.equal(r.ok && r.removedLines, 0);
  const atEnd = applyLineRangeEdit(SRC, { startLine: 5, endLine: 4, replacement: "tail" });
  assert.equal(atEnd.ok && atEnd.text, "one\ntwo\nthree\nfour\ntail\n");
});

test("the line number decides, so a duplicated line is edited where it was meant", () => {
  const dup = "x = 1\ny = 2\nx = 1\n";
  const r = applyLineRangeEdit(dup, { startLine: 3, endLine: 3, replacement: "x = 9" });
  assert.equal(r.ok && r.text, "x = 1\ny = 2\nx = 9\n");
});

test("the expected hash must match the current text of the range", () => {
  const good = applyLineRangeEdit(SRC, { startLine: 2, endLine: 3, expectedHash: hashLines(SRC, 2, 3), replacement: "z" });
  assert.equal(good.ok && good.text, "one\nz\nfour\n");
  const stale = applyLineRangeEdit(SRC, { startLine: 2, endLine: 3, expectedHash: hashLines(SRC, 1, 2), replacement: "z" });
  assert.equal(stale.ok, false);
  assert.equal(!stale.ok && stale.code, "hash_mismatch");
  assert.match(!stale.ok ? stale.message : "", /changed|read it again/i);
});

test("bad ranges are refused with a code and never change the text", () => {
  for (const [s, e] of [[0, 1], [3, 1], [1, 5], [5, 5], [-1, 0], [2.5, 3]] as const) {
    const r = applyLineRangeEdit(SRC, { startLine: s, endLine: e, replacement: "x" });
    assert.equal(r.ok, false, `${s}-${e}`);
    assert.equal(!r.ok && r.code, "bad_range", `${s}-${e}`);
  }
});

test("CRLF files keep CRLF, and a file with no trailing newline stays that way", () => {
  const crlf = "a\r\nb\r\nc\r\n";
  const r = applyLineRangeEdit(crlf, { startLine: 2, endLine: 2, replacement: "B1\nB2" });
  assert.equal(r.ok && r.text, "a\r\nB1\r\nB2\r\nc\r\n");
  const bare = applyLineRangeEdit("a\nb", { startLine: 2, endLine: 2, replacement: "c" });
  assert.equal(bare.ok && bare.text, "a\nc");
});

test("an empty file accepts an insert at line 1 and refuses anything else", () => {
  const ins = applyLineRangeEdit("", { startLine: 1, endLine: 0, replacement: "first" });
  assert.equal(ins.ok && ins.text, "first\n");
  const bad = applyLineRangeEdit("", { startLine: 1, endLine: 1, replacement: "x" });
  assert.equal(bad.ok, false);
});
