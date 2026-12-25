// One-button linking of Claude Code and Antigravity: what the button does in each case, what is saved, and who may press it.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { redactSignIn } from "../packages/kernel/src/connect/redact.ts";
import { HelperLinker, type LinkHost, type LinkCheck } from "../packages/kernel/src/connect/link.ts";
import { terminalArgv, signInCommand, closeSignInWindow, signInWindowState } from "../packages/kernel/src/connect/terminal.ts";
import { proveHelper, runHelperTask } from "../packages/kernel/src/orchestrator.ts";
import { getHelperAdapter } from "../packages/kernel/src/helperRegistry.ts";
import { FaradayService } from "../packages/kernel/src/service.ts";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { includeVendorFolder } from "../packages/kernel/src/connect/linkHost.ts";
import { helperProgram } from "../packages/kernel/src/orchestrator.ts";
import { tempDir } from "./helpers.ts";

// The owner may have a real `claude` in their home folder, which wins over PATH. These tests get an empty home of their own,
// so only their stand-ins are ever run.
const realHome = process.env.HOME;
const emptyHome = tempDir("link-empty-home-");
process.env.HOME = emptyHome.dir;
test.after(() => {
  process.env.HOME = realHome;
  emptyHome.cleanup();
});

const GOOGLE = "https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=123456-made-up.apps.googleusercontent.com&code_challenge=abc123&state=xyz";

test("sign-in addresses, codes and tokens are cut out of anything kept or shown", () => {
  const said = `Authentication required. Please visit the URL to log in:\n${GOOGLE}\nCode: 4/0AbCdEfGhIjKlMnOpQrStUvWx token ${"ya29." + "a0AfH6SMB".padEnd(24, "a")} refresh ${"1//" + "0g".padEnd(24, "b")} key ${"sk-ant-" + "api03-".padEnd(32, "c")} jwt ${["eyJhbGciOi", "eyJzdWIiOi", "SflKxwRJSM"].join(".")}`;
  const out = redactSignIn(said);
  for (const secret of ["accounts.google.com/o", "client_id", "code_challenge", "4/0AbCd", "ya29.", "1//0g", "sk-ant-", "eyJhbGci"]) assert.ok(!out.includes(secret), `${secret} stayed in: ${out}`);
  assert.match(out, /Authentication required/);
  const cut = redactSignIn(`visit https://claude.ai/oauth/authorize?code=true&client_i … (638 more characters)`);
  assert.ok(!cut.includes("oauth/authorize"), cut);
  assert.equal(redactSignIn("See https://code.claude.com/docs/en/setup for help."), "See https://code.claude.com/docs/en/setup for help.");
});

// ---------------------------------------------------------------------------
// The button, with a pretend computer.

interface World { found: boolean; signedIn: boolean | null; checks: LinkCheck[]; calls: string[]; opened: boolean; installOk: boolean; refusal: string | null; proven: boolean; occupied: boolean; closes: boolean; window: "open" | "finished" | "closed"; saved: number }

function world(over: Partial<World> = {}): { w: World; linker: HelperLinker; tick: () => Promise<void> } {
  const w: World = { found: true, signedIn: true, checks: [{ ok: true, detail: "fine" }], calls: [], opened: true, occupied: false, closes: true, window: "open", saved: 0, installOk: true, refusal: null, proven: false, ...over };
  let clock = 0;
  const host: LinkHost = {
    refusal: async () => w.refusal,
    find: () => (w.found ? "/home/u/.local/bin/x" : null),
    install: async () => { w.calls.push("install"); if (w.installOk) w.found = true; return { ok: w.installOk, output: `installer said ${GOOGLE}` }; },
    signedIn: async () => w.signedIn,
    openSignIn: async () => { w.calls.push("window"); return w.opened; },
    signInWindow: () => w.window,
    signInSaved: () => w.saved,
    closeSignIn: () => { w.calls.push("close"); return w.closes; },
    target: (id) => ({ path: `/srv/new/.local/bin/${id}`, exists: w.occupied }),
    check: async () => { w.calls.push("check"); const next = w.checks.length > 1 ? w.checks.shift()! : w.checks[0]; if (next.ok) w.proven = true; return next; },
    proven: () => w.proven,
    lastNote: () => undefined,
    pause: async (ms) => { if (ms > 60_000) return new Promise<void>(() => {}); clock += 5_000; await new Promise((r) => setImmediate(r)); },
    now: () => clock,
  };
  const linker = new HelperLinker(host);
  return { w, linker, tick: () => linker.settled("claude") };
}

