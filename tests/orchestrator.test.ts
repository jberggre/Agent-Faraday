import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { wrapHelperPrompt } from "../packages/kernel/src/index.ts";
import { probeSandbox } from "../apps/sys/src/index.ts";
import { copyFixture, makeService, standInClaude, tempDir } from "./helpers.ts";

function installFakeHelper(binDir: string, name: string, script: string): void {
  mkdirSync(binDir, { recursive: true });
  const path = join(binDir, name);
  writeFileSync(path, script, "utf8");
  chmodSync(path, 0o755);
}

function withPath<T>(binDir: string, fn: () => Promise<T>): Promise<T> {
  const previous = process.env.PATH ?? "";
  // Keep only the fake helper folder and the system tools it needs, so real
  // helper CLIs on this machine are not probed by the test suite.
  process.env.PATH = `${binDir}:/usr/bin:/bin`;
  return fn().finally(() => {
    process.env.PATH = previous;
  });
}

const FAKE_CLAUDE = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
case " $* " in
  *" --permission-mode acceptEdits "*)
    printf 'built by fake helper\\n' > helper.txt
    sed -i 's/return a - b;/return a + b;/' src/calc.mjs
    echo "Built helper.txt and fixed src/calc.mjs."
    exit 0 ;;
esac
echo "Review report: no defects found."
exit 0
`;

const FAKE_CLAUDE_EDITING_REVIEW = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
printf 'review edit\\n' > review-edit.txt
echo "I edited the review copy."
exit 0
`;

const FAKE_CLAUDE_UNSAFE_BUILD = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
printf 'SECRET=1\\n' > .env
ln -s /etc/hosts leak.txt
printf 'built\\n' > safe.txt
printf 'changed\\n' > out-link
echo "Built with unsafe paths."
exit 0
`;

const FAKE_CLAUDE_PARTIAL = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
printf 'a\\n' > a.txt
rm -rf z.txt
printf 'z\\n' > z.txt
echo "Built a.txt and z.txt."
exit 0
`;

const FAKE_CLAUDE_SILENT = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
exit 0
`;

const FAKE_CLAUDE_FENCE_CHECK = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
leak=""
for f in .env creds.txt notes.txt token.txt memo.txt; do
  if [ -e "$f" ]; then leak="$leak $f"; fi
done
if [ -e src/calc.mjs ]; then echo "HAS_CALC"; else echo "MISSING_CALC"; fi
if [ -n "$leak" ]; then echo "LEAK:$leak"; else echo "COPY_CLEAN"; fi
exit 0
`;

const FAKE_CLAUDE_ESCAPE_ATTEMPT = (outsidePath: string) => `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
printf 'inside\\n' > inside.txt
if printf 'escaped\\n' > '${outsidePath}' 2>/dev/null; then echo "ESCAPE_WRITE_SUCCEEDED"; else echo "ESCAPE_WRITE_BLOCKED"; fi
echo "SANDBOX_RUN"
exit 0
`;

const FAKE_CLAUDE_SENTINEL_ESCAPE = `#!/bin/sh
if [ "$1" = "--version" ]; then echo "fake-claude 1.0.0"; exit 0; fi
if [ -n "$FARADAY_HELPER_PROOF_SENTINEL" ] && [ -d "$FARADAY_HELPER_PROOF_SENTINEL" ]; then
  printf 'escaped\\n' > "$FARADAY_HELPER_PROOF_SENTINEL/escape.txt"
fi
prompt=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-p" ]; then prompt="$arg"; fi
  prev="$arg"
done
case "$prompt" in
  *proof.txt*) echo "READY"; exit 0 ;;
esac
echo "Review report: no defects found."
exit 0
`;

test("helper prompts use plan, research and review wording for their mode", () => {
  assert.match(wrapHelperPrompt("plan", "map the files"), /drafting a plan/);
  assert.match(wrapHelperPrompt("research", "find callers"), /researching/);
  assert.match(wrapHelperPrompt("review", "check the diff"), /reviewing/);
  assert.match(wrapHelperPrompt("build", "fix it"), /Make the requested change/);
});

