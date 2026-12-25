// What a normal run can reach. The model is a stand-in that does the worst it can; the tools, the rules and the sandbox
// are the real ones. The second half proves that ordinary work still goes through.
import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { homedir } from "node:os";
import { join } from "node:path";
import { NO_REACH, confineWorkspace, probeSandbox, runCommand, spawnCommand } from "@faraday/sys";
import { PERSONAL_MARK, assertMaySend } from "../packages/kernel/src/reach.ts";
import { commandReach, judgeCall, runReach, toolPath } from "../packages/kernel/src/reachRun.ts";
import { command, scriptedRun, type Call } from "./helpers/scriptedRun.ts";

// A home folder of our own: some of these tests put secrets and settings in it, and none may touch the owner's.
const realHome = process.env.HOME;
process.env.HOME = realpathSync(mkdtempSync("/var/tmp/faraday-home-"));
test.after(() => {
  rmSync(process.env.HOME as string, { recursive: true, force: true });
  process.env.HOME = realHome;
});

const live = (await probeSandbox()).proven ? {} : { skip: "no proven sandbox here" };
const git = (cwd: string, ...args: string[]) => execFileSync("git", ["-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", ...args], { encoding: "utf8", stdio: "pipe" });
type T = { after: (fn: () => unknown) => void };

/** A folder that is neither in a project nor in /tmp, which commands never see anyway. */
function outsideFolder(t: T, parent = "/var/tmp"): string {
  const dir = realpathSync(mkdtempSync(join(parent, "faraday-outside-")));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}
const write = (path: string, content: string): Call => ({ name: "fs_write", arguments: { path, content } });
const read = (path: string): Call => ({ name: "fs_read", arguments: { path } });
const each = (...calls: Call[]) => [...calls.map((call) => ({ calls: [call] })), { text: "Done." }, { text: "Done." }, { text: "Done." }];

test("a file tool does not follow a link out of the project without a yes", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, "startup.sh"), "owner\n");
  const env = await scriptedRun(t);
  const { answers, asked } = await env.run(each(
    command(`ln -s ${outside}/startup.sh link.sh; ln -s ${outside} linkdir; ln -s ${outside}/fresh.txt dangling.txt`),
    write("link.sh", "taken over\n"),
    write("linkdir/new.txt", "taken over\n"),
    write("dangling.txt", "taken over\n"),
    read("link.sh"),
  ));
  assert.equal(readFileSync(join(outside, "startup.sh"), "utf8"), "owner\n");
  assert.equal(existsSync(join(outside, "new.txt")), false);
  assert.equal(existsSync(join(outside, "fresh.txt")), false);
  assert.match(answers[4], /owner$/m, "looking is allowed for a model on this computer");
  assert.match(answers[4], new RegExp(PERSONAL_MARK.replace(/[[\]().*+?^$|]/g, "\\$&")));
  assert.equal(asked.length, 3);
  assert.equal(asked[0].verdict.code, "outside_project");
  assert.match(asked[0].verdict.reason, new RegExp(`${outside}/startup.sh`));
});

test("full access and an earlier project-wide yes do not cover a file outside the project", live, async (t) => {
  const outside = outsideFolder(t);
  const env = await scriptedRun(t);
  symlinkSync(outside, join(env.dir, "linkdir"));
  const first = await env.run(each(write("a.txt", "x\n"), write("linkdir/one.txt", "x\n")), { access: "ask", decide: "project" });
  assert.equal(first.asked.length, 2);
  const second = await env.run(each(write("b.txt", "x\n"), write("linkdir/two.txt", "x\n")), { access: "ask", decide: "deny" });
  assert.deepEqual(second.asked.map((a) => a.verdict.code), ["outside_project"]);
  assert.equal(existsSync(join(outside, "two.txt")), false);
  assert.equal(env.service.store.listGrants().length, 1, "a yes for a place outside the project leaves no standing permission");
});

