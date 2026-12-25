// Handing a job to an online helper, tried with stand-in programs named claude and agy.
import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { PERSONAL_MARK, evaluateAction, handoffOffer, startHandoff } from "../packages/kernel/src/index.ts";
import { probeSandbox } from "../apps/sys/src/index.ts";
import { createFaradayServer } from "../apps/daemon/src/server.ts";
import { copyFixture, makeService, tempDir } from "./helpers.ts";

/** `work` is what the stand-in does when it is given a real job. */
const stand = (work: string) => `#!/bin/sh
if [ "$1" = "--version" ]; then echo "stand-in 1.0.0"; exit 0; fi
case "$2" in *proof.txt*) echo READY; exit 0 ;; esac
${work}
`;

async function setup(t: import("node:test").TestContext, work = "echo 'Looked. Nothing to report.'") {
  const tmp = tempDir();
  const home = join(tmp.dir, "home");
  const bin = join(home, ".local", "bin");
  mkdirSync(bin, { recursive: true });
  writeFileSync(join(bin, "claude"), stand(work));
  chmodSync(join(bin, "claude"), 0o755);
  const before = { HOME: process.env.HOME, PATH: process.env.PATH };
  process.env.HOME = home;
  process.env.PATH = `${bin}:/usr/bin:/bin`;
  const fixture = copyFixture();
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    Object.assign(process.env, before);
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  return { ...env, home, fixture, workspace, session };
}

type Env = Awaited<ReturnType<typeof setup>>;

let count = 0;
/** Puts a finished run into a chat, as the run loop would have left it. */
function pastRun(env: Env, about: { prompt?: string; status?: "done" | "failed"; error?: string; mode?: "build" | "review"; route?: "auto" | "private"; sessionId?: string } = {}): string {
  const id = `run_test_${++count}`;
  const sessionId = about.sessionId ?? env.session.id;
  const prompt = about.prompt ?? "Fix add() in src/calc.mjs.";
  const mode = about.mode ?? "build";
  env.service.store.createRun({ id, sessionId, workspaceId: env.workspace.id, status: about.status ?? "failed", error: "error" in about ? about.error : "Step limit reached (40 steps). The work is not finished.", mode, access: "auto", route: about.route ?? "auto", model: "local", prompt, startedAt: 1 });
  env.service.store.updateRun(id, { error: "error" in about ? about.error : "Step limit reached (40 steps). The work is not finished." });
  env.service.emitEvent(sessionId, id, "turn.started", { prompt, mode });
  env.service.emitEvent(sessionId, id, "assistant.message", { text: "Not finished: I read the file but did not change it." });
  return id;
}

const prove = async (env: Env) => {
  const proof = await env.service.connections.proveHelperReview("claude");
  assert.equal(proof.ok, true, proof.message);
};

const yes = async (env: Env, changes: Partial<Parameters<typeof startHandoff>[1]> = {}) => {
  const { offer } = await handoffOffer(env.service, env.session.id, { asked: true });
  assert.ok(offer);
  return startHandoff(env.service, { sessionId: env.session.id, runId: offer.runId, helperId: "claude", prompt: offer.prompt, confined: offer.confined, ...changes });
};

test("a run that used all its steps gets an offer that says what would be sent and where it came from", async (t) => {
  const env = await setup(t);
  pastRun(env);
  const { offer } = await handoffOffer(env.service, env.session.id);
  assert.ok(offer);
  assert.match(offer.reason, /used all its steps/);
  assert.equal(offer.folder, env.workspace.path);
  assert.equal(offer.mode, "build");
  assert.match(offer.prompt, /Fix add\(\)/);
  assert.match(offer.prompt, /did not change it/);
  assert.deepEqual(offer.helpers.map((h) => [h.id, h.ready, h.need]), [["claude", false, "check"], ["agy", false, "install"]]);
});

test("the other signs: stuck, repeating, too big for a reply, out of time, and the owner asking", async (t) => {
  const env = await setup(t);
  for (const error of ["Stopped after 5 identical fs_read calls in a row. The model was repeating itself.", "Stopped after 30 looks at the code in a row without changing anything.", "The model's reply was cut off twice in a row at its output limit.", "Turn timeout reached (600000 ms)."]) {
    pastRun(env, { error });
    assert.ok((await handoffOffer(env.service, env.session.id)).offer, error);
  }
  pastRun(env, { status: "done", error: undefined });
  assert.equal((await handoffOffer(env.service, env.session.id)).offer, null);
  assert.ok((await handoffOffer(env.service, env.session.id, { asked: true })).offer);
  pastRun(env, { status: "done", error: undefined, prompt: "Please hand this to Claude Code." });
  assert.match((await handoffOffer(env.service, env.session.id)).offer?.reason ?? "", /asked/);
});