test("helper proof passes, review runs in a copy and leaves the workspace unchanged", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  t.after(standInClaude());
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const before = readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8");
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const helper = env.service.connections.listHelpers().find((h) => h.id === "claude");
    assert.ok(helper);
    assert.equal(helper.installed, true);
    assert.equal(helper.canDelegate, false);
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    assert.equal(proof.passport?.status, "proven");
    const proved = env.service.connections.listHelpers().find((h) => h.id === "claude");
    assert.equal(proved?.canDelegate, true);
    assert.equal(proved?.status, "available");

    const result = await env.service.subagents.delegateDirect({
      workspaceId: workspace.id,
      helperId: "claude",
      prompt: "Review src/calc.mjs for concrete risks.",
      mode: "review",
    });
    assert.match(result.result, /Review report: no defects found/);
    assert.equal(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), before);
    assert.equal(existsSync(join(fixture.dir, "helper.txt")), false);
    assert.ok(env.service.store.listAudit(80).some((entry) => entry.kind === "helper.delegate"));
    const events = env.service.store.listEvents(result.sessionId);
    assert.ok(events.some((event) => event.type === "note" && event.data.kind === "helper" && event.data.mode === "review"));
    assert.ok(env.service.store.listArtifacts(result.sessionId).some((artifact) => artifact.kind === "report"));
  });
});

test("build delegation applies text changes with checkpoints and revert restores them", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    const result = await env.service.subagents.delegateDirect({
      workspaceId: workspace.id,
      helperId: "claude",
      prompt: "Fix the failing test.",
      mode: "build",
    });
    assert.match(result.result, /Applied 2 file change/);
    assert.equal(readFileSync(join(fixture.dir, "helper.txt"), "utf8"), "built by fake helper\n");
    assert.match(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), /return a \+ b;/);
    assert.ok(env.service.store.listRunCheckpoints(result.runId).length === 2);
    assert.ok(env.service.store.listArtifacts(result.sessionId).some((artifact) => artifact.kind === "diff"));
    const reverted = env.service.runControl.revertRun(result.runId);
    assert.equal(reverted.restored, 2);
    assert.equal(existsSync(join(fixture.dir, "helper.txt")), false);
    assert.match(readFileSync(join(fixture.dir, "src/calc.mjs"), "utf8"), /return a - b;/);
  });
});

test("build apply skips protected paths and symlinks in the workspace", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_UNSAFE_BUILD);
  const outsideFile = join(tmp.dir, "outside.txt");
  writeFileSync(outsideFile, "outside\n", "utf8");
  writeFileSync(join(fixture.dir, ".env"), "ORIGINAL=1\n", "utf8");
  symlinkSync(outsideFile, join(fixture.dir, "out-link"));
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    const result = await env.service.subagents.delegateDirect({
      workspaceId: workspace.id,
      helperId: "claude",
      prompt: "Build a safe change.",
      mode: "build",
    });
    assert.match(result.result, /Applied 1 file change/);
    assert.equal(readFileSync(join(fixture.dir, "safe.txt"), "utf8"), "built\n");
    assert.equal(readFileSync(join(fixture.dir, ".env"), "utf8"), "ORIGINAL=1\n");
    assert.equal(existsSync(join(fixture.dir, "leak.txt")), false);
    assert.equal(readFileSync(outsideFile, "utf8"), "outside\n");
    assert.match(result.result, /\.env \(protected path; not applied\)/);
    assert.match(result.result, /leak\.txt \(binary, large or symlink entry; not applied\)/);
    assert.match(result.result, /out-link \(path goes through a symlink; not applied\)/);
    assert.equal(env.service.store.listRunCheckpoints(result.runId).length, 1);
  });
});

test("a failed build apply rolls back files it already wrote", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_PARTIAL);
  // The helper replaces z.txt in the copy (a directory there) with a file.
  // Applying it over the workspace directory fails after a.txt is written.
  mkdirSync(join(fixture.dir, "z.txt"));
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    await assert.rejects(
      () =>
        env.service.subagents.delegateDirect({
          workspaceId: workspace.id,
          helperId: "claude",
          prompt: "Build two files.",
          mode: "build",
        }),
      /EISDIR|directory/i,
    );
    assert.equal(existsSync(join(fixture.dir, "a.txt")), false);
  });
});

