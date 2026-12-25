import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import type { ToolContext } from "../packages/kernel/src/tools.ts";
import { createTools } from "../packages/kernel/src/tools.ts";

function makeCtx(root: string): ToolContext {
  return {
    workspace: {
      id: "ws-test",
      name: "test",
      path: root,
      isGit: true,
      private: false,
      createdAt: Date.now(),
    },
    sessionId: "sess-test",
    runId: "run-test",
    privateMode: false,
    callbacks: {
      searchMemory: () => "",
      addMemory: () => "",
      draftMail: () => "",
      delegate: async () => "",
      subagent: async () => "",
      spawnBackground: async () => "",
      manageProcess: async () => "",
      askOwner: async () => "",
      updatePlan: () => "",
      webSearch: async () => "",
      gitInfo: async () => "",
      browserCheck: async () => "",
      monitorReport: () => "",
    },
  };
}

function getGitLogTool() {
  const tool = createTools().find((t) => t.name === "git_log");
  assert.ok(tool, "git_log tool should be registered");
  return tool;
}

test("git_log returns recent commits and clamps limit", async () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-git-log-"));
  try {
    const git = (...args: string[]) =>
      execFileSync("git", args, { cwd: dir, shell: false, stdio: "pipe" });

    git("init");
    git("config", "user.email", "test@example.com");
    git("config", "user.name", "Test User");

    for (const msg of ["first commit", "second commit", "third commit"]) {
      writeFileSync(join(dir, "file.txt"), `${msg}\n`);
      git("add", "file.txt");
      git("commit", "-m", msg);
    }

    const tool = getGitLogTool();
    assert.equal(tool.sideEffect, "none");

    const ctx = makeCtx(dir);

    const defAction = tool.action({}, ctx);
    assert.equal(defAction.kind, "read");
    assert.equal(defAction.risk, "low");
    assert.equal(defAction.preview.body, "git log --oneline -n 10");

    const allRes = await tool.run({}, ctx);
    assert.equal(allRes.ok, true);
    const allLines = allRes.output.split("\n").filter(Boolean);
    assert.equal(allLines.length, 3);
    assert.match(allLines[0], /third commit$/);
    assert.match(allLines[2], /first commit$/);

    const twoRes = await tool.run({ limit: 2 }, ctx);
    assert.equal(twoRes.ok, true);
    assert.equal(twoRes.output.split("\n").filter(Boolean).length, 2);

    const lowAction = tool.action({ limit: 0 }, ctx);
    assert.equal(lowAction.preview.body, "git log --oneline -n 1");
    const lowRes = await tool.run({ limit: 0 }, ctx);
    assert.equal(lowRes.ok, true);
    assert.equal(lowRes.output.split("\n").filter(Boolean).length, 1);

    const highAction = tool.action({ limit: 999 }, ctx);
    assert.equal(highAction.preview.body, "git log --oneline -n 50");
    const highRes = await tool.run({ limit: 999 }, ctx);
    assert.equal(highRes.ok, true);
    assert.equal(highRes.output.split("\n").filter(Boolean).length, 3);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("git_log returns ok: false in a non-git directory", async () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-non-git-"));
  try {
    const tool = getGitLogTool();
    const res = await tool.run({}, makeCtx(dir));
    assert.equal(res.ok, false);
    assert.ok(res.output.length > 0);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("git_log does not leak FARADAY_TOKEN to git subprocess", async () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-git-log-env-"));
  const prevToken = process.env.FARADAY_TOKEN;
  const prevPath = process.env.PATH;
  // Inside the project, because the sandbox shows commands no other temporary folder.
  const binDir = mkdtempSync(join(dir, "fake-git-"));
  try {
    const fakeGit = join(binDir, "git");
    writeFileSync(fakeGit, "#!/bin/sh\necho \"TOKEN=${FARADAY_TOKEN:-}\"\n", { mode: 0o755 });
    process.env.FARADAY_TOKEN = "super-secret-token";
    process.env.PATH = `${binDir}:${prevPath ?? ""}`;

    const tool = getGitLogTool();
    const res = await tool.run({}, makeCtx(dir));
    assert.equal(res.ok, true);
    assert.equal(res.output, "TOKEN=");
  } finally {
    if (prevToken === undefined) delete process.env.FARADAY_TOKEN;
    else process.env.FARADAY_TOKEN = prevToken;
    if (prevPath === undefined) delete process.env.PATH;
    else process.env.PATH = prevPath;
    rmSync(dir, { recursive: true, force: true });
    rmSync(binDir, { recursive: true, force: true });
  }
});
