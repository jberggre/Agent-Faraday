// What the link button leaves behind: the sign-in files stay out of reach of a model, and sign-in text is not kept.
import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { join } from "node:path";
import { redactSignIn } from "../packages/kernel/src/connect/redact.ts";
import { computerLinkHost } from "../packages/kernel/src/connect/linkHost.ts";
import { helperProgram, helperSandbox, runHelperTask } from "../packages/kernel/src/orchestrator.ts";
import { includeVendorFolder } from "../packages/kernel/src/connect/linkHost.ts";
import { runExec } from "@faraday/sys";
import { copyWorkspaceFiltered } from "../packages/kernel/src/helperCopy.ts";
import { policyOf } from "../packages/kernel/src/fenceFloor.ts";
import { judgeCall, mayShow, strictReach } from "../packages/kernel/src/reachRun.ts";
import { commandArgs, probeSandbox } from "../apps/sys/src/index.ts";
import { mcpSandboxArgs } from "../apps/sys/src/mcpProcess.ts";
import { Store } from "../packages/kernel/src/store.ts";

const SANDBOX = (await probeSandbox()).proven;
const home = mkdtempSync("/var/tmp/link-home-");
const realHome = process.env.HOME;
process.env.HOME = home;
process.env.FARADAY_HOME = join(home, ".local/share/faraday/v2");
test.after(() => {
  process.env.HOME = realHome;
  rmSync(home, { recursive: true, force: true });
});
function put(path: string, text = "x", mode?: number): string {
  const full = join(home, path);
  mkdirSync(join(full, ".."), { recursive: true });
  writeFileSync(full, text);
  if (mode) chmodSync(full, mode);
  return full;
}
const AGY_FILE = ".gemini/antigravity-cli/token.json";
const SIGN_INS = [AGY_FILE, ".gemini/oauth_creds.json", ".claude/.credentials.json", ".claude.json"];
for (const file of SIGN_INS) put(file, "SIGNINVALUE");
put("notes.txt", "plain");

test("a project that is the home folder does not give a model the helpers' sign-in files", () => {
  for (const file of SIGN_INS) {
    const call = judgeCall(home, "fs_read", { path: file }, strictReach());
    assert.equal(call?.verdict?.verdict, "deny", `${file}: ${JSON.stringify(call?.verdict)}`);
    assert.equal(mayShow(home, join(home, file)), false, file);
  }
  assert.equal(mayShow(home, join(home, "notes.txt")), true);
});

test("a command in such a project does not see them either", { skip: !SANDBOX }, () => {
  const args = commandArgs(home, `cat ${SIGN_INS.join(" ")} notes.txt 2>/dev/null; true`, false);
  const out = execFileSync("/usr/bin/bwrap", args, { encoding: "utf8" });
  assert.match(out, /plain/);
  assert.doesNotMatch(out, /SIGNINVALUE/);
});

test("the copy a helper gets of such a project leaves them out", () => {
  const copy = copyWorkspaceFiltered(home, policyOf({ checks: false, keywords: [] }), { fenceContent: false });
  try {
    for (const file of SIGN_INS) assert.equal(existsSync(join(copy.dest, file)), false, file);
    assert.ok(existsSync(join(copy.dest, "notes.txt")));
  } finally {
    rmSync(copy.dest, { recursive: true, force: true });
  }
});

test("the desktop app's program folder is not followed out of its place", () => {
  put("private/diary.txt");
  mkdirSync(join(home, ".config/Claude"), { recursive: true });
  symlinkSync(join(home, "private"), join(home, ".config/Claude/claude-code"));
  const spec = helperSandbox(join(home, "w"), "/bin/true", process.env.FARADAY_HOME, "claude")!;
  assert.ok(!spec.roBinds!.some((path) => path.endsWith("claude-code")), spec.roBinds!.join(" "));
});

test("a relative folder on PATH is never where a program is taken from", () => {
  const before = { path: process.env.PATH, cwd: process.cwd() };
  put("project/agy", "#!/bin/sh\n", 0o755);
  try {
    process.chdir(join(home, "project"));
    process.env.PATH = ".";
    const host = computerLinkHost({ dataDir: home, proven: () => false, lastNote: () => undefined, check: async () => ({ ok: true, detail: "" }) });
    assert.equal(host.find("agy"), null);
  } finally {
    process.chdir(before.cwd);
    process.env.PATH = before.path;
  }
});

const LINK = "https://accounts.google.com/o/oauth2/auth?client_id=107100-abc\n03ep.apps.googleusercontent.com&code_challenge=SECRETCHALLENGE&state=SECRETSTATE\nPaste it below";

test("an address broken over lines and a code with a label are cut out", () => {
  const out = redactSignIn(`${LINK}\nEnter the code: WDJB-MJHT`);
  for (const secret of ["SECRETCHALLENGE", "SECRETSTATE", "03ep.apps", "WDJB-MJHT"]) assert.ok(!out.includes(secret), out);
  assert.match(out, /Paste it below/);
  assert.equal(redactSignIn("see https://example.com/login\nThen run npm test."), "see [sign-in address removed]\nThen run npm test.");
});

