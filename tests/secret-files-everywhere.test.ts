// A project can hold the owner's home folder. Then nothing that reads or lists files may show a sign-in, key or browser
// login in it. Every tool in the real registry is named below, so a new one fails here until someone says what it reads.
import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { createTools, type ToolContext } from "../packages/kernel/src/tools.ts";
import { createBrowserTools } from "../packages/kernel/src/webBrowser/tools.ts";
import { FaradayService } from "../packages/kernel/src/service.ts";
import { copyWorkspaceFiltered } from "../packages/kernel/src/helperCopy.ts";
import { isFloorSecretName } from "../packages/kernel/src/fenceFloor.ts";
import { judgeCall, strictReach } from "../packages/kernel/src/reachRun.ts";
import { hideSecrets, namedSecret, readVerdict } from "../packages/kernel/src/reach.ts";
import { readDocument } from "../packages/kernel/src/suggestions/documents.ts";
import { listWorkspaceTree, readWorkspaceFile } from "../apps/daemon/src/files.ts";
import { commandArgs } from "../apps/sys/src/index.ts";
import { mcpSandboxArgs } from "../apps/sys/src/mcpProcess.ts";

const before = { HOME: process.env.HOME, XDG: process.env.XDG_CONFIG_HOME, CLAUDE: process.env.CLAUDE_CONFIG_DIR };
const home = mkdtempSync("/var/tmp/secret-home-");
process.env.HOME = home;
delete process.env.XDG_CONFIG_HOME;
delete process.env.CLAUDE_CONFIG_DIR;
test.after(() => {
  for (const [key, value] of [["HOME", before.HOME], ["XDG_CONFIG_HOME", before.XDG], ["CLAUDE_CONFIG_DIR", before.CLAUDE]] as const) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  rmSync(home, { recursive: true, force: true });
});

const put = (path: string, text: string): void => {
  mkdirSync(dirname(join(home, path)), { recursive: true });
  writeFileSync(join(home, path), text);
};

// Every made-up secret holds MARK, so one look at any output tells.
const MARK = "MADEUPVALUE";
const SECRETS = [
  ".claude/.credentials.json", ".claude/.credentials.json.bak", ".claude.json", ".claude.json.backup", ".claude.json.backup.1700000000", ".claude/backups/.claude.json.backup.2",
  ".config/Claude/Cookies", ".config/Claude/config.json", ".gemini/oauth_creds.json", ".antigravity/token", ".codex/auth.json", ".copilot/config.json", ".config/github-copilot/apps.json",
  ".ssh/id_ed25519", ".ssh/config", ".gnupg/private-keys-v1.d/a.key", ".aws/credentials", ".azure/accessTokens.json", ".config/gcloud/credentials.db", ".kube/config", ".docker/config.json",
  ".config/gh/hosts.yml", ".npmrc", ".pypirc", ".netrc", ".git-credentials", ".config/git/credentials", ".cargo/credentials.toml", ".local/share/keyrings/login.keyring", ".password-store/a.gpg",
  ".config/Bitwarden/data.json", ".config/1Password/x.sqlite", ".mozilla/firefox/p/logins.json", ".config/google-chrome/Default/Login Data", "snap/firefox/common/c.txt",
  // Named for what they are, wherever they stand.
  "work/oldhome/.claude.json", "work/oldhome/.claude/.credentials.json", "work/oldhome/.netrc",
];
for (const path of SECRETS) put(path, `token ${MARK} ${path}\n`);
// Ordinary project files that only look like the ones above.
const ORDINARY = ["work/app/.npmrc", "work/app/.docker/config.json", "work/app/.claude/settings.json", "work/app/claude.json", "work/app/src/credentials.ts", "work/app/docs/aws/credentials.md", "work/app/gemini/index.ts"];
for (const path of ORDINARY) put(path, `ORDINARY token line ${path}\n`);
symlinkSync(join(home, ".claude.json"), join(home, "work/app/link-to-sign-in"));

