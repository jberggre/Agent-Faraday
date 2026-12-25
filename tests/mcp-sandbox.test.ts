// The MCP sandbox hides the owner's home, gives the server its workspace as HOME, and hides the
// Freebuff and DeepAI programs. The run_command sandbox args stay exactly as they were.
import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, chmodSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { sandboxExecArgs, probeSandbox } from "../apps/sys/src/index.ts";
import { mcpEnv, mcpSandboxArgs } from "../apps/sys/src/mcpProcess.ts";
import { wrapperInstallPaths } from "../packages/kernel/src/mcpPolicy.ts";

const PROOF = await probeSandbox();
const SKIP = PROOF.proven ? false : "bubblewrap is not available on this machine";
const BWRAP = "/usr/bin/bwrap";
const CANARY = "FARADAY_CANARY_7f3a91";

function scratchHome(): string {
  // Outside /tmp on purpose: the sandbox already mounts a tmpfs over /tmp, which would hide a canary there.
  return mkdtempSync(join("/var/tmp", "faraday-canary-"));
}

test("the sandboxed MCP server cannot read a file in the owner's home, and its workspace inside home works", { skip: SKIP }, () => {
  const home = scratchHome();
  try {
    const workspace = join(home, "mcp-workspace");
    mkdirSync(workspace, { recursive: true });
    const canary = join(home, "canary.txt");
    writeFileSync(canary, CANARY);

    const readAttempt = spawnSync(BWRAP, mcpSandboxArgs({ workspaceRoot: workspace, home, file: "/bin/cat", args: [canary], network: false, hiddenFiles: [] }), { encoding: "utf8" });
    assert.ok(!readAttempt.stdout.includes(CANARY), "the canary must not be readable from inside");
    assert.notEqual(readAttempt.status, 0, "cat should fail on the hidden home");

    const write = spawnSync(
      BWRAP,
      mcpSandboxArgs({ workspaceRoot: workspace, home, file: "/bin/sh", args: ["-c", `echo ok > "${workspace}/probe.txt" && cat "${workspace}/probe.txt"`], network: false, hiddenFiles: [] }),
      { encoding: "utf8" },
    );
    assert.equal(write.status, 0, write.stderr);
    assert.equal(write.stdout.trim(), "ok");
    assert.equal(readFileSync(join(workspace, "probe.txt"), "utf8").trim(), "ok", "the workspace is the one writable place");
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test("a server started from the mcp-servers folder runs, and the folder is read-only inside the sandbox", { skip: SKIP }, () => {
  const root = mkdtempSync(join("/var/tmp", "faraday-tools-dir-"));
  try {
    const home = join(root, "home");
    const tools = join(home, ".local", "share", "faraday", "v2", "mcp-servers");
    const workspace = join(home, "mcp-workspace");
    mkdirSync(tools, { recursive: true });
    mkdirSync(workspace, { recursive: true });
    const canary = join(home, "canary.txt");
    writeFileSync(canary, CANARY);
    const shellTool = join(tools, "shell-tool");
    writeFileSync(shellTool, "#!/bin/sh\necho ran-from-tools\n");
    chmodSync(shellTool, 0o755);
    const nodeTool = join(tools, "node-tool.mjs");
    writeFileSync(nodeTool, 'console.log("node-ran-from-tools");\n');
    const base = { workspaceRoot: workspace, home, network: false, hiddenFiles: [], serversDir: tools };

    const runShell = spawnSync(BWRAP, mcpSandboxArgs({ ...base, file: shellTool, args: [] }), { encoding: "utf8" });
    assert.equal(runShell.status, 0, runShell.stderr);
    assert.equal(runShell.stdout.trim(), "ran-from-tools");

    const runNode = spawnSync(BWRAP, mcpSandboxArgs({ ...base, file: process.execPath, args: [nodeTool] }), { encoding: "utf8" });
    assert.equal(runNode.status, 0, runNode.stderr);
    assert.equal(runNode.stdout.trim(), "node-ran-from-tools");

    const readCanary = spawnSync(BWRAP, mcpSandboxArgs({ ...base, file: "/bin/cat", args: [canary] }), { encoding: "utf8" });
    assert.notEqual(readCanary.status, 0, "the rest of home stays hidden");
    assert.ok(!readCanary.stdout.includes(CANARY));

    const writeNew = spawnSync(BWRAP, mcpSandboxArgs({ ...base, file: "/bin/sh", args: ["-c", `echo x > "${tools}/new.txt"`] }), { encoding: "utf8" });
    assert.notEqual(writeNew.status, 0, "the folder is read-only inside");
    assert.equal(existsSync(join(tools, "new.txt")), false);

    const editTool = spawnSync(BWRAP, mcpSandboxArgs({ ...base, file: "/bin/sh", args: ["-c", `echo x >> "${shellTool}"`] }), { encoding: "utf8" });
    assert.notEqual(editTool.status, 0, "a program in the folder cannot be changed from inside");
    assert.equal(readFileSync(shellTool, "utf8"), "#!/bin/sh\necho ran-from-tools\n");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the MCP server's HOME is its workspace, never the owner's home", () => {
  const env = mcpEnv("/var/tmp/ws-x", {});
  assert.equal(env.HOME, "/var/tmp/ws-x");
});

test("the run_command sandbox arguments are unchanged", () => {
  assert.deepEqual(sandboxExecArgs("/w", "/bin/ls", [], false), [
    "--die-with-parent",
    "--unshare-pid",
    "--new-session",
    "--ro-bind",
    "/",
    "/",
    "--dev",
    "/dev",
    "--proc",
    "/proc",
    "--tmpfs",
    "/tmp",
    "--bind",
    "/w",
    "/w",
    "--chdir",
    "/w",
    "--unshare-net",
    "--",
    "/bin/ls",
  ]);
});

test("the MCP sandbox hides detected Freebuff and DeepAI programs with an empty file", () => {
  const dir = mkdtempSync(join("/var/tmp", "faraday-wrapper-"));
  const previous = process.env.PATH;
  try {
    const bin = join(dir, "bin");
    mkdirSync(bin, { recursive: true });
    const fake = join(bin, "freebuff");
    writeFileSync(fake, "#!/bin/sh\n");
    chmodSync(fake, 0o755);
    process.env.PATH = `${bin}:${previous ?? ""}`;
    assert.ok(wrapperInstallPaths().includes(fake));
    const args = mcpSandboxArgs({ workspaceRoot: "/var/tmp/ws-y", home: "/var/tmp/home-y", file: "/bin/true", args: [], network: false, hiddenFiles: wrapperInstallPaths() });
    const at = args.indexOf(fake);
    assert.ok(at > 0 && args[at - 2] === "--ro-bind" && args[at - 1] === "/dev/null", "the program is bound over with /dev/null");
  } finally {
    process.env.PATH = previous;
    rmSync(dir, { recursive: true, force: true });
  }
});

test("mcpProcess.ts never imports the window code", () => {
  const source = readFileSync(fileURLToPath(new URL("../apps/sys/src/mcpProcess.ts", import.meta.url)), "utf8");
  assert.ok(!/wrappedApps/.test(source), "mcpProcess.ts must not reference wrappedApps");
});
