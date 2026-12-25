// The helper sandbox masks every denied path after the root bind and after every other bind, so a
// helper CLI cannot read the virtual desktop's browser profile. These tests read the bwrap argv only.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { dataDirDenyPaths, denyMaskArgs, helperSandboxArgs } from "../apps/sys/src/index.ts";
import { mcpSandboxArgs } from "../apps/sys/src/mcpProcess.ts";
import { helperSandbox } from "../packages/kernel/src/orchestrator.ts";
import { buildSessionSpec } from "../packages/kernel/src/desktop/sessionSpec.ts";

function scratch(): string {
  return mkdtempSync(join(tmpdir(), "faraday-deny-"));
}

/** Index of the triple [flag, a, b] or pair [flag, a] in argv, or -1. */
function indexOfSeq(argv: string[], seq: string[]): number {
  for (let i = 0; i + seq.length <= argv.length; i++) {
    if (seq.every((s, j) => argv[i + j] === s)) return i;
  }
  return -1;
}

test("a denied folder is masked with a tmpfs and a denied file with /dev/null", () => {
  const root = scratch();
  try {
    const dir = join(root, "desktop");
    const file = join(root, "cookie.txt");
    mkdirSync(dir);
    writeFileSync(file, "x");
    assert.deepEqual(denyMaskArgs([dir, file]), ["--tmpfs", dir, "--ro-bind", "/dev/null", file]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a denied path that does not exist is skipped", () => {
  const root = scratch();
  try {
    assert.deepEqual(denyMaskArgs([join(root, "missing")]), []);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a denied symlink is resolved and its real target is masked (bwrap refuses a symlink as a mount point)", () => {
  const root = scratch();
  try {
    const real = join(root, "elsewhere", "profile");
    mkdirSync(real, { recursive: true });
    const link = join(root, "desktop");
    symlinkSync(real, link);
    const out = denyMaskArgs([link]);
    assert.deepEqual(out, ["--tmpfs", real]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a dangling symlink is refused rather than skipped", () => {
  const root = scratch();
  try {
    const link = join(root, "desktop");
    symlinkSync(join(root, "gone"), link);
    assert.throws(() => denyMaskArgs([link]), /dangling/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a relative denied path is refused", () => {
  assert.throws(() => denyMaskArgs(["desktop"]), RangeError);
});

test("the helper mask comes after the root bind and after every other bind, even a bind of its parent", () => {
  const root = scratch();
  try {
    const desktop = join(root, "data", "desktop");
    mkdirSync(desktop, { recursive: true });
    const work = join(root, "work");
    mkdirSync(work);
    const argv = helperSandboxArgs("/bin/cat", ["x"], {
      workspaceDir: work,
      rwBinds: [join(root, "data")],
      roBinds: [root],
      denyPaths: [desktop],
    });
    const mask = indexOfSeq(argv, ["--tmpfs", desktop]);
    assert.ok(mask > 0, "the mask is present");
    assert.ok(mask > indexOfSeq(argv, ["--ro-bind", "/", "/"]));
    assert.ok(mask > indexOfSeq(argv, ["--bind", work, work]));
    assert.ok(mask > indexOfSeq(argv, ["--bind", join(root, "data"), join(root, "data")]));
    assert.ok(mask > indexOfSeq(argv, ["--ro-bind", root, root]));
    assert.ok(mask < argv.indexOf("--"));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a helper spec without denyPaths gives the same argv as before", () => {
  const argv = helperSandboxArgs("/bin/echo", ["hi"], { workspaceDir: "/w", rwBinds: ["/a"], roBinds: ["/b"] });
  assert.deepEqual(argv, [
    "--die-with-parent", "--unshare-pid", "--new-session",
    "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
    "--bind", "/w", "/w", "--bind", "/a", "/a", "--ro-bind", "/b", "/b",
    "--chdir", "/w", "--", "/bin/echo", "hi",
  ]);
});

test("the kernel's helper sandbox denies <dataDir>/desktop and sensitive dataDir paths", () => {
  const root = scratch();
  const saved = process.env.FARADAY_NO_HELPER_SANDBOX;
  delete process.env.FARADAY_NO_HELPER_SANDBOX;
  try {
    const dataDir = join(root, "data");
    const spec = helperSandbox(join(root, "copy"), "faraday-no-such-helper", dataDir);
    assert.ok(spec);
    assert.deepEqual(spec.denyPaths, dataDirDenyPaths(dataDir));
    for (const p of [...(spec.rwBinds ?? []), ...(spec.roBinds ?? [])]) {
      assert.equal(p.startsWith(join(dataDir, "desktop")), false, `bind ${p} reaches into the denied root`);
    }
  } finally {
    if (saved !== undefined) process.env.FARADAY_NO_HELPER_SANDBOX = saved;
    rmSync(root, { recursive: true, force: true });
  }
});

test("the desktop session's profile sits inside the denied root, and display :1 is still refused", () => {
  const dataDir = "/var/lib/faraday-test/data";
  const viewerSocket = `${dataDir}/desktop/viewer.sock`;
  assert.throws(() => buildSessionSpec({ dataDir, display: 1, viewerSocket }), /real desktop/);
  const spec = buildSessionSpec({ dataDir, display: 99, viewerSocket });
  assert.ok(spec.authFile.startsWith(`${dataDir}/desktop/`));
});

test("the MCP sandbox masks a denied path outside home and /tmp after its binds", () => {
  const root = mkdtempSync(join("/var/tmp", "faraday-deny-"));
  try {
    const desktop = join(root, "desktop");
    mkdirSync(desktop);
    const work = join(root, "ws");
    mkdirSync(work);
    const argv = mcpSandboxArgs({ workspaceRoot: work, home: "/nonexistent-home", file: "/bin/true", args: [], network: false, hiddenFiles: [], denyPaths: [desktop] });
    const mask = indexOfSeq(argv, ["--tmpfs", desktop]);
    assert.ok(mask > indexOfSeq(argv, ["--bind", work, work]));
    assert.ok(mask < argv.indexOf("--"));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