test("private and personal chats never get the offer, even when asked for", async (t) => {
  const env = await setup(t);
  await prove(env);
  const barred = async (sessionId: string) => {
    const found = await handoffOffer(env.service, sessionId, { asked: true });
    assert.equal(found.offer, null);
    await assert.rejects(() => startHandoff(env.service, { sessionId, runId: "x", helperId: "claude", prompt: "hello", confined: true }), /Nothing was sent/);
    return found.barred;
  };
  const chat = () => env.service.sessions.createSession(env.workspace.id).id;

  const privateRoute = chat();
  pastRun(env, { sessionId: privateRoute, route: "private" });
  pastRun(env, { sessionId: privateRoute });
  assert.match((await barred(privateRoute)) ?? "", /private chat/);

  const personal = chat();
  pastRun(env, { sessionId: personal });
  env.service.emitEvent(personal, undefined, "note", { kind: "personal", text: "looked" });
  assert.match((await barred(personal)) ?? "", /your own files/);

  const fromCard = chat();
  pastRun(env, { sessionId: fromCard, prompt: `${PERSONAL_MARK}\nWhat was noticed: a bill.` });
  assert.match((await barred(fromCard)) ?? "", /your own files/);

  const carriedOn = chat();
  const run = pastRun(env, { sessionId: carriedOn });
  env.service.emitEvent(carriedOn, run, "note", { kind: "resume", fromRunIds: [pastRun(env, { sessionId: personal })] });
  assert.match((await barred(carriedOn)) ?? "", /your own files/);

  env.service.store.setWorkspacePrivate(env.workspace.id, true);
  const inPrivateProject = chat();
  pastRun(env, { sessionId: inPrivateProject });
  assert.match((await barred(inPrivateProject)) ?? "", /private/);
});

test("a yes is for one card: nothing runs for a helper not set up, an old card, or a card that said something else", async (t) => {
  const env = await setup(t, "echo ran > ran.txt; echo done");
  pastRun(env);
  await assert.rejects(() => yes(env), /not set up.*Nothing was sent/);
  await prove(env);
  await assert.rejects(() => yes(env, { runId: "run_other" }), /moved on/);
  const { offer } = await handoffOffer(env.service, env.session.id);
  assert.ok(offer);
  await assert.rejects(() => yes(env, { confined: !offer.confined }), /has changed/);
  await assert.rejects(() => yes(env, { helperId: "hermes" }), /cannot be offered/);
  await assert.rejects(() => yes(env, { prompt: `${PERSONAL_MARK}\nmy bill` }), /your own files.*Nothing was sent/);
  await assert.rejects(() => yes(env, { prompt: "   " }), /Nothing was sent/);
  assert.equal(existsSync(join(env.fixture.dir, "ran.txt")), false);
});

