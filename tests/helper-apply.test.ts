// What a helper's changes do to the project, and what undo gives back.

import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { runHelperTask } from "../packages/kernel/src/orchestrator.ts";
import type { HelperAdapter } from "../packages/kernel/src/helperRegistry.ts";
import { tempDir } from "./helpers.ts";

const script = "echo 'echo more' >> run.sh; printf 'new line\\n' >> prices.csv; echo done";
const adapter: HelperAdapter = {
  id: "stand-in", name: "Stand-in", family: "test", kind: "cli", command: "/bin/sh", installHint: "test only",
  jobFit: ["build"], strengths: [], readOnly: false, note: "test only", reviewGuard: "copy", timeoutMs: 30_000,
  buildArgs: () => ["-c", script], reviewArgs: () => ["-c", script],
};

test("an applied change keeps the file's permissions, and a file that isn't UTF-8 is left alone", async (t) => {
  const work = tempDir();
  const data = tempDir();
  const saved = process.env.FARADAY_NO_HELPER_SANDBOX;
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  t.after(() => {
    if (saved === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = saved;
    work.cleanup();
    data.cleanup();
  });
  writeFileSync(join(work.dir, "run.sh"), "#!/bin/sh\n");
  chmodSync(join(work.dir, "run.sh"), 0o750);
  const latin1 = Buffer.from("caf\xe9;2.50\n", "latin1");
  writeFileSync(join(work.dir, "prices.csv"), latin1);
  const result = await runHelperTask(adapter, { prompt: "x", mode: "build", workspacePath: work.dir, dataDir: data.dir });
  assert.equal(result.ok, true, result.detail);
  assert.deepEqual(result.appliedChanges.map((change) => change.path), ["run.sh"]);
  assert.equal(statSync(join(work.dir, "run.sh")).mode & 0o777, 0o750);
  assert.equal(readFileSync(join(work.dir, "run.sh"), "utf8"), "#!/bin/sh\necho more\n");
  assert.deepEqual(readFileSync(join(work.dir, "prices.csv")), latin1);
  assert.match(result.skipped.join(" "), /prices\.csv/);
});
