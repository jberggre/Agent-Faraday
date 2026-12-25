import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createTools } from "../packages/kernel/src/tools.ts";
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

test("fs_read refuses a 5.6 MB png without loading it as text", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  mkdirSync(join(tmp.dir, "assets"));
  writeFileSync(join(tmp.dir, "assets", "shot.png"), Buffer.alloc(5_872_025, 0x41));
  const result = await toolNamed("fs_read").run({ path: "assets/shot.png" }, contextFor(tmp.dir));
  assert.equal(result.output, BINARY_MESSAGE("PNG image", "5.6 MB"));
});

test("fs_read recognises known binary extensions by name", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "doc.pdf"), "%PDF-1.4 plain looking text");
  const result = await toolNamed("fs_read").run({ path: "doc.pdf" }, contextFor(tmp.dir));
  assert.equal(result.output, BINARY_MESSAGE("PDF document", "27 bytes"));
});

test("fs_read refuses an unknown extension when the first 4 KB hold a NUL byte", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const data = Buffer.from("header text\0more bytes", "utf8");
  writeFileSync(join(tmp.dir, "blob.dat"), data);
  const result = await toolNamed("fs_read").run({ path: "blob.dat" }, contextFor(tmp.dir));
  assert.equal(result.output, BINARY_MESSAGE("binary data", `${data.length} bytes`));
});

test("fs_read of a text file over 200 KB returns the first 200 KB cut at a line boundary with a note", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const lines = Array.from({ length: 3000 }, (_, i) => `${String(i + 1).padStart(5, "0")} ${"x".repeat(94)}`);
  writeFileSync(join(tmp.dir, "big.txt"), lines.join("\n"));
  const result = await toolNamed("fs_read").run({ path: "big.txt" }, contextFor(tmp.dir));
  const body = result.output.slice(0, result.output.indexOf("\n[big.txt:"));
  assert.ok(Buffer.byteLength(body, "utf8") <= 200 * 1024, "body within 200 KB");
  assert.ok(Buffer.byteLength(body, "utf8") > 190 * 1024, "body uses most of the 200 KB");
  const shown = body.split("\n");
  assert.equal(shown[0], "1\t" + lines[0]);
  assert.match(shown[shown.length - 1], /^\d+\t/, "last line is complete and numbered");
  assert.match(result.output, /\[big\.txt: lines 1-\d+ of 3000, file is larger than 200 KB; read more with offset=\d+ and limit=400\]/);
});

test("fs_read honours offset on a large text file", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  const lines = Array.from({ length: 3000 }, (_, i) => `line ${i + 1} ${"y".repeat(99)}`);
  writeFileSync(join(tmp.dir, "big.txt"), lines.join("\n"));
  const result = await toolNamed("fs_read").run({ path: "big.txt", offset: 2990, limit: 5 }, contextFor(tmp.dir));
  assert.match(result.output, /^2990\tline 2990 /);
  assert.match(result.output, /\[big\.txt: lines 2990-2994 of 3000/);
});

test("fs_read of a small text file is unchanged", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "small.ts"), "const a = 1;\nconst b = 2;");
  const result = await toolNamed("fs_read").run({ path: "small.ts" }, contextFor(tmp.dir));
  assert.equal(result.output, "1\tconst a = 1;\n2\tconst b = 2;\n[small.ts: lines 1-2 of 2]");
});

test("fs_search skips binary files even when they contain the query", async (t) => {
  const tmp = tempDir();
  t.after(tmp.cleanup);
  writeFileSync(join(tmp.dir, "image.png"), "needle in a png\n");
  writeFileSync(join(tmp.dir, "blob.bin"), Buffer.concat([Buffer.from("needle\0"), Buffer.alloc(10)]));
  writeFileSync(join(tmp.dir, "notes.md"), "a needle in text\n");
  const result = await toolNamed("fs_search").run({ query: "needle" }, contextFor(tmp.dir));
  assert.equal(result.output, "notes.md:1: a needle in text");
});
