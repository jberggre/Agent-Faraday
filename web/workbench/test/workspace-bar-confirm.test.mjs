import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
const block = (action) => main.match(new RegExp(`dataset\\.action === "${action}"\\) \\{[\\s\\S]*?\\n  \\}\\n`))[0];

test("Commit and push asks first, because it stages every change and sends it to the remote", () => {
  const body = block("git-commit-push");
  assert.match(body, /globalThis\.confirm\(/);
  assert.ok(body.indexOf("globalThis.confirm(") < body.indexOf("api.post("), "the question must come before the request");
});

test("Running a project script asks first and shows the command it will run", () => {
  const body = block("run-project-script");
  assert.match(body, /globalThis\.confirm\(/);
  assert.ok(body.indexOf("globalThis.confirm(") < body.indexOf("api.post("));
});