test("installed and signed in: one press checks and is ready", async () => {
  const { w, linker, tick } = world();
  linker.start("claude", {});
  assert.equal(linker.status("claude").step, "checking");
  await tick();
  assert.equal(linker.status("claude").result, "ready");
  assert.deepEqual(w.calls, ["check"]);
});

test("not installed: nothing is installed without the press that shows the command", async () => {
  const { w, linker, tick } = world({ found: false });
  assert.equal(linker.status("claude").result, "not_installed");
  assert.equal(linker.status("claude").installCommand, "curl -fsSL https://claude.ai/install.sh | bash");
  assert.equal(linker.status("agy").installCommand, "curl -fsSL https://antigravity.google/cli/install.sh | bash");
  linker.start("claude", {});
  await tick();
  assert.deepEqual(w.calls, []);
  assert.equal(linker.status("claude").result, "not_installed");
});

test("not installed: install, sign in and check follow on by themselves", async () => {
  const { w, linker, tick } = world({ found: false, signedIn: false });
  let asked = 0;
  (linker as unknown as { host: LinkHost }).host.signedIn = async () => ++asked > 2;
  linker.start("claude", { install: true });
  await tick();
  assert.equal(linker.status("claude").result, "ready");
  assert.deepEqual(w.calls, ["install", "window", "check"]);
});

test("an install that fails stops there, and its output is kept without addresses", async () => {
  const { w, linker, tick } = world({ found: false, installOk: false });
  linker.start("claude", { install: true });
  await tick();
  const status = linker.status("claude");
  assert.equal(status.result, "failed");
  assert.match(status.message, /could not be installed/i);
  assert.ok(status.details && !status.details.includes("client_id"), status.details);
  assert.deepEqual(w.calls, ["install"]);
});

const NEEDS: LinkCheck = { ok: false, problem: "needs_sign_in", detail: `Authentication required ${GOOGLE}` };
const turns = async (n = 20) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };

test("Antigravity: waiting costs nothing; its saved sign-in appearing runs one check", async () => {
  const { w, linker } = world({ signedIn: null, checks: [NEEDS, { ok: true, detail: "fine" }] });
  linker.start("agy", {});
  await turns();
  assert.equal(linker.status("agy").step, "signing_in");
  assert.deepEqual(w.calls, ["check", "window"], "no check runs just because time passes");
  assert.match(linker.status("agy").message, /If the browser shows a code, paste it into the window that opened and press Enter\./);
  w.saved = 100;
  await linker.settled("agy");
  assert.equal(linker.status("agy").result, "ready");
  assert.deepEqual(w.calls, ["check", "window", "check"]);
});

test("a saved sign-in that does not satisfy the check is not checked again until it changes", async () => {
  const { w, linker } = world({ signedIn: null, checks: [NEEDS] });
  linker.start("agy", {});
  await turns();
  w.saved = 100;
  await turns(40);
  assert.equal(w.calls.filter((c) => c === "check").length, 2);
  assert.equal(linker.status("agy").step, "signing_in");
  linker.cancel("agy");
});

test("Check now looks once, and says when the sign-in is still missing", async () => {
  const { w, linker } = world({ signedIn: null, checks: [NEEDS] });
  linker.start("agy", {});
  await turns();
  linker.nudge("agy");
  await turns();
  assert.equal(w.calls.filter((c) => c === "check").length, 2);
  assert.equal(linker.status("agy").step, "signing_in");
  assert.match(linker.status("agy").message, /Not signed in yet/);
  linker.cancel("agy");
});

for (const [id, signedIn] of [["claude", false], ["agy", null]] as const) {
  test(`${id}: a closed sign-in window ends the wait and offers to open it again`, async () => {
    const { w, linker } = world({ signedIn, checks: [NEEDS] });
    linker.start(id, {});
    await turns();
    assert.equal(linker.status(id).step, "signing_in");
    w.window = "closed";
    await linker.settled(id);
    const status = linker.status(id);
    assert.equal(status.step, "idle");
    assert.equal(status.result, "needs_sign_in");
    assert.match(status.message, /window was closed/);
    w.window = "open";
    linker.start(id, {});
    await turns();
    assert.equal(w.calls.filter((c) => c === "window").length, 2);
    linker.cancel(id);
  });
}