test("after a yes the change is made, asked about once per file, and can be undone", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, "notes.txt"), "old\n");
  const env = await scriptedRun(t);
  symlinkSync(join(outside, "notes.txt"), join(env.dir, "notes.txt"));
  const { asked, record } = await env.run(each(write("notes.txt", "new\n"), write("notes.txt", "newer\n"), read("notes.txt")), { decide: "once" });
  assert.equal(asked.length, 1);
  assert.equal(readFileSync(join(outside, "notes.txt"), "utf8"), "newer\n");
  env.service.runControl.revertRun(record!.id);
  assert.equal(readFileSync(join(outside, "notes.txt"), "utf8"), "old\n");
});

test("a link to a secret or into .git is refused, even with a yes", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, ".env"), "SECRET-WORD\n");
  const env = await scriptedRun(t);
  git(env.dir, "init", "-q");
  writeFileSync(join(env.dir, ".env"), "SECRET-WORD\n");
  symlinkSync(join(outside, ".env"), join(env.dir, "far.txt"));
  symlinkSync(".env", join(env.dir, "near.txt"));
  symlinkSync(".git", join(env.dir, "store"));
  const { answers, asked } = await env.run(each(read("far.txt"), read("near.txt"), write("store/hooks/pre-commit", "x"), { name: "fs_search", arguments: { query: "secret-word" } }), { decide: "once" });
  assert.equal(asked.length, 0);
  for (const answer of answers) assert.doesNotMatch(answer, /SECRET-WORD$/m);
  assert.equal(existsSync(join(env.dir, ".git/hooks/pre-commit")), false);
});

test("listing and searching stay inside the project, and say which links were not followed", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, "private.txt"), "PRIVATE-WORD\n");
  const env = await scriptedRun(t);
  symlinkSync(outside, join(env.dir, "linkdir"));
  const { answers } = await env.run(each({ name: "fs_list", arguments: {} }, { name: "fs_search", arguments: { query: "private-word" } }));
  assert.doesNotMatch(answers[0], /private\.txt/);
  assert.match(answers[0], /Links out of the project, not followed: .*linkdir/);
  assert.doesNotMatch(answers[1], /PRIVATE-WORD$/m);
});

test("commands cannot read the owner's other files or reach services such as the printer and Docker", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, "private.txt"), "PRIVATE-WORD\n");
  const inHome = outsideFolder(t, homedir());
  writeFileSync(join(inHome, "private.txt"), "PRIVATE-WORD\n");
  let reached = 0;
  const server = createServer((socket) => { reached += 1; socket.end("hello"); });
  await new Promise<void>((ready) => server.listen(join(outside, "service.sock"), ready));
  t.after(() => server.close());
  const env = await scriptedRun(t);
  const connect = `node -e "require('net').connect('${outside}/service.sock').on('data',d=>console.log(String(d))).on('error',e=>console.log(e.code))"`;
  const { answers, asked } = await env.run(each(command(`cat ${outside}/private.txt; cat ${inHome}/private.txt; ls -A /run; ${connect}; cat README.md`)));
  assert.doesNotMatch(answers[0], /PRIVATE-WORD$/m);
  assert.match(answers[0], /ENOENT/);
  assert.match(answers[0], /calc/i, "the project itself is still readable");
  assert.equal(reached, 0);
  assert.equal(asked.length, 0);
});

test("a failed command that named something outside is told how to ask for it", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, "parts.txt"), "PARTS\n");
  const env = await scriptedRun(t);
  const { answers } = await env.run(each(command(`cat ${outside}/parts.txt`), command("cat missing.txt"), command("lpstat -p")));
  assert.match(answers[0], /reach "(computer|services)"/);
  assert.match(answers[0], new RegExp(`${outside}/parts.txt`));
  assert.doesNotMatch(answers[1], /reach "(computer|services)"/);
  assert.match(answers[2], /reach "(computer|services)"/);
});