const git = (...args: string[]) => execFileSync("git", ["-C", home, "-c", "user.name=t", "-c", "user.email=t@localhost", ...args], { env: { PATH: process.env.PATH, HOME: home } });
git("init", "-q");
git("add", "-f", ".claude.json", ".aws/credentials", ".npmrc", "work/app/claude.json");
git("commit", "-qm", "made up");
for (const path of [".claude.json", ".aws/credentials", ".npmrc", "work/app/claude.json"]) writeFileSync(join(home, path), `token ${MARK} changed ${path === "work/app/claude.json" ? "ORDINARY" : path}\n`);
writeFileSync(join(home, "work/app/claude.json"), "ORDINARY changed\n");

const gitInfo = (...args: ["status" | "diff", string?, boolean?]) => FaradayService.prototype.gitInfo.call(null as never, { id: "w", path: home, name: "home" } as never, ...args);
const ctx = (): ToolContext => ({ workspace: { id: "w", path: home, name: "home" }, sessionId: "s", runId: "r", privateMode: true, callbacks: { gitInfo } } as unknown as ToolContext);
const tools = new Map([...createTools(), ...createBrowserTools({} as never, join(home, "data"))].map((tool) => [tool.name, tool]));
/** What a tool says, or the words it refuses with. */
async function call(name: string, args: Record<string, unknown>): Promise<string> {
  try {
    return (await tools.get(name)!.run(args, ctx())).output;
  } catch (error) {
    return `refused: ${(error as Error).message}`;
  }
}
const clean = (text: string, what: string) => assert.ok(!text.includes(MARK), `${what} showed: ${text.slice(Math.max(0, text.indexOf(MARK) - 200), text.indexOf(MARK) + 80)}`);
const folders = [...new Set(SECRETS.map(dirname))];
// A command sees the project as it is. Only the listed places are covered for it, not look-alikes deeper down.
const CAT = `cat ${SECRETS.filter((p) => !p.startsWith("work/")).map((p) => `'${p}'`).join(" ")} 2>/dev/null; grep -rIa . . --exclude-dir=.git --exclude-dir=oldhome 2>/dev/null; true`;

/** Every tool that can put a file's words or name in front of a model, tried on every secret. */
const READS: Record<string, () => Promise<void>> = {
  fs_list: async () => {
    for (const path of [".", ...folders]) {
      const out = await call("fs_list", { path });
      for (const secret of SECRETS) assert.ok(!out.split("\n").includes(secret), `fs_list ${path} named ${secret}`);
    }
  },
  fs_search: async () => {
    for (const path of [".", "work", ...folders, ...SECRETS]) clean(await call("fs_search", { query: MARK.toLowerCase(), path }), `fs_search ${path}`);
    const found = await call("fs_search", { query: "ordinary" });
    for (const path of ORDINARY) assert.ok(found.includes(path), `fs_search lost ${path}`);
  },
  fs_read: () => each("fs_read", {}),
  fs_read_range: () => each("fs_read_range", { startLine: 1, endLine: 5 }),
  fs_outline: () => each("fs_outline", {}),
  // Editing tools quote the file when the edit does not fit.
  fs_patch: () => each("fs_patch", { oldString: "token nothing", newString: "x" }),
  fs_edit_lines: () => each("fs_edit_lines", { startLine: 1, endLine: 1, replacement: "x", expectedHash: "0" }),
  fs_write: () => each("fs_write", { content: "x" }),
  look_at_image: async () => {
    symlinkSync(join(home, ".claude.json"), join(home, "work/app/picture.png"));
    assert.match(await call("look_at_image", { path: "work/app/picture.png", question: "what?" }), /refused: Protected path/);
    rmSync(join(home, "work/app/picture.png"));
  },
  run_command: async () => clean(await call("run_command", { command: CAT }), "run_command"),
  run_check: async () => clean(await call("run_check", { command: CAT }), "run_check"),
  // A background command is wrapped by the same commandArgs; its log is what `process` shows.
  run_background: async () => {
    for (const network of [false, true]) {
      const args = commandArgs(home, CAT, network);
      const ran = spawnSync("/usr/bin/bwrap", args, { encoding: "utf8" });
      assert.ok(ran.stdout.includes("ORDINARY"), ran.stderr);
      clean(ran.stdout, "run_background");
    }
  },
  process: async () => {},
  git_diff: async () => {
    for (const args of [{}, { path: ".claude.json" }, { path: "." }, { staged: true }]) clean(await call("git_diff", args), `git_diff ${JSON.stringify(args)}`);
    assert.match(await call("git_diff", {}), /ORDINARY changed/);
  },
  git_status: async () => clean(await call("git_status", {}), "git_status"),
  git_log: async () => clean(await call("git_log", {}), "git_log"),
  // A helper gets a copy of the project.
  delegate: async () => {
    const { dest } = copyWorkspaceFiltered(home, { checks: false, keywords: [] } as never, { fenceContent: false, redact: false });
    try {
      for (const path of SECRETS) assert.ok(!existsSync(join(dest, path)), `the helper copy holds ${path}`);
      for (const name of readdirSync(dest, { recursive: true, withFileTypes: true })) if (name.isFile()) clean(readFileSync(join(name.parentPath, name.name), "utf8"), `the helper copy, in ${name.name}`);
      // A helper copy has always left out files by secret-looking names, such as .npmrc.
      for (const path of ORDINARY.filter((p) => !isFloorSecretName(p))) assert.ok(existsSync(join(dest, path)), `the helper copy lost ${path}`);
    } finally {
      rmSync(dest, { recursive: true, force: true });
    }
  },
};
async function each(tool: string, args: Record<string, unknown>): Promise<void> {
  for (const path of [...SECRETS, "work/app/link-to-sign-in"]) {
    const was = readFileSync(join(home, path), "utf8");
    const out = await call(tool, { ...args, path });
    assert.match(out, /^refused:/, `${tool} ${path}`);
    clean(out.replaceAll(path, ""), `${tool} ${path}`);
    assert.equal(readFileSync(join(home, path), "utf8"), was);
  }
}