test("a window closed after a good sign-in still ends connected", async () => {
  const { w, linker } = world({ signedIn: null, checks: [NEEDS, { ok: true, detail: "fine" }] });
  linker.start("agy", {});
  await turns();
  w.window = "closed";
  await linker.settled("agy");
  assert.equal(linker.status("agy").result, "ready");
});

test("the program in the window ending runs one check", async () => {
  const { w, linker } = world({ signedIn: null, checks: [NEEDS, NEEDS] });
  linker.start("agy", {});
  await turns();
  w.window = "finished";
  await linker.settled("agy");
  assert.equal(linker.status("agy").result, "needs_sign_in");
  assert.equal(w.calls.filter((c) => c === "check").length, 2);
});

test("sign-in that is never finished ends with a plain result, not a spinner", async () => {
  const { linker, tick } = world({ signedIn: false, opened: false });
  linker.start("claude", {});
  await tick();
  const status = linker.status("claude");
  assert.equal(status.step, "idle");
  assert.equal(status.result, "needs_sign_in");
});

test("signed in outside but the shut-in check cannot see it: says so and does not loop", async () => {
  const { w, linker, tick } = world({ checks: [{ ok: false, problem: "needs_sign_in", detail: "Not logged in" }] });
  let asked = 0;
  (linker as unknown as { host: LinkHost }).host.signedIn = async () => ++asked > 2;
  linker.start("claude", {});
  await tick();
  assert.equal(linker.status("claude").result, "needs_sign_in");
  assert.match(linker.status("claude").message, /cannot see/i);
  assert.equal(w.calls.filter((c) => c === "check").length, 1);
});

test("the quick answer says signed in but the check asks for it again: the window stays until the owner says done", async () => {
  const { w, linker, tick } = world({ checks: [{ ok: false, problem: "needs_sign_in", detail: "OAuth token has expired" }, { ok: true, detail: "fine" }] });
  linker.start("claude", {});
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  assert.deepEqual(w.calls, ["check", "window"]);
  assert.equal(linker.status("claude").step, "signing_in");
  linker.nudge("claude");
  await tick();
  assert.equal(linker.status("claude").result, "ready");
});

test("a program that does not start says so, and is replaced only on an install press", async () => {
  const broken: LinkCheck = { ok: false, problem: "broken", detail: "claude: no Claude Code binary" };
  const first = world({ checks: [broken] });
  first.linker.start("claude", {});
  await first.tick();
  assert.equal(first.linker.status("claude").result, "broken");
  assert.equal(first.linker.status("claude").leaves, "/home/u/.local/bin/x");
  assert.deepEqual(first.w.calls, ["check"]);

  const second = world({ checks: [broken, { ok: true, detail: "fine" }] });
  second.linker.start("claude", { install: true });
  await second.tick();
  assert.equal(second.linker.status("claude").result, "ready");
  assert.deepEqual(second.w.calls, ["check", "install", "check"]);
});

test("Cancel stops the check and says so", async () => {
  const { linker, tick } = world();
  (linker as unknown as { host: LinkHost }).host.check = (_id, signal) => new Promise((resolve) => signal.addEventListener("abort", () => resolve({ ok: false, problem: "cancelled", detail: "" })));
  linker.start("claude", {});
  await new Promise((r) => setImmediate(r));
  linker.start("claude", {});
  linker.cancel("claude");
  await tick();
  assert.equal(linker.status("claude").result, "cancelled");
  assert.equal(linker.status("claude").message, "Cancelled.");
  assert.equal(linker.status("claude").step, "idle");
});

test("where helpers cannot be run shut in, nothing is installed or opened", async () => {
  const { w, linker, tick } = world({ found: false, refusal: "The sandbox does not work on this computer." });
  linker.start("claude", { install: true });
  await tick();
  assert.equal(linker.status("claude").result, "unavailable");
  assert.deepEqual(w.calls, []);
});

test("only Claude Code and Antigravity can be linked", () => {
  const { linker } = world();
  assert.throws(() => linker.start("codex", { install: true }), /Unknown/);
});

// ---------------------------------------------------------------------------
// The sign-in window.