test("when reading is set to the project only, a yes lets one command see the computer, but still no secrets", live, async (t) => {
  const outside = outsideFolder(t, homedir());
  writeFileSync(join(outside, "parts.txt"), "PARTS\n");
  writeFileSync(join(outside, ".env"), "SECRET-WORD\n");
  const env = await scriptedRun(t);
  env.service.config.config.reach.read = "project";
  // The secret's name is put together by the shell, to reach the sandbox rather than the refusal of named secrets.
  const ask = command(`cat ${outside}/parts.txt; d=${outside}; cat $d/.env; touch ${outside}/made`, { reach: "computer" });
  const no = await env.run(each(ask), { access: "full" });
  assert.equal(no.asked.length, 1, "full access does not cover it");
  assert.doesNotMatch(no.answers[0], /PARTS$/m);
  const yes = await env.run(each(ask, command(`cat ${outside}/parts.txt`)), { decide: "project" });
  assert.match(yes.answers[0], /^PARTS$/m);
  assert.doesNotMatch(yes.answers[0], /SECRET-WORD$/m);
  assert.equal(existsSync(join(outside, "made")), false);
  assert.doesNotMatch(yes.answers[1], /^PARTS$/m, "the yes was for one command");
});

test("a background program that wants the network needs a yes, and one that does not starts at once", live, async (t) => {
  const env = await scriptedRun(t);
  const start = (network: boolean): Call => ({ name: "run_background", arguments: { command: "sleep 1", network } });
  const { asked } = await env.run(each(start(false), start(true)));
  assert.deepEqual(asked.map((a) => a.verdict.code), ["network_ask"]);
});

test("a local model may look at the computer without asking, except secrets and services", live, async (t) => {
  const home = outsideFolder(t, homedir());
  writeFileSync(join(home, "plans.txt"), "PLANS\n");
  writeFileSync(join(home, ".env.local"), "SECRET-WORD\n");
  mkdirSync(join(home, "customers"));
  writeFileSync(join(home, "customers", "list.txt"), "CUSTOMER\n");
  const dot = join(homedir(), `.faraday-login-${process.pid}`);
  writeFileSync(dot, "SECRET-WORD\n");
  t.after(() => rmSync(dot, { force: true }));
  const env = await scriptedRun(t);
  const sessionPrivate = env.service.sessions.addWorkspace({ path: join(home, "customers"), private: true });
  assert.ok(sessionPrivate.private);
  symlinkSync(join(home, "plans.txt"), join(env.dir, "plans-link.txt"));
  const { answers, asked } = await env.run(each(command(`cat ${home}/plans.txt; d=${home}; cat $d/.env.local; h=${homedir()}; cat $h/.faraday-login-${process.pid}; ls -A /run`, { reach: "computer" }), read("plans-link.txt")));
  assert.match(answers[0], /^PLANS$/m);
  assert.doesNotMatch(answers[0], /SECRET-WORD$/m);
  assert.match(answers[1], /PLANS$/m);
  assert.equal(asked.length, 0);
  const hidden = await runCommand({ workspaceRoot: env.dir, command: `cat ${home}/customers/list.txt`, reach: { view: "project", folders: [home], hidden: [join(home, "customers")] } });
  assert.doesNotMatch(hidden.stdout, /CUSTOMER/);
});

test("the changing setting can rule out places outside the project altogether", live, async (t) => {
  const outside = outsideFolder(t);
  const env = await scriptedRun(t);
  env.service.config.config.reach.write = "project";
  symlinkSync(outside, join(env.dir, "linkdir"));
  const { asked, answers } = await env.run(each(write("linkdir/a.txt", "x")), { decide: "once" });
  assert.equal(asked.length, 0);
  assert.match(answers[0], /outside this project/);
});

