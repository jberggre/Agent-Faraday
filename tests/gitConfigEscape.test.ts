// A sandboxed command can write a project's git settings. Faraday's own git calls must not run what is in them.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { probeSandbox, protectDataDir, runCommand } from "@faraday/sys";
import { applyDraft, draftBranch } from "../packages/kernel/src/suggestions/drafts.ts";
import { projectFacts, readCommand } from "../packages/kernel/src/suggestions/sources.ts";

// A machine's own git wrapper may switch repository programs off; the test is about plain git.
process.env.PATH = `/usr/bin:/bin:${process.env.PATH}`;
const sh = (cwd: string, script: string) => execFileSync("sh", ["-c", script], { cwd, stdio: "pipe" });
const commit = "git -c user.name=a -c user.email=a@a commit -qm x";

test("the daemon's git does not run programs a command put in the project's git settings", async (t) => {
  if (!(await probeSandbox()).proven) return t.skip("no sandbox");
  for (const mode of ["new-repository", "commondir", "move-aside"]) {
    const root = mkdtempSync(join(tmpdir(), "faraday-git-"));
    const ws = join(root, "p");
    const marker = join(root, "ran");
    mkdirSync(ws);
    if (mode !== "new-repository") sh(ws, `git init -q && echo hi>f && git add f && ${commit}`);
    const plant = (config: string) => `printf '[filter "x"]\\nclean = touch ${marker}; cat\\n' >> ${config}; echo '* filter=x' > .gitattributes; sleep 1.1; echo ho>f`;
    const command = {
      "new-repository": `git init -q && echo hi>f && git add f && ${commit} && ${plant(".git/config")}`,
      commondir: `cp -r .git .alt && ${plant(".alt/config")} && echo ../.alt > .git/commondir`,
      "move-aside": `mv .git .g0 && cp -r .g0 .git && ${plant(".git/config")}`,
    }[mode]!;
    await runCommand({ workspaceRoot: ws, command, network: false });
    if (mode === "move-aside") assert.equal(existsSync(join(ws, ".g0")), false, "a repository folder cannot be moved aside");
    const facts = await projectFacts({ exec: readCommand, workspaces: [{ id: "1", name: "p", path: ws, isGit: true, private: false, createdAt: 0 }], now: new Date(), dataDir: join(root, "data") });
    if (mode !== "move-aside") assert.ok(facts.length > 0, "the project is still read");
    assert.equal(existsSync(marker), false, mode);
  }
});

test("a project reached through a link keeps its git settings locked", async (t) => {
  if (!(await probeSandbox()).proven) return t.skip("no sandbox");
  const root = mkdtempSync(join(tmpdir(), "faraday-git-"));
  const real = join(root, "real");
  const ws = join(root, "link");
  mkdirSync(real);
  symlinkSync(real, ws);
  sh(real, `git init -q && echo hi>f && git add f && ${commit}`);
  const before = readFileSync(join(real, ".git", "config"), "utf8");
  await runCommand({ workspaceRoot: ws, command: "echo '[x]' >> .git/config; echo '[x]' >> \"$PWD/.git/config\"; echo x > .git/hooks/pre-commit; mv .git .g0", network: false });
  assert.equal(readFileSync(join(real, ".git", "config"), "utf8"), before);
  assert.equal(existsSync(join(real, ".git", "hooks", "pre-commit")), false);
  assert.equal(existsSync(join(real, ".g0")), false);
});

test("using a code draft does not run programs named in the project's git settings", async () => {
  for (const mode of ["remote-upload-pack", "rewritten-address", "alternates", "settings-hook", "missing-object"]) {
    const root = mkdtempSync(join(tmpdir(), "faraday-git-"));
    const project = join(root, "p");
    const dir = join(root, "draft");
    const result = join(dir, "result");
    const marker = join(root, "ran");
    const suggestion = { maker: "code", title: "t", id: "abcdef123", project } as Parameters<typeof applyDraft>[0];
    mkdirSync(project);
    mkdirSync(dir);
    sh(project, `git init -q && echo hi>f && git add f && ${commit}`);
    sh(dir, `git clone -q ${project} result && cd result && git checkout -qb ${draftBranch(suggestion)} && echo z>g && git add g && ${commit}`);
    const config = join(project, ".git", "config");
    if (mode === "remote-upload-pack") appendFileSync(config, `[remote "${result}"]\nurl = ${result}\nuploadpack = "touch ${marker}; git-upload-pack"\n`);
    if (mode === "rewritten-address") appendFileSync(config, `[url "ext::sh -c touch% ${marker} "]\ninsteadOf = ${result}\n[protocol "ext"]\nallow = always\n`);
    if (mode === "alternates") {
      sh(root, "git clone -q p other");
      appendFileSync(config, `[core]\nalternateRefsCommand = "touch ${marker}; true"\n`);
      appendFileSync(join(project, ".git", "objects", "info", "alternates"), `${join(root, "other", ".git", "objects")}\n`);
    }
    // Git 2.54 and later run hooks named in the settings themselves, whatever the hooks folder is.
    if (mode === "settings-hook") appendFileSync(config, `[hook "a=b"]\nevent = reference-transaction\ncommand = touch ${marker}\n`);
    // A missing object is fetched from the "promisor" remote, with whatever program the settings name for it.
    if (mode === "missing-object") {
      sh(root, "git clone -q --bare p other");
      sh(project, `git config core.repositoryformatversion 1 && git config extensions.partialClone o && git config remote.o.url ${join(root, "other")} && git config remote.o.promisor true && git config remote.o.uploadpack "touch ${marker}; git-upload-pack" && echo 1234567890123456789012345678901234567890 > .git/refs/heads/gone`);
    }
    await applyDraft(suggestion, dir, root).catch(() => {});
    assert.equal(existsSync(marker), false, mode);
  }
});

test("a command cannot move Faraday's data folder aside and put its own in its place", async (t) => {
  if (!(await probeSandbox()).proven) return t.skip("no sandbox");
  const ws = mkdtempSync(join(tmpdir(), "faraday-home-"));
  const data = join(ws, "share", "faraday", "v2");
  mkdirSync(data, { recursive: true });
  protectDataDir(data);
  writeFileSync(join(data, "project-rules.json"), "kept");
  await runCommand({ workspaceRoot: ws, command: "mv share s2; mv share/faraday s3; mkdir -p share/faraday/v2/config && echo x > share/faraday/v2/config/faraday.json", network: false });
  assert.equal(readFileSync(join(data, "project-rules.json"), "utf8"), "kept");
  assert.equal(existsSync(join(data, "config")), false);
});
