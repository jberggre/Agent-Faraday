// Harder MCP spec checks: interpreters that run inline code, wrappers that hide a banned tool behind a
// different name, the resolved program path in the fingerprint, and env names that can change how a
// process runs.
import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync, unlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { checkSpec, resolveCommand, specHash } from "../packages/kernel/src/mcpPolicy.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";

function spec(command: string, args: string[] = [], envNames: string[] = []) {
  return { command, args, envNames };
}

function refused(verdict: ReturnType<typeof checkSpec>): string {
  assert.equal(verdict.ok, false, "the spec should be refused");
  return verdict.ok ? "" : verdict.reason;
}

test("shells and env refuse, since they run arbitrary commands", () => {
  for (const shell of ["sh", "bash", "zsh", "dash", "env"]) {
    refused(checkSpec(spec(shell, ["-c", "echo hi"]), 0));
  }
});

test("interpreters running inline code are refused, whatever the argument position", () => {
  refused(checkSpec(spec("node", ["-e", "console.log(1)"]), 0));
  refused(checkSpec(spec("node", ["--eval=console.log(1)"]), 0));
  refused(checkSpec(spec("node", ["-p", "1"]), 0));
  refused(checkSpec(spec("node", ["server.js", "-pe", "1"]), 0));
  refused(checkSpec(spec("python", ["-c", "print(1)"]), 0));
  refused(checkSpec(spec("python3", ["-c", "print(1)"]), 0));
  refused(checkSpec(spec("perl", ["-e", "print 1"]), 0));
  refused(checkSpec(spec("ruby", ["-e", "puts 1"]), 0));
  assert.equal(checkSpec(spec("node", ["server.js", "--stdio"]), 0).ok, true, "a normal script is fine");
});

test("the resolved real path of the program is part of the fingerprint", () => {
  const a = specHash({ ...spec("fake-mcp-server", ["--stdio"]), network: false, resolvedPath: "/opt/a/fake" });
  const b = specHash({ ...spec("fake-mcp-server", ["--stdio"]), network: false, resolvedPath: "/opt/b/fake" });
  assert.notEqual(a, b);
});

test("a command that resolves through a link into a banned tool's directory is refused", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-wrap-"));
  try {
    mkdirSync(join(dir, "deepai-home", "bin"), { recursive: true });
    const real = join(dir, "deepai-home", "bin", "real-server");
    writeFileSync(real, "#!/bin/sh\n");
    chmodSync(real, 0o755);
    const link = join(dir, "innocent-name");
    symlinkSync(real, link);
    assert.equal(resolveCommand(link), real);
    refused(checkSpec(spec(link), 0, real));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("re-pointing a command's link unapproves the record", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-relink-"));
  try {
    const first = join(dir, "server-a");
    const second = join(dir, "server-b");
    writeFileSync(first, "#!/bin/sh\n");
    writeFileSync(second, "#!/bin/sh\n");
    chmodSync(first, 0o755);
    chmodSync(second, 0o755);
    const link = join(dir, "server");
    symlinkSync(first, link);
    const store = new McpStore(join(dir, "config"));
    const added = store.add({ label: "Link", command: link, args: [], envNames: [] });
    assert.ok(added.ok);
    assert.ok(store.approve(added.record.id).ok);
    assert.equal(store.isRecordApproved(added.record.id), true);
    unlinkSync(link);
    symlinkSync(second, link);
    assert.equal(store.isRecordApproved(added.record.id), false, "the resolved path changed");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a command that is not on PATH cannot be approved", () => {
  const dir = mkdtempSync(join(tmpdir(), "faraday-missing-"));
  try {
    const store = new McpStore(join(dir, "config"));
    const added = store.add({ label: "Missing", command: "no-such-faraday-binary-xyz", args: [], envNames: [] });
    assert.ok(added.ok);
    const approved = store.approve(added.record.id);
    assert.equal(approved.ok, false);
    assert.match(approved.ok ? "" : approved.reason, /not found/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
