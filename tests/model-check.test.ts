// The model check's own jobs: every check fails before the work and passes after the reference answer.
import test from "node:test";
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { fileURLToPath } from "node:url";
import { probeSandbox } from "@faraday/sys";
import { tempDir } from "./helpers.ts";

test("every model check job and its check behaves", async (t) => {
  if (!(await probeSandbox()).proven) return t.skip("no working sandbox here");
  const tmp = tempDir("faraday-model-check-");
  const script = fileURLToPath(new URL("../scripts/model-check/run.mjs", import.meta.url));
  const out = await new Promise<string>((done, fail) =>
    execFile(process.execPath, [script, "selftest", "--work", tmp.dir], { timeout: 180_000 }, (error, stdout) => (error ? fail(new Error(stdout || error.message)) : done(stdout))),
  );
  tmp.cleanup();
  assert.match(out, /every job and check behaves/);
});