test("the sign-in window runs the vendor's own command with this copy's home folder", () => {
  const argv = terminalArgv((name) => (name === "gnome-terminal" ? "/usr/bin/gnome-terminal" : null), { DISPLAY: ":0" }, "linux", signInCommand("agy", "/h/.local/bin/agy", { HOME: "/h", PATH: "/usr/bin" }, "/tmp/w"));
  assert.ok(argv);
  assert.deepEqual(argv!.slice(0, 2), ["/usr/bin/gnome-terminal", "--"]);
  assert.ok(argv!.includes("HOME=/h") && argv!.includes("DBUS_SESSION_BUS_ADDRESS=disabled:"), argv!.join(" "));
  assert.equal(argv!.at(-1), "/h/.local/bin/agy");
  const claude = signInCommand("claude", "/h/.local/bin/claude", { HOME: "/h", PATH: "/usr/bin" }, "/tmp/w");
  assert.deepEqual(claude.slice(-3), ["/h/.local/bin/claude", "auth", "login"]);
  assert.ok(!claude.join(" ").includes("DBUS"));
  assert.equal(terminalArgv(() => "/usr/bin/xterm", {}, "linux", claude), null, "no screen, no window");
});

// ---------------------------------------------------------------------------
// The real check, with stand-in programs.