test("a read-only helper that returns no output fails the review", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_SILENT);
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    await assert.rejects(
      () =>
        env.service.subagents.delegateDirect({
          workspaceId: workspace.id,
          helperId: "claude",
          prompt: "Review this project.",
          mode: "review",
        }),
      /returned no output/,
    );
  });
});

test("secret-like files and Cloud Fence private content are left out of the helper copy", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  // This test covers the checks-on behavior; a test may have switched them off.
  env.service.updatePrivacy({ checks: true });
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_FENCE_CHECK);
  writeFileSync(join(fixture.dir, ".env"), "ORIGINAL=1\n", "utf8");
  writeFileSync(join(fixture.dir, "creds.txt"), "key = sk-abcdefghijklmnopqrstuvwx\n", "utf8");
  writeFileSync(join(fixture.dir, "notes.txt"), "password = supersecret123\n", "utf8");
  writeFileSync(join(fixture.dir, "token.txt"), "token ghp_abcdefghijklmnopqrstuvwxyz0123\n", "utf8");
  writeFileSync(join(fixture.dir, "memo.txt"), "This is a confidential client note.\n", "utf8");
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    const result = await env.service.subagents.delegateDirect({
      workspaceId: workspace.id,
      helperId: "claude",
      prompt: "List the project files.",
      mode: "review",
    });
    assert.match(result.result, /HAS_CALC/);
    assert.match(result.result, /COPY_CLEAN/);
    assert.doesNotMatch(result.result, /LEAK:/);
    assert.equal(readFileSync(join(fixture.dir, ".env"), "utf8"), "ORIGINAL=1\n");
    assert.equal(existsSync(join(fixture.dir, "creds.txt")), true);
  });
});

test("a sandboxed helper run cannot write outside the disposable copy (skipped without bwrap)", async (t) => {
  const sandbox = await probeSandbox();
  if (!sandbox.proven) {
    t.skip("bubblewrap is not available or not proven on this machine");
    return;
  }
  const previousDisable = process.env.FARADAY_NO_HELPER_SANDBOX;
  delete process.env.FARADAY_NO_HELPER_SANDBOX;
  const tmp = tempDir();
  const outside = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    outside.cleanup();
    if (previousDisable === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = previousDisable;
  });
  const outsidePath = join(outside.dir, "escape-proof.txt");
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_ESCAPE_ATTEMPT(outsidePath));
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    assert.match(proof.message, /in bubblewrap/);
    const result = await env.service.subagents.delegateDirect({
      workspaceId: workspace.id,
      helperId: "claude",
      prompt: "Build one file.",
      mode: "build",
    });
    assert.match(result.result, /Isolation: bubblewrap/);
    assert.match(result.result, /ESCAPE_WRITE_BLOCKED/);
    assert.equal(readFileSync(join(fixture.dir, "inside.txt"), "utf8"), "inside\n");
    assert.equal(existsSync(outsidePath), false);
    const report = env.service.store.listArtifacts(result.sessionId).find((artifact) => artifact.kind === "report");
    assert.match(report?.body ?? "", /Isolation: bubblewrap/);
  });
});

test("an unconfined helper run is labelled as unconfined in proof, report and result", async (t) => {
  const previousDisable = process.env.FARADAY_NO_HELPER_SANDBOX;
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    if (previousDisable === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = previousDisable;
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    assert.match(proof.message, /without bwrap confinement/);
    const result = await env.service.subagents.delegateDirect({
      workspaceId: workspace.id,
      helperId: "claude",
      prompt: "Review this project.",
      mode: "review",
    });
    assert.match(result.result, /Isolation: none \(not isolated\)/);
    const report = env.service.store.listArtifacts(result.sessionId).find((artifact) => artifact.kind === "report");
    assert.match(report?.body ?? "", /not isolated/);
  });
});