test("what a helper says in a job it could not sign in for is cleaned", async () => {
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  const bin = put("standin/helper", "#!/bin/sh\necho 'Authentication required. Please visit the URL to log in:'\necho 'https://claude.ai/oauth/authorize?state=SECRETSTATE'\nexit 1\n", 0o755);
  mkdirSync(join(home, "job"), { recursive: true });
  try {
    const adapter = { id: "claude", name: "Stand-in", command: bin, reviewArgs: () => ["x"], buildArgs: () => ["x"], timeoutMs: 10_000, reviewGuard: "flags" } as unknown as Parameters<typeof runHelperTask>[0];
    const result = await runHelperTask(adapter, { prompt: "look", mode: "review", workspacePath: join(home, "job") });
    for (const text of [result.output, result.stdout, result.stderr, result.detail ?? ""]) assert.ok(!text.includes("SECRETSTATE"), text);
    assert.match(result.output, /Authentication required/);
  } finally {
    delete process.env.FARADAY_NO_HELPER_SANDBOX;
  }
});

test("cleaning old records leaves them readable", () => {
  const store = new Store(join(home, "clean.db"));
  store.setMeta("passports", JSON.stringify({ a: { reason: "bad token: abc123" }, b: { reason: LINK } }));
  store.cleanHelperText(redactSignIn);
  const after = JSON.parse(store.getMeta("passports")!) as { a: { reason: string }; b: { reason: string } };
  assert.ok(!after.a.reason.includes("abc123"));
  assert.ok(!after.b.reason.includes("SECRETSTATE"));
});

test("installer output is cleaned before it is shortened", async () => {
  const before = process.env.PATH;
  // A stand-in curl, first on PATH: nothing is fetched.
  const filler = "y".repeat(1420);
  put("fake/curl", `#!/bin/sh\necho "echo 'https://claude.ai/oauth/authorize?zz=1&state=SECRETSTATE&pad=${"p".repeat(100)}'; echo ${filler}; exit 1"\n`, 0o755);
  try {
    process.env.PATH = `${join(home, "fake")}:/usr/bin:/bin`;
    const host = computerLinkHost({ dataDir: home, proven: () => false, lastNote: () => undefined, check: async () => ({ ok: true, detail: "" }) });
    assert.equal(host.find("claude"), null);
    assert.equal(execFileSync("/bin/sh", ["-c", "command -v curl"], { encoding: "utf8" }).trim(), join(home, "fake/curl"));
    const { output } = await host.install("claude", new AbortController().signal);
    assert.ok(!output.includes("ppppp") && !output.includes("SECRETSTATE"), output.slice(0, 200));
  } finally {
    process.env.PATH = before;
  }
});

test("an MCP server working in such a project does not see them", { skip: !SANDBOX }, () => {
  const args = mcpSandboxArgs({ workspaceRoot: home, home, serversDir: "", hiddenFiles: [], file: "/bin/sh", args: ["-c", `cat ${SIGN_INS.join(" ")} notes.txt 2>/dev/null; true`], network: false });
  const out = execFileSync("/usr/bin/bwrap", args, { encoding: "utf8" });
  assert.match(out, /plain/);
  assert.doesNotMatch(out, /SIGNINVALUE/);
});

test("shut-in Claude cannot swap the program the owner's `claude` leads to", async () => {
  const versions = join(home, ".local/share/claude/versions");
  mkdirSync(versions, { recursive: true });
  writeFileSync(join(versions, "1.0"), "real\n");
  const workspace = mkdtempSync("/var/tmp/link-work-");
  const spec = helperSandbox(workspace, "/bin/sh", process.env.FARADAY_HOME, "claude")!;
  const script = `mv "${versions}" "${versions}.old"; mkdir "${versions}"; echo planted > "${versions}/1.0"; echo planted > "${versions}/9.9"; true`;
  await runExec({ file: "/bin/sh", args: ["-c", script], cwd: workspace, sandbox: spec, env: { PATH: "/usr/bin:/bin", HOME: home } });
  assert.equal(readFileSync(join(versions, "1.0"), "utf8"), "real\n");
  assert.equal(existsSync(join(versions, "9.9")), false);
  rmSync(workspace, { recursive: true, force: true });
});

test("an installed claude wins, and nothing else in that folder goes ahead of the system's programs", () => {
  const bin = join(home, ".local/bin");
  mkdirSync(bin, { recursive: true });
  for (const name of ["claude", "git"]) writeFileSync(join(bin, name), "#!/bin/sh\n", { mode: 0o755 });
  const before = process.env.PATH;
  process.env.PATH = "/usr/bin:/bin";
  try {
    includeVendorFolder();
    assert.equal(process.env.PATH, `/usr/bin:/bin:${bin}`);
    assert.equal(helperProgram("claude"), join(bin, "claude"));
    assert.equal(helperProgram("git"), "git");
  } finally {
    process.env.PATH = before;
  }
});