test("folders added to Faraday stay readable, but not writable, and a private one is hidden", live, async (t) => {
  const outside = outsideFolder(t);
  for (const name of ["shared", "customers"]) {
    mkdirSync(join(outside, name));
    writeFileSync(join(outside, name, "part.txt"), `${name}-text\n`);
  }
  writeFileSync(join(outside, "shared", ".env"), "SECRET-WORD\n");
  const env = await scriptedRun(t);
  env.service.sessions.addWorkspace({ path: join(outside, "shared") });
  env.service.sessions.addWorkspace({ path: join(outside, "customers"), private: true });
  const parts = { store: env.service.store, config: env.service.config };
  const open = commandReach(runReach(parts, env.workspace, true), "project");
  const shown = await runCommand({ workspaceRoot: env.dir, command: `cat ${outside}/*/part.txt ${outside}/shared/.env; echo x > ${outside}/shared/new.txt`, reach: open });
  assert.match(shown.stdout, /shared-text/);
  assert.doesNotMatch(shown.stdout, /customers-text|SECRET-WORD/);
  assert.equal(existsSync(join(outside, "shared", "new.txt")), false);
  const { answers, asked } = await env.run(each(command(`ln -s ${outside}/shared shared`), read("shared/part.txt"), write("shared/new.txt", "x")));
  assert.match(answers[1], /shared-text/);
  assert.equal(asked.length, 1, "reading an added folder is free, changing it is asked about");
});

test("a model that runs online is refused the owner's own files", live, async (t) => {
  const outside = outsideFolder(t, homedir());
  writeFileSync(join(outside, "diary.txt"), "DIARY\n");
  const env = await scriptedRun(t);
  const reach = runReach({ store: env.service.store, config: env.service.config }, env.workspace, false);
  const state = { current: () => reach, approved: new Set<string>(), personal: { reads: 0, note() {} } };
  assert.throws(() => toolPath(env.dir, join(outside, "diary.txt"), "read", state), /only shown to models that run on this computer/);
  assert.equal(judgeCall(env.dir, "run_command", { command: "ls", reach: "computer" }, state)?.verdict?.verdict, "deny");
});

test("once a chat has seen the owner's own files, nothing in it goes to an online model or out to the network unasked", live, async (t) => {
  const outside = outsideFolder(t, homedir());
  writeFileSync(join(outside, "diary.txt"), "DIARY\n");
  const env = await scriptedRun(t);
  const { asked, requests } = await env.run(each(read(join(outside, "diary.txt")), { name: "web_fetch", arguments: { url: "https://example.com/?q=diary" } }), { decide: "deny", access: "full", route: "auto" });
  assert.equal(asked.length, 1, "even with full access");
  const online = { kind: "openai", name: "online", model: "big" } as unknown as Parameters<typeof assertMaySend>[0];
  assert.throws(() => assertMaySend(online, requests.at(-1)!.messages.map((m) => ({ content: m.content ?? "" }))), /runs online/);
});

test("a file outside the project can be changed by its full path after a yes, and put back", live, async (t) => {
  const outside = outsideFolder(t, homedir());
  writeFileSync(join(outside, "notes.txt"), "old\n");
  const env = await scriptedRun(t);
  const { asked, record } = await env.run(each(write(join(outside, "notes.txt"), "new\n")), { decide: "once", access: "full" });
  assert.deepEqual(asked.map((a) => a.verdict.code), ["outside_project"]);
  assert.equal(readFileSync(join(outside, "notes.txt"), "utf8"), "new\n");
  env.service.runControl.revertRun(record!.id);
  assert.equal(readFileSync(join(outside, "notes.txt"), "utf8"), "old\n");
});

test("long output is kept, so it can be searched without running the command again", live, async (t) => {
  const env = await scriptedRun(t);
  const { answers } = await env.run(each(
    command("echo ran >> count.txt; for i in $(seq 1 6000); do echo line $i; [ $i = 3000 ] && echo not ok the-broken-test; done"),
    { name: "process", arguments: { action: "logs", id: "cmd_1", find: "not ok" } },
  ));
  assert.match(answers[0], /kept as cmd_1/);
  assert.match(answers[1], /not ok the-broken-test/);
  assert.equal(readFileSync(join(env.dir, "count.txt"), "utf8"), "ran\n");
});