async function finished(env: Env, runId: string) {
  for (let i = 0; i < 400; i++) {
    const run = env.service.store.getRun(runId);
    if (run && ["done", "failed", "cancelled"].includes(run.status)) return run;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error("the helper run did not finish");
}

test("the helper's changes land in the same chat and can be undone", async (t) => {
  const env = await setup(t, "sed -i 's/return a - b;/return a + b;/' src/calc.mjs; echo 'Fixed add().'");
  const original = readFileSync(join(env.fixture.dir, "src/calc.mjs"), "utf8");
  await prove(env);
  pastRun(env);
  const started = await yes(env);
  assert.equal((await env.service.runControl.waitForRun(started.runId)).status, "done");
  assert.equal(started.sessionId, env.session.id);
  assert.equal((await finished(env, started.runId)).status, "done");
  assert.notEqual(readFileSync(join(env.fixture.dir, "src/calc.mjs"), "utf8"), original);
  assert.ok(env.service.store.listEvents(env.session.id).some((e) => e.type === "artifact.created" && e.runId === started.runId));
  // A helper's own run is not offered on to another helper.
  assert.equal((await handoffOffer(env.service, env.session.id, { asked: true })).offer, null);
  env.service.runControl.revertRun(started.runId);
  assert.equal(readFileSync(join(env.fixture.dir, "src/calc.mjs"), "utf8"), original);
});

test("a file the owner changed while the helper worked is left alone", async (t) => {
  const env = await setup(t, "sleep 2; echo helper > README.md; echo helper > new.txt; echo Changed.");
  await prove(env);
  pastRun(env);
  const started = await yes(env);
  await new Promise((resolve) => setTimeout(resolve, 1000));
  writeFileSync(join(env.fixture.dir, "README.md"), "mine\n");
  assert.equal((await finished(env, started.runId)).status, "done");
  assert.equal(readFileSync(join(env.fixture.dir, "README.md"), "utf8"), "mine\n");
  assert.equal(readFileSync(join(env.fixture.dir, "new.txt"), "utf8"), "helper\n");
});

test("Stop ends a hand-off and nothing is applied", async (t) => {
  const env = await setup(t, "echo helper > new.txt; sleep 30; echo Done.");
  await prove(env);
  pastRun(env);
  const started = await yes(env);
  await new Promise((resolve) => setTimeout(resolve, 500));
  env.service.runControl.cancelRun(started.runId);
  assert.equal((await finished(env, started.runId)).status, "cancelled");
  assert.equal(existsSync(join(env.fixture.dir, "new.txt")), false);
});

test("a shut-in helper sees the copy and its own sign-in folder, and nothing else of the owner's", async (t) => {
  if (!(await probeSandbox()).proven) return t.skip("bubblewrap is not proven here");
  const look = `
for f in "$HOME/notes.txt" "$HOME/.ssh/id_rsa" "$HOME/.gemini/oauth" "$HOME/.claude/.credentials.json" "$HOME/.claude/projects/old.jsonl" "OUTSIDE" "src/calc.mjs"; do
  if cat "$f" >/dev/null 2>&1; then echo "sees $f"; else echo "blind $f"; fi
done
if echo hook > "$HOME/.claude/settings.json" 2>/dev/null; then echo wrote-settings; else echo settings-locked; fi
echo hook > "$HOME/.claude/settings.local.json"`;
  const outside = tempDir();
  t.after(outside.cleanup);
  writeFileSync(join(outside.dir, "other.txt"), "other\n");
  const env = await setup(t, look.replace("OUTSIDE", join(outside.dir, "other.txt")));
  for (const [path, text] of [["notes.txt", "n"], [".ssh/id_rsa", "k"], [".gemini/oauth", "g"], [".claude/.credentials.json", "c"], [".claude/projects/old.jsonl", "p"], [".claude/settings.json", "{}"]]) {
    mkdirSync(join(env.home, path, ".."), { recursive: true });
    writeFileSync(join(env.home, path), text);
  }
  await prove(env);
  pastRun(env, { mode: "review" });
  const started = await yes(env);
  assert.equal((await finished(env, started.runId)).status, "done", env.service.store.getRun(started.runId)?.error);
  const said = env.service.store.listArtifacts(env.session.id).map((a) => a.body).join("\n");
  assert.match(said, /sees \$?.*\.claude\/\.credentials\.json/);
  assert.match(said, /sees src\/calc\.mjs/);
  for (const hidden of ["notes.txt", "id_rsa", ".gemini/oauth", "old.jsonl", "other.txt"]) assert.match(said, new RegExp(`blind .*${hidden.replaceAll(".", "\\.")}`));
  assert.match(said, /settings-locked/);
  assert.equal(readFileSync(join(env.home, ".claude/settings.json"), "utf8"), "{}");
  assert.equal(existsSync(join(env.home, ".claude/settings.local.json")), false);
  assert.ok(readdirSync(join(env.home, ".claude")).some((name) => name.includes("set-aside-by-faraday")));
});

test("handing work to a helper is asked every time, whatever the access setting", () => {
  const action = { kind: "network" as const, tool: "delegate", summary: "Hand review work to external helper claude", preview: { kind: "text" as const, body: "" }, effects: {}, dataClasses: [], reversible: true, risk: "high" as const, ownerAct: false, args: {} };
  const workspace = { id: "w", name: "w", path: "/tmp", private: false } as never;
  const grants = [{ id: "g", kind: "network" as const, tool: "delegate", scope: "project" as const, workspaceId: "w", createdAt: 0 }];
  for (const access of ["ask", "auto", "full"] as const) {
    const verdict = evaluateAction(action, { workspace, sessionId: "s", runId: "r", mode: "build", access, privateMode: false, sandboxProven: true, autonomous: false, grants });
    assert.equal(verdict.verdict, "ask", access);
  }
});
