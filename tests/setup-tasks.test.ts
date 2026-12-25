import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { BENCH_TASKS, CATEGORIES } from "../packages/kernel/src/setup/tasks.ts";
import { tempDir } from "./helpers.ts";

function materialize(dir: string, files: Record<string, string>): void {
  for (const [name, content] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, name)), { recursive: true });
    writeFileSync(join(dir, name), content, "utf8");
  }
}

function grade(dir: string, check: string, reply: string | undefined): { passed: boolean; output: string } {
  writeFileSync(join(dir, "__check.mjs"), check, "utf8");
  if (reply !== undefined) writeFileSync(join(dir, "__reply.txt"), reply, "utf8");
  const result = spawnSync("node", ["__check.mjs"], { cwd: dir, encoding: "utf8", timeout: 20_000 });
  return { passed: result.status === 0, output: `${result.stdout}${result.stderr}`.trim() };
}

test("every category has at least four tasks", () => {
  for (const category of CATEGORIES) {
    assert.ok(BENCH_TASKS.filter((t) => t.category === category).length >= 4, category);
  }
});

test("task ids are unique", () => {
  assert.equal(new Set(BENCH_TASKS.map((t) => t.id)).size, BENCH_TASKS.length);
});

for (const task of BENCH_TASKS) {
  test(`task ${task.id}: fixture fails and reference passes`, () => {
    const original = tempDir();
    const fixed = tempDir();
    try {
      materialize(original.dir, task.files);
      const before = grade(original.dir, task.check, undefined);
      assert.equal(before.passed, false, `fixture should fail but passed\n${before.output}`);

      materialize(fixed.dir, task.files);
      materialize(fixed.dir, task.reference.files);
      const after = grade(fixed.dir, task.check, task.reference.reply);
      assert.equal(after.passed, true, `reference should pass\n${after.output}`);
    } finally {
      original.cleanup();
      fixed.cleanup();
    }
  });
}