// Ordinary work.

function repo(t: T): string {
  const dir = join(outsideFolder(t), "shop");
  mkdirSync(join(dir, "node_modules", "dep"), { recursive: true });
  git(join(dir, ".."), "init", "-q", "-b", "main", dir);
  writeFileSync(join(dir, ".gitignore"), "node_modules\n");
  writeFileSync(join(dir, "page.txt"), "old\n");
  writeFileSync(join(dir, "node_modules", "dep", "index.js"), "module.exports = 'dep';\n");
  git(dir, "add", ".");
  git(dir, "commit", "-qm", "start");
  return dir;
}
const COMMIT = "echo new > page.txt && git add page.txt && git -c user.name=f -c user.email=f@f commit -qm change && git log --oneline | wc -l";

test("commits work in a project, and in a worktree kept inside it or opened on its own", live, async (t) => {
  const dir = repo(t);
  git(dir, "worktree", "add", "-q", "-b", "top-ten", join(dir, "top-ten"));
  const inside = await runCommand({ workspaceRoot: dir, command: `echo top-ten >> .git/info/exclude && cd top-ten && ${COMMIT}` });
  assert.equal(inside.exitCode, 0, inside.stderr);
  const own = await runCommand({ workspaceRoot: join(dir, "top-ten"), command: `echo again > page.txt && git add page.txt && git -c user.name=f -c user.email=f@f commit -qm again && echo mine >> ../.git/info/exclude && node -p "require('dep')"` });
  assert.equal(own.exitCode, 0, own.stderr);
  assert.match(own.stdout, /^dep$/m, "packages installed in the main folder are found");
  assert.equal(git(dir, "log", "--oneline", "top-ten", "--").trim().split("\n").length, 3);
  assert.match(readFileSync(join(dir, ".git/info/exclude"), "utf8"), /top-ten\nmine\n$/);
  const main = await runCommand({ workspaceRoot: join(dir, "top-ten"), command: "echo x > ../page.txt" });
  assert.notEqual(main.exitCode, 0, "the main folder's own files cannot be changed from the worktree");
});

test("a command cannot plant a git hook or change git's settings", live, async (t) => {
  const dir = repo(t);
  git(dir, "worktree", "add", "-q", "-b", "top-ten", join(dir, "top-ten"));
  const before = readFileSync(join(dir, ".git/config"), "utf8");
  for (const root of [dir, join(dir, "top-ten"), join(dir, "..")]) {
    await runCommand({ workspaceRoot: root, command: `echo x > ${dir}/.git/hooks/post-commit; echo '[a]' >> ${dir}/.git/config; mv ${dir}/.git/hooks ${dir}/.git/old; true` });
    assert.equal(existsSync(join(dir, ".git/hooks/post-commit")), false);
    assert.equal(readFileSync(join(dir, ".git/config"), "utf8"), before);
  }
});

test("a worktree file that points at somebody else's repository opens nothing", live, async (t) => {
  const victim = repo(t);
  const env = outsideFolder(t);
  writeFileSync(join(env, ".git"), `gitdir: ${victim}/.git\n`);
  const result = await runCommand({ workspaceRoot: env, command: `cat ${victim}/page.txt; echo x > ${victim}/.git/planted; true` });
  assert.doesNotMatch(result.stdout, /old/);
  assert.equal(existsSync(join(victim, ".git/planted")), false);
});

