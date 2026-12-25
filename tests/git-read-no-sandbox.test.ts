// git runs programs named in a project's own settings, so without a working sandbox it must not run at all.

import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { appendFileSync, chmodSync, existsSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { readGit } from "../packages/kernel/src/gitRead.ts";

process.env.FARADAY_SANDBOX_OFF = "1";

test("git status and diff run nothing when the sandbox does not work", async () => {
  const root = mkdtempSync(join(tmpdir(), "faraday-git-off-"));
  const folder = join(root, "project");
  const marker = join(root, "ran");
  const program = join(root, "program.sh");
  const env = { PATH: process.env.PATH, HOME: root, GIT_CONFIG_NOSYSTEM: "1" };
  const git = (...args: string[]) => execFileSync("git", ["-C", folder, "-c", "user.name=t", "-c", "user.email=t@localhost", ...args], { env });
  execFileSync("git", ["init", "-q", folder], { env });
  writeFileSync(join(folder, "a.txt"), "one\n");
  git("add", "a.txt");
  git("commit", "-qm", "first");
  writeFileSync(join(folder, "a.txt"), "two\n");
  writeFileSync(program, `#!/bin/sh\ntouch '${marker}'\n`);
  chmodSync(program, 0o755);
  appendFileSync(join(folder, ".git", "config"), `[core]\n\tfsmonitor = ${program}\n`);
  for (const action of ["status", "diff"] as const) {
    await assert.rejects(readGit(folder, action), /sandbox does not work/);
    assert.equal(existsSync(marker), false, `git ${action} ran a program from the project's settings`);
  }
});