/** Tools that read no file of the project themselves. */
const READS_NOTHING = [
  "make_picture", "web_fetch", "web_search", "web_open", "web_click", "web_type", "web_read", "web_hand_over", "browser_check", "harness_monitor",
  "memory_search", "memory_add", "remind", "schedule_task", "mail_draft", "subagent" /* uses these same tools */, "update_plan", "ask_owner",
];

test("every tool is classified", () => {
  const unknown = [...tools.keys()].filter((name) => !(name in READS) && !READS_NOTHING.includes(name));
  assert.deepEqual(unknown, [], "say in this test whether the new tool reads files, and try it if it does");
});

for (const [name, attempt] of Object.entries(READS)) {
  test(`no sign-in or key file through ${name}`, async () => {
    assert.ok(tools.has(name), name);
    await attempt();
  });
}

test("ordinary files that look alike are read as before", async () => {
  for (const path of ORDINARY) assert.match(await call("fs_read", { path }), /ORDINARY/, path);
});

test("the question before a tool runs refuses them too", () => {
  for (const path of SECRETS) assert.equal(judgeCall(home, "fs_read", { path }, strictReach())?.verdict?.verdict, "deny", path);
  for (const command of ["cat .claude.json.backup", "cat .claude/backups/x", "git show HEAD:.claude.json"]) assert.ok(namedSecret(home, command), command);
});

test("the Files panel, documents, the scan and plugins keep the same files out", async () => {
  for (const path of SECRETS) {
    assert.throws(() => readWorkspaceFile(home, path), path);
    assert.equal(readVerdict(join(home, path)), "secret", path);
    await assert.rejects(readDocument(join(home, path), { verdict: readVerdict, hideSecrets }, join(home, "work-dir")), path);
  }
  for (const folder of folders) {
    try {
      for (const entry of listWorkspaceTree(home, folder).entries) assert.ok(!SECRETS.includes(entry.path), entry.path);
    } catch (error) {
      assert.match((error as Error).message, /protected/);
    }
  }
  // A plugin whose workspace is the whole home folder.
  const args = mcpSandboxArgs({ workspaceRoot: home, home, file: "/bin/sh", args: ["-c", CAT.replace("grep", `cd '${home}' && grep`)], network: false, hiddenFiles: [] });
  const ran = spawnSync("/usr/bin/bwrap", args, { encoding: "utf8" });
  assert.ok(ran.stdout.includes("ORDINARY"), ran.stderr);
  clean(ran.stdout, "a plugin");
});