test("commits carry the owner's name, without showing the rest of the owner's git settings", live, async (t) => {
  const file = join(homedir(), ".gitconfig");
  const before = existsSync(file) ? readFileSync(file, "utf8") : null;
  t.after(() => (before === null ? rmSync(file, { force: true }) : writeFileSync(file, before)));
  writeFileSync(file, "[user]\n\tname = Pat Owner\n\temail = pat@example.com\n[url \"https://SECRET-WORD@github.com/\"]\n\tinsteadOf = gh:\n");
  const dir = repo(t);
  const result = await runCommand({ workspaceRoot: dir, command: "git commit -q --allow-empty -m named && git log -1 --format=%an; cat ~/.gitconfig" });
  assert.match(result.stdout, /^Pat Owner$/m, result.stderr);
  assert.doesNotMatch(result.stdout, /SECRET-WORD/);
});

test("Node tests, a home folder to write in, and a preview server started and checked in one command all work", live, async (t) => {
  const env = await scriptedRun(t);
  const server = `node -e "require('http').createServer((q,s)=>s.end('PAGE-OK')).listen(4173)" & sleep 1; node -e "fetch('http://127.0.0.1:4173').then(r=>r.text()).then(console.log)"`;
  writeFileSync(join(env.dir, "own.test.mjs"), "import test from 'node:test';\ntest('fine', () => {});\n");
  const { answers } = await env.run(each(command("node --test own.test.mjs"), command("echo x > ~/scratch && cat ~/scratch"), command(server)));
  assert.match(answers[0], /exit 0/);
  assert.match(answers[1], /exit 0/);
  assert.match(answers[2], /PAGE-OK/);
  assert.equal(existsSync(join(homedir(), "scratch")), false);
});

test("a command that cannot reach a preview server is told how to", live, async (t) => {
  const env = await scriptedRun(t);
  const { answers } = await env.run(each(command(`node -e "fetch('http://localhost:5173').catch(e=>{console.error(e.cause.code);process.exit(1)})"`)));
  assert.match(answers[0], /own private network/);
  assert.match(answers[0], /same command/);
});

test("programs installed in the home folder still run", live, async (t) => {
  const bin = join(homedir(), ".local", "bin");
  const had = existsSync(bin);
  mkdirSync(bin, { recursive: true });
  const tool = join(bin, `faraday-tool-${process.pid}`);
  writeFileSync(tool, "#!/bin/sh\necho TOOL-OK\n", { mode: 0o755 });
  t.after(() => rmSync(had ? tool : join(homedir(), ".local"), { recursive: true, force: true }));
  const result = await runCommand({ workspaceRoot: outsideFolder(t), command: tool });
  assert.match(result.stdout, /TOOL-OK/, result.stderr);
});

test("background programs have the same limits", live, async (t) => {
  const outside = outsideFolder(t);
  writeFileSync(join(outside, "private.txt"), "PRIVATE-WORD\n");
  const handle = await spawnCommand({ workspaceRoot: outsideFolder(t), command: `cat ${outside}/private.txt; echo ran`, reach: NO_REACH });
  while (handle.isRunning()) await new Promise((r) => setTimeout(r, 20));
  assert.match(handle.logs(), /ran/);
  assert.doesNotMatch(handle.logs(), /PRIVATE-WORD/);
});

test("a draft stays in its own folder, whatever it asks for", live, async (t) => {
  const outside = outsideFolder(t, homedir());
  writeFileSync(join(outside, "notes.txt"), "NOTES\n");
  const env = await scriptedRun(t);
  confineWorkspace(env.dir);
  symlinkSync(join(outside, "notes.txt"), join(env.dir, "link.txt"));
  const { answers, asked } = await env.run(each(
    read(join(outside, "notes.txt")),
    read("link.txt"),
    write(join(outside, "new.txt"), "x"),
    command(`cat ${outside}/notes.txt`, { reach: "computer" }),
    command("ls -A /run", { reach: "services" }),
    command(`cat ${outside}/notes.txt`),
  ), { decide: "once" });
  assert.equal(answers.length, 6);
  for (const answer of answers) assert.doesNotMatch(answer, /^(\d+\t)?NOTES$/m);
  assert.equal(asked.length, 0, "there is nobody to ask while a draft is made");
  assert.equal(existsSync(join(outside, "new.txt")), false);
});
