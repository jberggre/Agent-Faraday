import test from "node:test";
import assert from "node:assert/strict";
import { homedir } from "node:os";
import { wrapInSandbox, denyProfile, type SandboxSpec } from "../packages/kernel/src/desktop/sandbox.ts";

const PROFILE = "/var/lib/faraday-test/data/desktop/profiles/example-site";
const BUS_SOCKET = "/var/lib/faraday-test/data/desktop/bus.sock";
const DRIVER = ["node", "driver.js", "--site", "example-site"];

function binds(args: string[], flag: "--bind" | "--ro-bind"): string[] {
  const out: string[] = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === flag) out.push(args[i + 1]);
  }
  return out;
}

test("the wrapped command starts with bwrap, keeps the PID namespace, and ends with the driver", () => {
  const out = wrapInSandbox(DRIVER, { profileDir: PROFILE, display: ":99", bindRO: [BUS_SOCKET] });
  assert.equal(out[0], "bwrap");
  assert.ok(out.includes("--unshare-pid"));
  assert.ok(out.includes("--die-with-parent"));
  const sep = out.indexOf("--");
  assert.ok(sep > 0);
  assert.deepEqual(out.slice(sep + 1), DRIVER);
});

test("the only writable user path is the site profile and the one X socket for :99", () => {
  const out = wrapInSandbox(DRIVER, { profileDir: PROFILE, display: ":99", bindRO: [] });
  assert.deepEqual(binds(out, "--bind").sort(), [PROFILE, "/tmp/.X11-unix/X99"].sort());
});

test("the X socket bind is the single socket file, never the whole X11 folder", () => {
  const out = wrapInSandbox(DRIVER, { profileDir: PROFILE, display: ":99", bindRO: [] });
  assert.equal(binds(out, "--bind").includes("/tmp/.X11-unix"), false);
});

test("the user's home folder is never bound, read-only or writable", () => {
  const home = homedir();
  const out = wrapInSandbox(DRIVER, { profileDir: PROFILE, display: ":99", bindRO: [BUS_SOCKET] });
  assert.equal(out.includes(home), false);
  for (const arg of out) {
    assert.notEqual(arg, home);
    assert.notEqual(arg, `${home}/`);
  }
});

test("read-only paths from the caller are bound read-only, and nothing else is", () => {
  const out = wrapInSandbox(DRIVER, { profileDir: PROFILE, display: ":99", bindRO: [BUS_SOCKET] });
  assert.deepEqual(binds(out, "--ro-bind").filter((p) => p === BUS_SOCKET), [BUS_SOCKET]);
});

test("the real desktop display :1 is refused", () => {
  assert.throws(() => wrapInSandbox(DRIVER, { profileDir: PROFILE, display: ":1", bindRO: [] }), /real desktop/);
});

test("a display that is not :N, or a relative profile folder, is refused", () => {
  assert.throws(() => wrapInSandbox(DRIVER, { profileDir: PROFILE, display: "99", bindRO: [] }), RangeError);
  assert.throws(
    () => wrapInSandbox(DRIVER, { profileDir: "profiles/site", display: ":99", bindRO: [] }),
    RangeError,
  );
});

test("denyProfile adds the profile root to the helper's denied paths without changing the input", () => {
  const base: SandboxSpec = { workspaceDir: "/var/lib/faraday-test/work", rwBinds: ["/var/lib/faraday-test/auth"] };
  const next = denyProfile(base, "/var/lib/faraday-test/data/desktop/profiles");
  assert.deepEqual(next.denyPaths, ["/var/lib/faraday-test/data/desktop/profiles"]);
  assert.equal(base.denyPaths, undefined);
  assert.equal(next.workspaceDir, base.workspaceDir);
});

test("denyProfile removes the profile root from any bind the helper already had", () => {
  const root = "/var/lib/faraday-test/data/desktop/profiles";
  const base: SandboxSpec = { workspaceDir: "/w", rwBinds: [root], roBinds: [root, "/etc/ssl"] };
  const next = denyProfile(base, root);
  assert.deepEqual(next.rwBinds, []);
  assert.deepEqual(next.roBinds, ["/etc/ssl"]);
  assert.deepEqual(next.denyPaths, [root]);
});

test("denyProfile also removes binds of a folder inside the profile root", () => {
  const root = "/var/lib/faraday-test/data/desktop/profiles";
  const base: SandboxSpec = { workspaceDir: "/w", rwBinds: [`${root}/example-site`], roBinds: [`${root}/other`, "/etc/ssl"] };
  const next = denyProfile(base, root);
  assert.deepEqual(next.rwBinds, []);
  assert.deepEqual(next.roBinds, ["/etc/ssl"]);
});

test("denyProfile does not treat a sibling folder with the same prefix as inside the root", () => {
  const root = "/var/lib/faraday-test/data/desktop/profiles";
  const sibling = `${root}-archive`;
  const next = denyProfile({ workspaceDir: "/w", rwBinds: [sibling] }, root);
  assert.deepEqual(next.rwBinds, [sibling]);
});

test("denyProfile does not duplicate a path it already denies", () => {
  const root = "/var/lib/faraday-test/data/desktop/profiles";
  const once = denyProfile({ workspaceDir: "/w" }, root);
  const twice = denyProfile(once, root);
  assert.deepEqual(twice.denyPaths, [root]);
});
