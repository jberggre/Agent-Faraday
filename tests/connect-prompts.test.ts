import test from "node:test";
import assert from "node:assert/strict";
import { buildHandoffPrompt } from "../packages/kernel/src/connect/prompts.ts";

const base = {
  title: "Review the parser",
  task: "Check parse() for off-by-one errors.",
  files: ["src/parser.ts", "tests/parser.test.ts"],
  constraints: ["Do not edit files", "Report line numbers"],
};

test("markdown has the title, the task, the files and the constraints", () => {
  const { markdown } = buildHandoffPrompt(base);
  assert.ok(markdown.includes("Review the parser"));
  assert.ok(markdown.includes("Check parse() for off-by-one errors."));
  assert.ok(markdown.includes("src/parser.ts"));
  assert.ok(markdown.includes("tests/parser.test.ts"));
  assert.ok(markdown.includes("Do not edit files"));
  assert.ok(markdown.includes("Report line numbers"));
});

test("plain has the same content with no code fence", () => {
  const { plain } = buildHandoffPrompt(base);
  assert.ok(plain.includes("Review the parser"));
  assert.ok(plain.includes("src/parser.ts"));
  assert.ok(plain.includes("Do not edit files"));
  assert.ok(!plain.includes("```"));
});

test("a task with triple backticks gets a longer fence in markdown", () => {
  const task = "Fix this:\n```ts\nconst a = 1;\n```\nthen stop.";
  const { markdown } = buildHandoffPrompt({ ...base, task });
  // Opening fence must be longer than the longest backtick run in the task (3), so 4 or more.
  const fence = /^(`{4,})ts$/m.exec(markdown) ?? /^(`{4,})$/m.exec(markdown);
  assert.ok(fence, "expected a fence of four or more backticks");
  const closing = fence[1];
  assert.ok(markdown.includes(task), "task text must appear unchanged");
  assert.ok(markdown.lastIndexOf(closing) > markdown.indexOf(task), "closing fence must come after the task");
});

test("a task with no backticks uses a fence of exactly three in markdown", () => {
  const { markdown } = buildHandoffPrompt(base);
  assert.ok(markdown.includes("```"));
  assert.ok(!markdown.includes("````"));
});

test(".env and .ssh paths are dropped from the file list and listed as omitted", () => {
  const files = ["src/app.ts", ".env", "config/.env.local", "/home/u/.ssh/id_rsa", "keys/server.pem"];
  const { markdown, plain } = buildHandoffPrompt({ ...base, files });
  for (const out of [markdown, plain]) {
    assert.ok(out.includes("src/app.ts"));
    assert.ok(out.includes("omitted") || out.includes("Omitted") || out.includes("Left out"));
    assert.ok(out.includes(".env"), "omitted list names the dropped path");
    assert.ok(out.includes(".ssh"), "omitted list names the dropped path");
  }
  // The kept file is not in the omitted part; the .env path must not appear as a file bullet.
  assert.doesNotMatch(markdown, /^- \.env$/m);
  assert.doesNotMatch(markdown, /^- \/home\/u\/\.ssh\/id_rsa$/m);
  assert.doesNotMatch(plain, /^- \.env$/m);
});

test("no omitted section appears when no file is protected", () => {
  const { markdown, plain } = buildHandoffPrompt(base);
  assert.doesNotMatch(markdown, /omitted|left out/i);
  assert.doesNotMatch(plain, /omitted|left out/i);
});

test("empty files and constraints lists still produce a valid prompt", () => {
  const { markdown, plain } = buildHandoffPrompt({ title: "T", task: "Do it", files: [], constraints: [] });
  assert.ok(markdown.includes("Do it"));
  assert.ok(plain.includes("Do it"));
});