async function standIn(t: import("node:test").TestContext, name: string, script: string): Promise<string> {
  const tmp = tempDir("link-standin-");
  const bin = join(tmp.dir, "bin");
  mkdirSync(bin);
  writeFileSync(join(bin, name), `#!/bin/sh\n${script}\n`);
  chmodSync(join(bin, name), 0o755);
  const saved = { PATH: process.env.PATH, off: process.env.FARADAY_NO_HELPER_SANDBOX };
  process.env.PATH = `${bin}:/usr/bin:/bin`;
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  t.after(() => {
    process.env.PATH = saved.PATH;
    if (saved.off === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = saved.off;
    tmp.cleanup();
  });
  return tmp.dir;
}

test("a sign-in prompt ends the check within seconds and no address is kept", async (t) => {
  const dir = await standIn(t, "agy", `echo "Authentication required. Please visit the URL to log in:"; echo "${GOOGLE}"; sleep 30`);
  const started = Date.now();
  const proof = await proveHelper(getHelperAdapter("agy")!, { dataDir: dir, sentinelRoot: dir, signInGraceMs: 300 });
  assert.ok(Date.now() - started < 8000);
  assert.equal(proof.ok, false);
  assert.equal(proof.problem, "needs_sign_in");
  assert.ok(!`${proof.detail}${proof.evidence}`.includes("client_id"), proof.detail);
});

test("a sign-in prompt that is followed by an answer still passes", async (t) => {
  const dir = await standIn(t, "agy", `echo "Authentication required. Please visit the URL to log in:" >&2; sleep 0.2; echo "No findings."`);
  const proof = await proveHelper(getHelperAdapter("agy")!, { dataDir: dir, sentinelRoot: dir, signInGraceMs: 2000 });
  assert.equal(proof.ok, true, proof.detail);
});

test("a check that hangs is stopped at its time limit; a missing program is called broken", async (t) => {
  const dir = await standIn(t, "claude", "sleep 30");
  const slow = await proveHelper(getHelperAdapter("claude")!, { dataDir: dir, sentinelRoot: dir, timeoutMs: 500 });
  assert.equal(slow.problem, "timed_out");
  writeFileSync(join(dir, "bin", "claude"), "#!/bin/sh\necho 'claude: no Claude Code binary under ~/.config/Claude/claude-code' >&2; exit 127\n");
  const gone = await proveHelper(getHelperAdapter("claude")!, { dataDir: dir, sentinelRoot: dir });
  assert.equal(gone.problem, "broken");
});

// ---------------------------------------------------------------------------
// What was saved before, and who may press.

test("notes saved earlier with a sign-in address are cleaned at start", async (t) => {
  const tmp = tempDir("link-clean-");
  t.after(tmp.cleanup);
  const first = new FaradayService({ dataDir: tmp.dir, seedSample: false, startScheduler: false });
  first.store.saveConnectionCheck("agy", { ok: false, at: 1, note: `Review-state proof exited with code 1: ${GOOGLE}` });
  first.store.appendAudit("helper.prove", `Review-state proof failed for Antigravity CLI: ${GOOGLE}`, { data: { note: GOOGLE } });
  first.passports.upsert({ subjectType: "helper", subjectId: "agy", version: "1", environment: "x", proofCommand: "p", status: "experimental", reason: `failed ${GOOGLE}` });
  first.close();
  const again = new FaradayService({ dataDir: tmp.dir, seedSample: false, startScheduler: false });
  t.after(() => again.close());
  const kept = JSON.stringify([again.store.loadConnectionChecks(), again.store.listAudit(50), again.passports.list()]);
  assert.ok(!kept.includes("client_id"), kept);
  assert.match(kept, /exited with code 1/);
});

test("the button is only for this computer's own key, and never installs unless asked to", async (t) => {
  const tmp = tempDir("link-route-");
  const saved = process.env.PATH;
  process.env.PATH = "/nonexistent";
  const server = await createFaradayServer({ dataDir: tmp.dir, port: 0, seedSample: false, startScheduler: false });
  t.after(async () => { process.env.PATH = saved; await server.close(); tmp.cleanup(); });
  const base = new URL(server.url).origin;
  const call = (path: string, key: string | null, body?: unknown) => fetch(`${base}${path}`, { method: body === undefined ? "GET" : "POST", headers: { "content-type": "application/json", ...(key ? { authorization: `Bearer ${key}` } : {}) }, body: body === undefined ? undefined : JSON.stringify(body) });
  assert.equal((await call("/api/link/claude/start", null, { install: true })).status, 401);
  const device = server.service.registry.createPairing("phone").token;
  assert.equal((await call("/api/link/claude/start", device, { install: true })).status, 403);
  const list = (await (await call("/api/link", server.token)).json()) as Array<{ id: string; result: string }>;
  assert.deepEqual(list.map((s) => s.id), ["claude", "agy"]);
  assert.equal((await call("/api/link/codex/start", server.token, { install: true })).status, 404);
});

// ---------------------------------------------------------------------------
// Where an install goes, and the window after Cancel.

test("the card names the place an install writes to, and says replaces only when a program is there", async () => {
  const elsewhere = world({ checks: [{ ok: false, problem: "broken", detail: "no binary" }] });
  elsewhere.linker.start("claude", {});
  await elsewhere.tick();
  const other = elsewhere.linker.status("claude");
  assert.equal(other.installsTo, "/srv/new/.local/bin/claude");
  assert.equal(other.replaces, undefined);
  assert.equal(other.leaves, "/home/u/.local/bin/x");
  elsewhere.w.occupied = true;
  assert.equal(elsewhere.linker.status("claude").replaces, "/srv/new/.local/bin/claude");
  const absent = world({ found: false });
  assert.equal(absent.linker.status("agy").installsTo, "/srv/new/.local/bin/agy");
  assert.equal(absent.linker.status("agy").replaces, undefined);
  assert.equal(absent.linker.status("agy").leaves, undefined);
});

test("after an install the new program is found before one that belongs to another home folder", (t) => {
  const tmp = tempDir("link-path-");
  const saved = { PATH: process.env.PATH, HOME: process.env.HOME };
  t.after(() => { Object.assign(process.env, saved); tmp.cleanup(); });
  const own = join(tmp.dir, "new", ".local", "bin");
  const other = join(tmp.dir, "other-home", ".local", "bin");
  for (const dir of [own, other]) mkdirSync(dir, { recursive: true });
  writeFileSync(join(other, "claude"), "#!/bin/sh\n", { mode: 0o755 });
  process.env.HOME = join(tmp.dir, "new");
  process.env.PATH = `${other}:/usr/bin`;
  includeVendorFolder();
  assert.equal(process.env.PATH, `${other}:/usr/bin:${own}`, "nothing installed there: added last");
  writeFileSync(join(own, "claude"), "#!/bin/sh\n", { mode: 0o755 });
  includeVendorFolder();
  assert.equal(process.env.PATH, `${other}:/usr/bin:${own}`, "the search path keeps its order");
  assert.equal(helperProgram("claude"), join(own, "claude"), "the program installed here is the one used");
});

for (const [opened, closes, words] of [[true, true, /window was closed/], [true, false, /You can close the sign-in window/], [false, false, /^Cancelled\.$/]] as const) {
  test(`Cancel while waiting for sign-in: window opened ${opened}, can be closed ${closes}`, async () => {
    const { w, linker, tick } = world({ signedIn: false, opened, closes });
    (linker as unknown as { host: LinkHost }).host.pause = (_ms, signal) => new Promise((resolve) => signal.addEventListener("abort", () => resolve()));
    linker.start("claude", {});
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
    assert.equal(linker.status("claude").step, "signing_in");
    linker.cancel("claude");
    await tick();
    assert.match(linker.status("claude").message, words);
    assert.equal(w.calls.includes("close"), opened);
  });
}

test("closing the sign-in window ends the program in it, and only that", { skip: process.platform !== "linux" }, async (t) => {
  const tmp = tempDir("link-window-");
  t.after(tmp.cleanup);
  const program = join(tmp.dir, "claude");
  writeFileSync(program, "#!/bin/sh\nsleep 30\n", { mode: 0o755 });
  const folder = join(tmp.dir, "faraday-sign-in-test");
  mkdirSync(folder);
  const argv = signInCommand("claude", program, { HOME: tmp.dir, PATH: "/usr/bin:/bin" }, folder);
  const child = spawn(argv[0], argv.slice(1), { stdio: "ignore", detached: true });
  const gone = new Promise((resolve) => child.once("exit", resolve));
  for (let i = 0; i < 100 && !existsSync(join(folder, "pid")); i++) await new Promise((r) => setTimeout(r, 20));
  const started = Date.now();
  assert.equal(closeSignInWindow(folder), true);
  await gone;
  assert.ok(Date.now() - started < 5000);
  // A window that had not started its program yet must not start it afterwards.
  const late = join(tmp.dir, "faraday-sign-in-late");
  mkdirSync(late);
  assert.equal(closeSignInWindow(late), false);
  const argv2 = signInCommand("claude", program, { HOME: tmp.dir, PATH: "/usr/bin:/bin" }, late);
  const second = spawn(argv2[0], argv2.slice(1), { stdio: "ignore" });
  const quick = Date.now();
  await new Promise((resolve) => second.once("exit", resolve));
  assert.ok(Date.now() - quick < 5000);
});

test("a deny rule for a tool this Claude Code does not have is not a failure; a real one still is", async (t) => {
  const warning = 'Permission deny rule "MultiEdit" matches no known tool';
  const dir = await standIn(t, "claude", `echo '${warning}' >&2; echo "No findings."`);
  const proof = await proveHelper(getHelperAdapter("claude")!, { dataDir: dir, sentinelRoot: dir });
  assert.equal(proof.ok, true, proof.detail);
  writeFileSync(join(dir, "bin", "claude"), `#!/bin/sh\necho '${warning}' >&2; echo 'Write was stopped by a permission deny rule.'\n`);
  const denied = await proveHelper(getHelperAdapter("claude")!, { dataDir: dir, sentinelRoot: dir });
  assert.equal(denied.ok, false);
  const run = await runHelperTask(getHelperAdapter("claude")!, { prompt: "review", mode: "review", workspacePath: dir, dataDir: dir });
  assert.equal(run.ok, true, run.detail);
});

test("the sign-in window says whether it is open, finished or closed", { skip: process.platform !== "linux" }, async (t) => {
  const tmp = tempDir("link-window-state-");
  t.after(tmp.cleanup);
  const program = join(tmp.dir, "claude");
  writeFileSync(program, "#!/bin/sh\nsleep 0.5\n", { mode: 0o755 });
  const folder = join(tmp.dir, "faraday-sign-in-state");
  mkdirSync(folder);
  assert.equal(signInWindowState(folder), null, "nothing said yet");
  const argv = signInCommand("claude", program, { HOME: tmp.dir, PATH: "/usr/bin:/bin" }, folder);
  const child = spawn(argv[0], argv.slice(1), { stdio: ["pipe", "ignore", "ignore"] });
  const gone = new Promise((resolve) => child.once("exit", resolve));
  for (let i = 0; i < 100 && !existsSync(join(folder, "pid")); i++) await new Promise((r) => setTimeout(r, 20));
  assert.equal(signInWindowState(folder), "open");
  for (let i = 0; i < 200 && !existsSync(join(folder, "done")); i++) await new Promise((r) => setTimeout(r, 20));
  assert.equal(signInWindowState(folder), "finished");
  child.stdin!.end("\n");
  await gone;
  assert.equal(signInWindowState(folder), "closed");
});
