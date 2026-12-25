import { existsSync, readFileSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import test from "node:test";
import assert from "node:assert/strict";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { holdRepeat, stepKey } from "../packages/kernel/src/runResume.ts";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { copyFixture, makeService } from "./helpers.ts";

type Reply = { text?: string; calls?: Array<{ name: string; arguments: Record<string, unknown> }>; hang?: boolean };
type Sent = { messages: Array<{ role: string; content?: string }> };

const BACKUP = { name: "run_command", arguments: { command: "echo backup >> ran.txt && echo saved-backup-1" } };
const PROMPT = "Run the backup, then finish the page.";

// A stand-in Ollama. Each chat request takes the next reply; "hang" never answers, like a model that is too slow.
async function setup(t: { after: (fn: () => unknown) => void }, replies: Reply[]) {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const requests: Sent[] = [];
  const server = createFakeServer(async (req, res) => {
    if (req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    requests.push(JSON.parse(Buffer.concat(chunks).toString("utf8")) as Sent);
    const reply = replies[Math.min(requests.length - 1, replies.length - 1)];
    if (reply.hang) return;
    res.writeHead(200, { "content-type": "application/x-ndjson" });
    res.write(`${JSON.stringify({ message: { content: reply.text ?? "", tool_calls: (reply.calls ?? []).map((call) => ({ function: call })) }, done: false })}\n`);
    res.end(`${JSON.stringify({ done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 1 })}\n`);
  });
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", () => ready()));
  const address = server.address();
  const url = `http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}`;
  const fixture = copyFixture();
  const env = await makeService();
  let service = env.service;
  t.after(async () => {
    service.close();
    fixture.cleanup();
    rmSync(dirname(env.dataDir), { recursive: true, force: true });
    server.closeAllConnections?.();
    await new Promise<void>((done) => server.close(() => done()));
    if (previousDemo !== undefined) process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: url, localContextWindow: 16_384, localTimeoutMs: 30_000 });
  service.updateHarness({ turnTimeoutMs: 5000 });
  const workspace = service.sessions.addWorkspace({ path: fixture.dir });
  const run = async (sessionId: string, text = PROMPT, autonomous = false) => {
    const handle = service.runControl.startTurn(sessionId, { text, mode: "build", access: "ask", route: "private" }, { autonomous, approve: async () => "once" });
    return service.runControl.waitForRun(handle.runId);
  };
  return {
    requests,
    run,
    workspace,
    service: () => service,
    newChat: () => service.sessions.createSession(workspace.id).id,
    timesRun: () => (existsSync(join(fixture.dir, "ran.txt")) ? readFileSync(join(fixture.dir, "ran.txt"), "utf8").trim().split("\n").length : 0),
    lastPrompt: () => [...(requests.at(-1)?.messages ?? [])].reverse().find((m) => m.role === "user")?.content ?? "",
    restart: async () => {
      service.close();
      service = new FaradayService({ dataDir: env.dataDir, seedSample: false, startScheduler: false, recoverInterrupted: true });
      await service.init();
    },
  };
}

test("a task that ran out of time picks up where it stopped when sent again, and does not repeat the backup", async (t) => {
  const env = await setup(t, [{ calls: [BACKUP] }, { hang: true }, { calls: [BACKUP] }, { text: "Done." }]);
  const started = Date.now();
  const first = await env.run(env.newChat());
  assert.equal(first.status, "failed");
  assert.match(first.error ?? "", /^Turn timeout reached \(5000 ms\)\. .*picks up from there/);
  assert.ok(Date.now() - started < 9000, "a stuck run still ends");
  assert.equal(env.timesRun(), 1);

  const chat = env.newChat();
  const second = await env.run(chat);
  assert.equal(second.status, "done", second.error);
  assert.equal(env.timesRun(), 1, "the backup ran once in total");
  const firstRequest = env.requests[2].messages.at(-1)?.content ?? "";
  assert.ok(firstRequest.startsWith(PROMPT));
  assert.match(firstRequest, /Already done, do not repeat:\n- \d\d:\d\d run_command: echo backup >> ran\.txt.*saved-backup-1/);
  assert.match(env.requests[3].messages.at(-1)?.content ?? "", /NOT RUN AGAIN.*saved-backup-1/s);
  const events = env.service().store.listEvents(chat);
  assert.ok(events.some((e) => e.type === "note" && e.data.kind === "resume"));
  const note = events.find((e) => e.type === "note" && e.data.kind === "resume")?.data.text;
  assert.equal(note, "Picking up where an earlier attempt stopped. It won't repeat 1 earlier step unless it needs to.");
  assert.equal(events.find((e) => e.type === "turn.started")?.data.prompt, PROMPT, "the owner's words are stored unchanged");
});

test("a held step runs when the model asks for it a second time", async (t) => {
  const env = await setup(t, [{ calls: [BACKUP] }, { hang: true }, { calls: [BACKUP] }, { calls: [BACKUP] }, { text: "Done." }]);
  await env.run(env.newChat());
  assert.equal((await env.run(env.newChat())).status, "done");
  assert.equal(env.timesRun(), 2);
});

test("saying continue in the same chat resumes, even after a question in between and a second failure", async (t) => {
  const env = await setup(t, [{ calls: [BACKUP] }, { hang: true }, { text: "It ran out of time." }, { hang: true }, { calls: [BACKUP] }, { text: "Done." }]);
  const chat = env.newChat();
  await env.run(chat);
  assert.equal((await env.run(chat, "What happened?")).status, "done");
  assert.equal((await env.run(chat, "continue")).status, "failed");
  assert.equal((await env.run(chat, "continue please")).status, "done");
  assert.match(env.requests[4].messages.at(-1)?.content ?? "", /Already done/);
  assert.equal(env.timesRun(), 1);
});

test("a task stopped by its step limit also resumes", async (t) => {
  const env = await setup(t, [{ calls: [BACKUP] }, { calls: [BACKUP] }, { text: "Done." }]);
  env.service().updateHarness({ maxSteps: 1 });
  await env.run(env.newChat());
  env.service().updateHarness({ maxSteps: 10 });
  assert.equal((await env.run(env.newChat())).status, "done");
  assert.equal(env.timesRun(), 1);
});

test("a step cut off by a restart is reported as unknown and held until it is checked", async (t) => {
  const env = await setup(t, [{ calls: [BACKUP] }, { text: "Done." }]);
  const chat = env.newChat();
  const store = env.service().store;
  store.createRun({ id: "run_cut", sessionId: chat, workspaceId: env.workspace.id, status: "acting", mode: "build", access: "ask", route: "private", model: "fake:latest", prompt: PROMPT, startedAt: Math.floor(Date.now() / 1000) - 5 });
  store.appendEvent(chat, "run_cut", "tool.started", { toolCallId: "c1", name: "run_command", arguments: BACKUP.arguments });
  await env.restart();
  assert.equal((await env.run(chat)).status, "done");
  assert.match(env.requests[0].messages.at(-1)?.content ?? "", /not known whether they finished/);
  assert.match(env.requests[1].messages.at(-1)?.content ?? "", /NOT RUN: .*may already have taken effect/);
  assert.equal(env.timesRun(), 0);
});

test("other requests, scheduled jobs and finished work start fresh", async (t) => {
  const env = await setup(t, [{ calls: [BACKUP] }, { hang: true }, { text: "Done." }]);
  await env.run(env.newChat());
  await env.run(env.newChat(), "Something else entirely.");
  assert.doesNotMatch(env.lastPrompt(), /resume note/);
  await env.run(env.newChat(), PROMPT, true);
  assert.doesNotMatch(env.lastPrompt(), /resume note/);
  // The resend finishes the work, so sending it once more is a new job.
  const beforeFinish = env.requests.length;
  await env.run(env.newChat());
  assert.doesNotMatch(env.lastPrompt(), /resume note/, "the scheduled run above already finished this request");
  assert.ok(env.requests.length > beforeFinish);
});

test("the same command written two ways is the same step, and other steps are never held", () => {
  const key = stepKey("run_command", { command: "npm run backup" }, "/w/site");
  assert.equal(stepKey("run_command", { command: 'cd "/w/site" && npm run backup', timeoutMs: 60000 }, "/w/site"), key);
  assert.equal(stepKey("run_command", { command: "cd /w/site/ && npm run backup" }, "/w/site"), key);
  assert.notEqual(stepKey("run_command", { command: "cd /w/site-two && npm run backup" }, "/w/site"), key);
  assert.notEqual(stepKey("run_command", { command: "node add.mjs --apply" }, "/w/site"), stepKey("run_command", { command: "node add.mjs" }, "/w/site"));
  assert.equal(holdRepeat(null, "run_command", { command: "x" }, "/w"), null);
});
