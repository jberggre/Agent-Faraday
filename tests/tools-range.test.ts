import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createTools } from "../packages/kernel/src/tools.ts";
import { hashLines } from "../packages/kernel/src/lineRangeEdit.ts";
import type { ToolContext, ToolDefinition } from "../packages/kernel/src/tools.ts";
import { tempDir } from "./helpers.ts";

function toolNamed(name: string): ToolDefinition {
  const tool = createTools().find((candidate) => candidate.name === name);
  assert.ok(tool, `${name} exists`);
  return tool;
}

function contextFor(root: string): ToolContext {
  return {
    workspace: { id: "w", name: "w", path: root, isGit: false, private: false, createdAt: 0 },
    sessionId: "s",
    runId: "r",
    privateMode: false,
    callbacks: {} as ToolContext["callbacks"],
  };
}

const BINARY_MESSAGE = (kind: string, size: string) =>
  `This is a binary file (${kind}, ${size}). It cannot be read as text. Use run_command with a tool that inspects it (file, python3 -c, identify) or skip it.`;

const TEN_LINES = Array.from({ length: 10 }, (_, i) => `line ${i + 1}`).join("\n");

test("fs_read_range returns the asked lines with numbers and a footer", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), TEN_LINES);
  const result = await toolNamed("fs_read_range").run({ path: "notes.txt", startLine: 3, endLine: 5 }, contextFor(tmp.dir));
  assert.equal(result.ok, true);
  assert.equal(result.output, `3\tline 3\n4\tline 4\n5\tline 5\n[notes.txt: lines 3-5 of 10]\nRange hash: ${hashLines(TEN_LINES, 3, 5)}`);
});

test("fs_read_range clamps an end line past the end of the file", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), TEN_LINES);
  const result = await toolNamed("fs_read_range").run({ path: "notes.txt", startLine: 8, endLine: 99 }, contextFor(tmp.dir));
  assert.equal(result.output, `8\tline 8\n9\tline 9\n10\tline 10\n[notes.txt: lines 8-10 of 10]\nRange hash: ${hashLines(TEN_LINES, 8, 10)}`);
});

test("fs_read_range does not count the empty piece after a trailing newline as a line", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "four.txt"), "one\ntwo\nthree\nfour\n");
  const result = await toolNamed("fs_read_range").run({ path: "four.txt", startLine: 1, endLine: 10 }, contextFor(tmp.dir));
  assert.match(result.output, /\[four\.txt: lines 1-4 of 4\]\n/);
  assert.doesNotMatch(result.output, /of 5/);
  await assert.rejects(
    toolNamed("fs_read_range").run({ path: "four.txt", startLine: 5, endLine: 5 }, contextFor(tmp.dir)),
    /startLine 5 is past the end of four\.txt \(4 lines\)/,
  );
});

test("fs_read_range refuses a start line past the end and says how long the file is", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), TEN_LINES);
  await assert.rejects(
    toolNamed("fs_read_range").run({ path: "notes.txt", startLine: 50, endLine: 60 }, contextFor(tmp.dir)),
    /startLine 50 is past the end of notes\.txt \(10 lines\)/,
  );
});

test("fs_read_range caps one call at 200 lines and says how to continue", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const lines = Array.from({ length: 500 }, (_, i) => `row ${i + 1}`);
  writeFileSync(join(tmp.dir, "rows.txt"), lines.join("\n"));
  const result = await toolNamed("fs_read_range").run({ path: "rows.txt", startLine: 1, endLine: 500 }, contextFor(tmp.dir));
  const shown = result.output.split("\n").filter((line) => /^\d+\t/.test(line));
  assert.equal(shown.length, 200);
  assert.equal(shown[0], "1\trow 1");
  assert.equal(shown[199], "200\trow 200");
  assert.match(result.output, /Showing lines 1-200 of 500\. Ask for 201 onward\./);
});

test("fs_read_range honours a byte budget when the lines are long", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const lines = Array.from({ length: 200 }, (_, i) => `${i + 1} ${"z".repeat(990)}`);
  writeFileSync(join(tmp.dir, "wide.js"), lines.join("\n"));
  const result = await toolNamed("fs_read_range").run({ path: "wide.js", startLine: 1, endLine: 200 }, contextFor(tmp.dir));
  const shownCount = result.output.split("\n").filter((line) => /^\d+\t/.test(line)).length;
  assert.ok(shownCount < 200, "fewer than 200 long lines fit the byte budget");
  assert.ok(Buffer.byteLength(result.output, "utf8") <= 64 * 1024, "output stays small");
  assert.match(result.output, new RegExp(`Showing lines 1-${shownCount} of 200\\. Ask for ${shownCount + 1} onward\\.`));
});