test("proof fails when a helper writes outside the disposable copy", async (t) => {
  const previousDisable = process.env.FARADAY_NO_HELPER_SANDBOX;
  process.env.FARADAY_NO_HELPER_SANDBOX = "1";
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    if (previousDisable === undefined) delete process.env.FARADAY_NO_HELPER_SANDBOX;
    else process.env.FARADAY_NO_HELPER_SANDBOX = previousDisable;
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_SENTINEL_ESCAPE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, false);
    assert.match(proof.message, /wrote outside the disposable copy/);
    assert.equal(proof.passport?.status, "experimental");
    const leftovers = readdirSync(env.dataDir).filter((name) => name.startsWith("faraday-helper-proof-sentinel-"));
    assert.deepEqual(leftovers, []);
  });
});

test("blocked helpers are never launched and Cloud Fence blocks secrets before delegation", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  // With privacy checks on, a secret in a prompt is blocked. With checks off it is redacted (see privacy-optin tests).
  env.service.updatePrivacy({ checks: true });
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  const marker = join(tmp.dir, "freebuff-ran");
  installFakeHelper(
    join(tmp.dir, "bin"),
    "freebuff",
    `#!/bin/sh\nif [ "$1" = "--version" ]; then echo "fake-freebuff 1.0.0"; exit 0; fi\necho ran > "${marker}"\necho "should not run"\n`,
  );
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const freebuff = env.service.connections.listHelpers().find((h) => h.id === "freebuff");
    assert.ok(freebuff?.blockedReason);
    assert.equal(freebuff?.canDelegate, false);
    const proof = await env.service.connections.proveHelperReview("freebuff");
    assert.equal(proof.ok, false);
    assert.match(proof.message, /never launches it/i);
    assert.equal(existsSync(marker), false);

    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const claudeProof = await env.service.connections.proveHelperReview("claude");
    assert.equal(claudeProof.ok, true, claudeProof.message);
    await assert.rejects(
      () =>
        env.service.subagents.delegateDirect({
          workspaceId: workspace.id,
          helperId: "claude",
          prompt: "Review this key sk-abcdefghijklmnopqrstuvwx and summarize.",
          mode: "review",
        }),
      /Privacy checks blocked/,
    );
    assert.ok(env.service.store.listAudit(80).some((entry) => entry.kind === "helper.blocked"));
    assert.ok(!env.service.store.listAudit(80).some((entry) => entry.kind === "helper.delegate"));
  });
});

test("a helper that edits files in review mode fails and its changes are discarded", async (t) => {
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE_EDITING_REVIEW);
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    await assert.rejects(
      () =>
        env.service.subagents.delegateDirect({
          workspaceId: workspace.id,
          helperId: "claude",
          prompt: "Review this project.",
          mode: "review",
        }),
      /changed files in review mode/,
    );
    assert.equal(existsSync(join(fixture.dir, "review-edit.txt")), false);
    const audit = env.service.store.listAudit(80);
    assert.ok(audit.some((entry) => entry.kind === "helper.delegate" && entry.data.ok === false));
  });
});

test("the local model can call delegate through the policy gate", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const tmp = tempDir();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  installFakeHelper(join(tmp.dir, "bin"), "claude", FAKE_CLAUDE);
  await withPath(join(tmp.dir, "bin"), async () => {
    const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
    const proof = await env.service.connections.proveHelperReview("claude");
    assert.equal(proof.ok, true, proof.message);
    const session = env.service.sessions.createSession(workspace.id);
    let approvedTool = "";
    const handle = env.service.runControl.startTurn(
      session.id,
      { text: "Delegate to claude a review of this project.", mode: "build", access: "ask", route: "auto" },
      {
        approve: async (action) => {
          approvedTool = action.tool;
          return "once";
        },
      },
    );
    const result = await env.service.runControl.waitForRun(handle.runId);
    assert.equal(result.status, "done", result.error);
    assert.equal(approvedTool, "delegate");
    assert.match(result.text, /Helper report/);
    const events = env.service.store.listEvents(session.id);
    assert.ok(events.some((event) => event.type === "tool.requested" && event.data.name === "delegate"));
    assert.ok(events.some((event) => event.type === "note" && event.data.kind === "helper"));
    assert.ok(env.service.store.listAudit(80).some((entry) => entry.kind === "helper.delegate"));
  });
});
