// Live proof, with the real bwrap, that a helper sandbox cannot read a denied desktop profile while
// it can still read a sibling file. Gated: FARADAY_LIVE_SANDBOX=1. It touches only its own temp folder.
import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { helperSandboxArgs } from "../apps/sys/src/index.ts";

const SKIP = process.env.FARADAY_LIVE_SANDBOX === "1" ? false : "set FARADAY_LIVE_SANDBOX=1 to run the live bwrap check";
const SECRET = "FARADAY_PROFILE_SECRET_51c0";
const SIBLING = "FARADAY_SIBLING_OK_9e2d";

function fixture(): { root: string; data: string; secret: string; sibling: string } {
  const root = mkdtempSync(join(tmpdir(), "faraday-deny-live-"));
  const data = join(root, "data");
  const profile = join(data, "desktop", "profile");
  mkdirSync(profile, { recursive: true });
  const secret = join(profile, "Cookies");
  const sibling = join(data, "sibling.txt");
  writeFileSync(secret, SECRET);
  writeFileSync(sibling, SIBLING);
  return { root, data, secret, sibling };
}

function run(argv: string[]): { status: number | null; stdout: string; stderr: string } {
  const r = spawnSync("/usr/bin/bwrap", argv, { encoding: "utf8" });
  console.log(`[live] status=${r.status}\n[live] stdout:\n${r.stdout}[live] stderr:\n${r.stderr}`);
  return { status: r.status, stdout: r.stdout, stderr: r.stderr };
}

test("live: a sandboxed cat of the denied profile fails, the same cat of a sibling file succeeds", { skip: SKIP }, () => {
  const f = fixture();
  try {
    const script = `cat "${f.sibling}"; echo; echo ---; cat "${f.secret}"; echo "secret-exit=$?"`;
    const argv = helperSandboxArgs("/bin/sh", ["-c", script], { workspaceDir: f.root, denyPaths: [join(f.data, "desktop")] });
    const r = run(argv);
    assert.ok(r.stdout.includes(SIBLING), "the sibling file must be readable, or bwrap did not start");
    assert.equal(r.stdout.includes(SECRET), false, "the profile secret must not be readable");
    assert.match(r.stdout, /secret-exit=[1-9]/);

    // Control: without the deny list the same secret is readable, so the test can fail.
    const open = run(helperSandboxArgs("/bin/cat", [f.secret], { workspaceDir: f.root }));
    assert.ok(open.stdout.includes(SECRET));
  } finally {
    rmSync(f.root, { recursive: true, force: true });
  }
});

test("live: a denied symlink to the profile hides both the link and the real folder", { skip: SKIP }, () => {
  const f = fixture();
  try {
    const link = join(f.root, "profile-link");
    symlinkSync(join(f.data, "desktop"), link);
    const viaLink = join(link, "profile", "Cookies");
    const script = `cat "${f.sibling}"; echo; cat "${viaLink}"; cat "${f.secret}"; echo done`;
    const r = run(helperSandboxArgs("/bin/sh", ["-c", script], { workspaceDir: f.root, denyPaths: [link] }));
    assert.ok(r.stdout.includes(SIBLING));
    assert.ok(r.stdout.includes("done"));
    assert.equal(r.stdout.includes(SECRET), false);
  } finally {
    rmSync(f.root, { recursive: true, force: true });
  }
});