test("fs_read_range works on a text file over 200 KB", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const lines = Array.from({ length: 3000 }, (_, i) => `line ${i + 1} ${"y".repeat(99)}`);
  writeFileSync(join(tmp.dir, "big.txt"), lines.join("\n"));
  const result = await toolNamed("fs_read_range").run({ path: "big.txt", startLine: 2990, endLine: 2992 }, contextFor(tmp.dir));
  assert.match(result.output, /^2990\tline 2990 /);
  assert.match(result.output, /\[big\.txt: lines 2990-2992 of 3000\]\nRange hash: [0-9a-f]{12}$/);
});

test("fs_read_range rejects bad line numbers", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), TEN_LINES);
  const tool = toolNamed("fs_read_range");
  const ctx = contextFor(tmp.dir);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 0, endLine: 3 }, ctx), /startLine must be a whole number of at least 1/);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 4, endLine: 2 }, ctx), /endLine must be at least startLine/);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: "abc", endLine: 3 }, ctx), /startLine must be a whole number/);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 1 }, ctx), /endLine must be a whole number/);
  await assert.rejects(tool.run({ path: "notes.txt", startLine: 1.5, endLine: 3 }, ctx), /startLine must be a whole number/);
});

test("fs_read_range refuses a png without loading it as text", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  mkdirSync(join(tmp.dir, "assets"));
  writeFileSync(join(tmp.dir, "assets", "shot.png"), Buffer.alloc(5_872_025, 0x41));
  const result = await toolNamed("fs_read_range").run({ path: "assets/shot.png", startLine: 1, endLine: 5 }, contextFor(tmp.dir));
  assert.equal(result.output, BINARY_MESSAGE("PNG image", "5.6 MB"));
});

test("fs_read_range refuses an unknown binary by its NUL bytes, like fs_read", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const data = Buffer.from("header text\0more bytes", "utf8");
  writeFileSync(join(tmp.dir, "blob.dat"), data);
  const result = await toolNamed("fs_read_range").run({ path: "blob.dat", startLine: 1, endLine: 2 }, contextFor(tmp.dir));
  assert.equal(result.output, BINARY_MESSAGE("binary data", `${data.length} bytes`));
});

test("fs_read_range refuses paths outside the workspace and protected files", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "notes.txt"), TEN_LINES);
  const tool = toolNamed("fs_read_range");
  const ctx = contextFor(tmp.dir);
  await assert.rejects(tool.run({ path: "../outside.txt", startLine: 1, endLine: 2 }, ctx), /outside this project/);
  await assert.rejects(tool.run({ path: "/etc/hosts", startLine: 1, endLine: 2 }, ctx), /outside this project/);
  writeFileSync(join(tmp.dir, ".env"), "TOKEN=x\n");
  await assert.rejects(tool.run({ path: ".env", startLine: 1, endLine: 1 }, ctx), /Protected path/);
});

test("fs_read_range and fs_outline are read-only tools with the guidance sentence", () => {
  const range = toolNamed("fs_read_range");
  const outline = toolNamed("fs_outline");
  for (const tool of [range, outline]) {
    assert.equal(tool.sideEffect, "none");
    const action = tool.action({ path: "a.ts", startLine: 1, endLine: 2 }, contextFor("/tmp"));
    assert.equal(action.kind, "read");
    assert.equal(action.risk, "low");
    assert.equal(action.ownerAct, false);
  }
  assert.match(outline.description, /For files over about 400 lines use fs_outline first, then fs_read_range for the part you need; read smaller files whole with fs_read\./);
  assert.match(range.description, /For files over about 400 lines use fs_outline first, then fs_read_range for the part you need; read smaller files whole with fs_read\./);
});

test("fs_outline returns numbered outline lines and a footer", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(
    join(tmp.dir, "edit.ts"),
    ["export interface Edit {", "  path: string;", "}", "", "export function applyEdit(a: number) {", "  return a;", "}", "", "class Foo {", "  bar(x: number) {", "    return x;", "  }", "}"].join("\n"),
  );
  const result = await toolNamed("fs_outline").run({ path: "edit.ts" }, contextFor(tmp.dir));
  assert.equal(result.ok, true);
  assert.match(result.output, /^1  export interface Edit \{$/m);
  assert.match(result.output, /^5  export function applyEdit\(a: number\) \{$/m);
  assert.match(result.output, /^9  class Foo \{$/m);
  assert.match(result.output, /^10 {4}bar\(x: number\) \{$/m);
  assert.match(result.output, /\[edit\.ts: outline of 13 lines in file; use fs_read_range for the part you need\]/);
});

test("fs_outline says when it fell back to the first lines of an unsupported file", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "readme.md"), "# Title\n\nSome words\n");
  const result = await toolNamed("fs_outline").run({ path: "readme.md" }, contextFor(tmp.dir));
  assert.match(result.output, /^Fallback: no outline rules for this file type\. First non-empty lines shown\./);
  assert.match(result.output, /^1  # Title$/m);
});

test("fs_outline refuses a binary file the same way fs_read does", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "doc.pdf"), "%PDF-1.4 plain looking text");
  const result = await toolNamed("fs_outline").run({ path: "doc.pdf" }, contextFor(tmp.dir));
  assert.equal(result.output, BINARY_MESSAGE("PDF document", "27 bytes"));
});
