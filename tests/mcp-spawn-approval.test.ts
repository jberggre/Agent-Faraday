// spawnMcpProcess checks the approval itself: the hash it recomputes from the spec, network flag and
// resolved program must match the approved hash, or nothing starts, whatever called it.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, symlinkSync, unlinkSync, writeFileSync, chmodSync } from "node:fs";
import { join } from "node:path";
import { approvalFacts } from "../packages/kernel/src/mcpPolicy.ts";
import { spawnMcpProcess } from "../apps/sys/src/mcpProcess.ts";
import type { SandboxProbe } from "../apps/sys/src/index.ts";

const UNPROVEN = { proven: false, detail: "test proof" } as SandboxProbe;
// A passing proof, so the approval check is what refuses in the first two tests. Nothing is spawned in them.
const PROVEN = { proven: true, detail: "test proof" } as SandboxProbe;

function scratch(): string {
  return mkdtempSync(join("/var/tmp", "faraday-approval-"));
}

test("spawn refuses a spec whose approved hash does not match, and starts nothing", () => {
  const dir = scratch();
  try {
    assert.throws(
      () =>
        spawnMcpProcess(
          { command: process.execPath, args: ["--stdio"], envNames: [] },
          { workspaceRoot: dir, passEnv: {}, proof: PROVEN, approvedHash: "0".repeat(64) },
        ),
      /not the approved command/,
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("spawn refuses when the command was re-pointed after approval", () => {
  const dir = scratch();
  try {
    const first = join(dir, "server-a");
    const second = join(dir, "server-b");
    writeFileSync(first, "#!/bin/sh\n");
    writeFileSync(second, "#!/bin/sh\n");
    chmodSync(first, 0o755);
    chmodSync(second, 0o755);
    const link = join(dir, "server");
    symlinkSync(first, link);
    const spec = { command: link, args: [], envNames: [] };
    const approved = approvalFacts({ ...spec, network: false }).hash;
    unlinkSync(link);
    symlinkSync(second, link);
    assert.throws(
      () => spawnMcpProcess(spec, { workspaceRoot: dir, passEnv: {}, proof: PROVEN, approvedHash: approved }),
      /not the approved command/,
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("spawn passes the approval check when the hash matches, and then reaches the sandbox proof", () => {
  const dir = scratch();
  try {
    const spec = { command: process.execPath, args: ["--stdio"], envNames: [] };
    const approved = approvalFacts({ ...spec, network: false }).hash;
    assert.throws(
      () => spawnMcpProcess(spec, { workspaceRoot: dir, passEnv: {}, proof: UNPROVEN, approvedHash: approved }),
      /not proven/,
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
