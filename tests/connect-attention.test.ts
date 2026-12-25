import test from "node:test";
import assert from "node:assert/strict";
import { classifyOutput } from "../packages/kernel/src/connect/attention.ts";

test("ordinary text with no pattern does not need attention", () => {
  assert.deepEqual(classifyOutput("Reading src/app.ts\n", 0), { needsAttention: false, reason: null });
});

test("ANSI colour codes are stripped before matching", () => {
  assert.deepEqual(classifyOutput("\x1b[31mError:\x1b[0m boom", 0), { needsAttention: true, reason: "error" });
});

test("'Do you trust' asks for confirmation", () => {
  assert.deepEqual(classifyOutput("Do you trust the files in this folder?", 0), { needsAttention: true, reason: "confirm" });
});

test("'(y/n)' asks for confirmation", () => {
  assert.equal(classifyOutput("Overwrite config? (y/n)", 0).reason, "confirm");
});

test("'[Y/n]' asks for confirmation", () => {
  assert.equal(classifyOutput("Continue [Y/n] ", 0).reason, "confirm");
});

test("'Press Enter' asks for confirmation", () => {
  assert.equal(classifyOutput("Press Enter to continue", 0).reason, "confirm");
});

test("'Please log in' needs login", () => {
  assert.deepEqual(classifyOutput("Please log in to continue", 0), { needsAttention: true, reason: "login" });
});

test("'visit https://' needs login", () => {
  assert.deepEqual(classifyOutput("Open a browser and visit https://example.com/device", 0), {
    needsAttention: true,
    reason: "login",
  });
});

test("'Error:' is an error", () => {
  assert.equal(classifyOutput("Error: model not found", 0).reason, "error");
});

test("'Traceback' is an error", () => {
  assert.equal(classifyOutput("Traceback (most recent call last):", 0).reason, "error");
});

test("a shell prompt returning after output counts as done", () => {
  assert.deepEqual(classifyOutput("3 tests passed\nuser@host:~/proj$ ", 0), { needsAttention: true, reason: "done" });
});

test("silence of 30000 ms or more with no pattern is idle", () => {
  assert.deepEqual(classifyOutput("compiling", 30000), { needsAttention: true, reason: "idle" });
});

test("silence just under 30000 ms with no pattern is not idle", () => {
  assert.deepEqual(classifyOutput("compiling", 29999), { needsAttention: false, reason: null });
});

test("a pattern wins over idle when both apply", () => {
  assert.equal(classifyOutput("Error: boom", 60000).reason, "error");
});
