import { readFileSync, rmSync, writeFileSync } from "node:fs";
import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { asksForNotes, notesOn } from "./helpers/scriptedRun.ts";
import { dirname, join } from "node:path";
import { copyFixture, makeService, tempDir } from "./helpers.ts";

function startFakeOllama(): Promise<{
  url: string;
  chatCalls: () => number;
  close: () => Promise<void>;
}> {
  let chatCalls = 0;
  const server = createFakeServer(async (req, res) => {
    if (req.method === "GET" && req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    if (req.method === "POST" && req.url === "/api/chat") {
      const chunks: Buffer[] = [];
      for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Record<string, unknown>;
      chatCalls += 1;
      const messages = (body.messages ?? []) as Array<{ role?: string; content?: string }>;
      const lastUser = [...messages].reverse().find((message) => message.role === "user")?.content ?? "";
      if (lastUser.includes("slow-turn")) {
        const timer = setTimeout(() => {
          if (res.writableEnded) return;
          res.writeHead(200, { "content-type": "application/x-ndjson" });
          res.write(`${JSON.stringify({ message: { content: "Too late." }, done: false })}\n`);
          res.end(`${JSON.stringify({ done: true, prompt_eval_count: 1, eval_count: 1 })}\n`);
        }, 8000);
        req.on("close", () => clearTimeout(timer));
        return;
      }
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      if (lastUser.includes("loop-forever")) {
        res.write(`${JSON.stringify({ message: { content: "", tool_calls: [{ function: { name: "fs_list", arguments: {} } }] }, done: false })}\n`);
        res.end(`${JSON.stringify({ done: true, prompt_eval_count: 12, eval_count: 3 })}\n`);
        return;
      }
      res.write(`${JSON.stringify({ message: { content: "Done." }, done: false })}\n`);
      res.end(`${JSON.stringify({ done: true, prompt_eval_count: 12, eval_count: 3 })}\n`);
      return;
    }
    res.writeHead(404);
    res.end();
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        chatCalls: () => chatCalls,
        close: () => {
          server.closeAllConnections?.();
          return new Promise<void>((done) => server.close(() => done()));
        },
      });
    });
  });
}

test("the run loop honors harness maxSteps, turnTimeoutMs and compactionThreshold", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const fake = await startFakeOllama();
  const fixture = copyFixture();
  const tmp = tempDir();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    fixture.cleanup();
    tmp.cleanup();
    await fake.close();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await env.service.connections.setLocalModel({
    localModel: "fake:latest",
    ollamaUrl: fake.url,
    localContextWindow: 4096,
    localTimeoutMs: 30_000,
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });

  env.service.updateHarness({ maxSteps: 1, turnTimeoutMs: 5000, compactionThreshold: 0.2 });
  const stepSession = env.service.sessions.createSession(workspace.id);
  const stepHandle = env.service.runControl.startTurn(stepSession.id, { text: "loop-forever", mode: "ask", access: "ask", route: "private" });
  const stepResult = await env.service.runControl.waitForRun(stepHandle.runId);
  assert.equal(stepResult.status, "failed");
  assert.match(stepResult.error ?? "", /^Step limit reached \(1 step\)/);
  const stepMessage = env.service.store.listEvents(stepSession.id).find((event) => event.type === "assistant.message");
  assert.match(String(stepMessage?.data.text ?? ""), /used all of its 1 step/);

  const compactSession = env.service.sessions.createSession(workspace.id);
  env.service.emitEvent(compactSession.id, undefined, "turn.started", { prompt: "old question" });
  env.service.emitEvent(compactSession.id, undefined, "assistant.message", { text: "x".repeat(4000) });
  const compactHandle = env.service.runControl.startTurn(compactSession.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const compactResult = await env.service.runControl.waitForRun(compactHandle.runId);
  assert.equal(compactResult.status, "done", compactResult.error);
  const context = env.service.store.listEvents(compactSession.id).find((event) => event.type === "note" && event.data.kind === "context");
  assert.equal(context?.data.budgetTokens, 2000);
  assert.equal(context?.data.compacted, true);

  const slowSession = env.service.sessions.createSession(workspace.id);
  const started = Date.now();
  const slowHandle = env.service.runControl.startTurn(slowSession.id, { text: "slow-turn", mode: "ask", access: "ask", route: "private" });
  const slowResult = await env.service.runControl.waitForRun(slowHandle.runId);
  const elapsed = Date.now() - started;
  assert.equal(slowResult.status, "failed");
  assert.match(slowResult.error ?? "", /timeout|timed out|aborted/i);
  assert.ok(elapsed >= 4500 && elapsed < 7500, `timeout took ${elapsed} ms`);
  assert.equal(fake.chatCalls(), 3);
});

type ScriptedChunk = Record<string, unknown>;

function textReply(text: string): ScriptedChunk[] {
  return [
    { message: { content: text }, done: false },
    { done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 1 },
  ];
}

function toolReply(calls: Array<{ name: string; arguments: Record<string, unknown> }>, doneReason = "stop"): ScriptedChunk[] {
  return [
    { message: { content: "", tool_calls: calls.map((call) => ({ function: call })) }, done: false },
    { done: true, done_reason: doneReason, prompt_eval_count: 1, eval_count: 1 },
  ];
}

// Each /api/chat request gets the next scripted reply; the last reply repeats.
function startScriptedOllama(replies: ScriptedChunk[][], delayMs: (requestIndex: number) => number = () => 0): Promise<{
  url: string;
  requests: Array<{ messages: Array<{ role: string; content?: string }> }>;
  close: () => Promise<void>;
}> {
  const requests: Array<{ messages: Array<{ role: string; content?: string }>; model?: string }> = [];
  const server = createFakeServer(async (req, res) => {
    if (req.method === "GET" && req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { messages: Array<{ role: string; content?: string }>; stream?: boolean };
    requests.push(body);
    // A request for notes is answered here, so that the replies of a test need not foresee one.
    const script = asksForNotes(body) ? textReply(notesOn(body)) : replies[Math.min(requests.filter((sent) => !asksForNotes(sent)).length - 1, replies.length - 1)];
    const wait = delayMs(requests.length - 1);
    setTimeout(() => {
      if (res.writableEnded) return;
      if (body.stream === false) {
        // Non-streaming callers (the subagent) get one JSON object with the whole reply.
        const last = script[script.length - 1] as { done_reason?: string };
        const parts = script.map((chunk) => (chunk.message ?? {}) as { content?: string; tool_calls?: unknown[] });
        const message = {
          content: parts.map((part) => part.content ?? "").join(""),
          tool_calls: parts.flatMap((part) => part.tool_calls ?? []),
        };
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ message: { role: "assistant", ...message }, done: true, done_reason: last.done_reason ?? "stop", prompt_eval_count: 1, eval_count: 1 }));
        return;
      }
      res.writeHead(200, { "content-type": "application/x-ndjson" });
      res.end(script.map((chunk) => `${JSON.stringify(chunk)}\n`).join(""));
    }, wait);
  });
  return new Promise((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      resolvePromise({
        url: `http://127.0.0.1:${port}`,
        requests,
        close: () => {
          server.closeAllConnections?.();
          return new Promise<void>((done) => server.close(() => done()));
        },
      });
    });
  });
}

async function scriptedEnv(t: { after: (fn: () => unknown) => void }, replies: ScriptedChunk[][], localContextWindow = 4096, delayMs?: (requestIndex: number) => number) {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const fake = await startScriptedOllama(replies, delayMs);
  const fixture = copyFixture();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    fixture.cleanup();
    await fake.close();
    if (previousDemo !== undefined) process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await env.service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: fake.url, localContextWindow, localTimeoutMs: 30_000 });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  return { fake, env, session, workspace };
}

test("a reply cut off at the length limit runs no tools and the model is asked to continue", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    [{ message: { content: "Plan:", tool_calls: [{ function: { name: "fs_list", arguments: {} } }] }, done: false }, { done: true, done_reason: "length", prompt_eval_count: 1, eval_count: 1 }],
    textReply("Done."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Done.");
  assert.equal(fake.requests.length, 2);
  const second = fake.requests[1].messages;
  assert.equal(second.filter((m) => m.role === "tool").length, 0, "truncated tool calls are not executed");
  assert.ok(second.some((m) => m.role === "user" && /cut off/i.test(m.content ?? "")));
});

test("two cut-off replies in a row end the run with a clear message", async (t) => {
  const cut = [{ message: { content: "Part" }, done: false }, { done: true, done_reason: "length", prompt_eval_count: 1, eval_count: 1 }];
  const { fake, env, session } = await scriptedEnv(t, [cut, cut, textReply("Never reached.")]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "failed");
  assert.match(result.error ?? "", /cut off/i);
  assert.equal(fake.requests.length, 2);
});

test("build mode nudges once when the model narrates a step instead of calling a tool", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [textReply("I'll read the calc file first."), textReply("Done.")]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Done.");
  assert.equal(fake.requests.length, 2);
  assert.ok(fake.requests[1].messages.some((m) => m.role === "user" && m.content === "You described a step but did not call a tool. Call the tool now, or if the work is finished give your final answer."));
});

test("a narrated step is accepted as final after the one nudge, and an empty reply is nudged once", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    [{ done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 0 }],
    textReply("Let me check again, still nothing."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Let me check again, still nothing.");
  assert.equal(fake.requests.length, 2);
});

test("a narrated reply in ask mode ends the turn without a nudge", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [textReply("I'll look into it later."), textReply("Never reached.")]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.text, "I'll look into it later.");
  assert.equal(fake.requests.length, 1);
});

test("the same tool call three times in a row gets a note, and the fifth ends the run with a report", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [toolReply([{ name: "fs_list", arguments: {} }])]);
  env.service.updateHarness({ maxSteps: 10 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "failed");
  assert.match(result.error ?? "", /repeating itself/);
  assert.equal(fake.requests.filter((request) => !/This run ends here/.test(request.messages.at(-1)?.content ?? "")).length, 5, "the fifth identical call does not run");
  assert.match(fake.requests[5].messages.at(-1)?.content ?? "", /^This run ends here: it made the same call again and again/, "a report is asked for");
  const toolMessages = fake.requests[3].messages.filter((m) => m.role === "tool").map((m) => m.content ?? "");
  assert.ok(toolMessages.some((content) => /was called 3 times in a row/.test(content)), "the third identical result carries the note");
  assert.ok(!fake.requests[2].messages.some((m) => m.role === "tool" && /was called 3 times in a row/.test(m.content ?? "")));
});

test("the repeat breaker's message after the third identical call reaches the model and names the tool", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [toolReply([{ name: "fs_list", arguments: {} }]), toolReply([{ name: "fs_list", arguments: {} }]), toolReply([{ name: "fs_list", arguments: {} }]), textReply("Done.")]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const toolContents = (index: number) => fake.requests[index].messages.filter((m) => m.role === "tool").map((m) => m.content ?? "");
  assert.ok(!toolContents(2).some((content) => /different tool or different arguments/.test(content)), "no breaker message after two calls");
  const afterThird = toolContents(3).join("\n");
  assert.match(afterThird, /Tool "fs_list" was called 3 times in a row with the same arguments/);
  assert.match(afterThird, /Use a different tool or different arguments; do not repeat this call\./);
  assert.ok(!afterThird.includes("You are repeating yourself"), "the fixed sentence is gone");
});

test("time spent waiting for the owner to approve does not count against the turn timeout", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_patch", arguments: { path: "src/calc.mjs", oldString: "return a - b;", newString: "return a + b;" } }]),
    toolReply([{ name: "run_check", arguments: { command: "node -e 0" } }]),
    textReply("Done."),
  ]);
  env.service.updateHarness({ turnTimeoutMs: 5000 });
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Fix the calc", mode: "build", access: "ask", route: "private" },
    {
      approve: async () => {
        await new Promise((resolvePromise) => setTimeout(resolvePromise, 6500));
        return "once";
      },
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(fake.requests.length, 3);
});

test("a run cut off by a daemon restart is closed out in its chat, not left running", async (t) => {
  const { FaradayService } = await import("../packages/kernel/src/index.ts");
  const env = await makeService();
  t.after(() => rmSync(dirname(env.dataDir), { recursive: true, force: true }));
  const fixture = copyFixture();
  t.after(fixture.cleanup);
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  const run = {
    id: "run_cut_off",
    sessionId: session.id,
    workspaceId: workspace.id,
    status: "acting" as const,
    mode: "build" as const,
    access: "ask" as const,
    route: "auto" as const,
    model: "demo",
    prompt: "Edit the calc helper",
    startedAt: 1,
  };
  env.service.store.createRun(run);
  env.service.store.appendEvent(session.id, run.id, "turn.started", { prompt: run.prompt });
  env.service.store.appendEvent(session.id, run.id, "tool.started", { toolCallId: "call_1", name: "fs_patch", arguments: {} });
  env.service.close();

  const reopened = new FaradayService({ dataDir: env.dataDir, seedSample: false, startScheduler: false, recoverInterrupted: true });
  t.after(() => reopened.close());
  await reopened.init();
  assert.equal(reopened.store.getRun(run.id)?.status, "failed");
  const types = reopened.store.listEvents(session.id).filter((event) => event.runId === run.id).map((event) => event.type);
  assert.ok(types.includes("turn.failed"), `expected turn.failed, got ${types.join(", ")}`);
  assert.ok(types.includes("tool.finished"), `expected tool.finished, got ${types.join(", ")}`);
});

test("time the owner takes to answer ask_owner does not count against the turn timeout", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "ask_owner", arguments: { question: "Which name should the helper use?" } }]),
    textReply("Done."),
  ]);
  env.service.updateHarness({ turnTimeoutMs: 5000 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Rename the calc helper", mode: "build", access: "ask", route: "private" });
  // The owner answers only after the whole turn budget has passed.
  const answered = new Promise<void>((resolvePromise) => {
    const poll = setInterval(() => {
      const pending = env.service.store.listQuestions().find((question) => question.status === "pending");
      if (!pending) return;
      clearInterval(poll);
      setTimeout(() => {
        env.service.runControl.answerQuestion(pending.id, "use add");
        resolvePromise();
      }, 6500);
    }, 50);
  });
  const result = await env.service.runControl.waitForRun(handle.runId);
  await answered;
  assert.equal(result.status, "done", result.error);
  assert.equal(fake.requests.length, 2);
});

test("changing the composer model during a run leaves that run on its original model", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_patch", arguments: { path: "src/calc.mjs", oldString: "return a - b;", newString: "return a + b;" } }]),
    toolReply([{ name: "run_check", arguments: { command: "node -e 0" } }]),
    textReply("Done."),
  ]);
  const handle = env.service.runControl.startTurn(
    session.id,
    { text: "Fix the calc", mode: "build", access: "ask", route: "private" },
    {
      approve: async () => {
        // The owner picks another local model in the composer while the run is mid-turn.
        await env.service.connections.setLocalModel({ localModel: "other:latest" });
        return "once";
      },
    },
  );
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(fake.requests.length, 3);
  assert.deepEqual(fake.requests.map((request) => (request as { model?: string }).model), ["fake:latest", "fake:latest", "fake:latest"]);
});

test("stopping a run that is waiting on the model ends it without waiting for the model", async (t) => {
  const fake = await startFakeOllama();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    fixture.cleanup();
    await fake.close();
  });
  await env.service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: fake.url, localContextWindow: 4096, localTimeoutMs: 30_000 });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir });
  const session = env.service.sessions.createSession(workspace.id);
  const started = Date.now();
  const handle = env.service.runControl.startTurn(session.id, { text: "slow-turn", mode: "ask", access: "ask", route: "private" });
  await new Promise((resolvePromise) => setTimeout(resolvePromise, 1000));
  env.service.runControl.cancelRun(handle.runId);
  await env.service.runControl.waitForRun(handle.runId);
  const elapsed = Date.now() - started;
  assert.equal(env.service.store.getRun(handle.runId)?.status, "cancelled");
  assert.ok(elapsed < 4000, `stop took ${elapsed} ms; the model reply was still being awaited`);
});

test("stopping a run denies its pending approval and runs no later tool call in the same reply", async (t) => {
  const { env, session, workspace } = await scriptedEnv(t, [
    toolReply([
      { name: "fs_patch", arguments: { path: "src/calc.mjs", oldString: "return a - b;", newString: "return a + b;" } },
      { name: "fs_patch", arguments: { path: "src/calc.mjs", oldString: "return a * b;", newString: "return a / b;" } },
    ]),
    textReply("Done."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  let pending = env.service.store.listApprovals("pending")[0];
  for (let waited = 0; !pending && waited < 10_000; waited += 20) {
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 20));
    pending = env.service.store.listApprovals("pending")[0];
  }
  assert.ok(pending, "expected the first tool call to wait for approval");
  env.service.runControl.cancelRun(handle.runId);
  await env.service.runControl.waitForRun(handle.runId);
  assert.equal(env.service.store.getRun(handle.runId)?.status, "cancelled");
  assert.equal(env.service.store.getApproval(pending.id)?.status, "denied");
  // Approving after Stop must not run the tool.
  assert.equal(env.service.runControl.decideApproval(pending.id, "once"), false);
  assert.equal(env.service.store.listApprovals().length, 1, "the second call never reached approval");
  assert.match(readFileSync(join(workspace.path, "src", "calc.mjs"), "utf8"), /return a - b;/);
});

async function waitForPendingApproval(service: { store: { listApprovals: (status: "pending") => Array<{ id: string }> } }): Promise<{ id: string }> {
  let pending = service.store.listApprovals("pending")[0];
  for (let waited = 0; !pending && waited < 10_000; waited += 20) {
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 20));
    pending = service.store.listApprovals("pending")[0];
  }
  assert.ok(pending, "expected the tool call to wait for approval");
  return pending;
}

test("a cancel that denies a waiting approval says the run was cancelled, while an owner denial keeps its text", async (t) => {
  const patch = { name: "fs_patch", arguments: { path: "src/calc.mjs", oldString: "return a - b;", newString: "return a + b;" } };
  const cancelled = await scriptedEnv(t, [toolReply([patch]), textReply("Done.")]);
  const cancelledRun = cancelled.env.service.runControl.startTurn(cancelled.session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  await waitForPendingApproval(cancelled.env.service);
  cancelled.env.service.runControl.cancelRun(cancelledRun.runId);
  await cancelled.env.service.runControl.waitForRun(cancelledRun.runId);
  const cancelledFinished = cancelled.env.service.store.listEvents(cancelled.session.id).find((event) => event.type === "tool.finished" && event.data.code === "not_approved");
  assert.equal(cancelledFinished?.data.reason, "The run was cancelled before this action was approved.");

  const owner = await scriptedEnv(t, [toolReply([patch]), textReply("Done.")]);
  const ownerRun = owner.env.service.runControl.startTurn(owner.session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  const pending = await waitForPendingApproval(owner.env.service);
  assert.equal(owner.env.service.runControl.decideApproval(pending.id, "deny"), false);
  await owner.env.service.runControl.waitForRun(ownerRun.runId);
  const ownerFinished = owner.env.service.store.listEvents(owner.session.id).find((event) => event.type === "tool.finished" && event.data.code === "not_approved");
  assert.equal(ownerFinished?.data.reason, "The owner did not approve this action.");
});

function distinctSearches(count: number): ScriptedChunk[][] {
  return Array.from({ length: count }, (_, i) => toolReply([{ name: "fs_search", arguments: { query: `needle${i}` } }]));
}

function toolTexts(requests: Array<{ messages: Array<{ role: string; content?: string }> }>, index: number): string[] {
  return requests[index].messages.filter((m) => m.role === "tool").map((m) => m.content ?? "");
}

test("build mode nudges at 10 and 20 looks at the code in a row, and stops the run at 30", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, distinctSearches(40), 32_768);
  env.service.updateHarness({ maxSteps: 40 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "failed");
  assert.match(result.error ?? "", /30 looks at the code in a row/);
  assert.equal(fake.requests.length, 30, "the thirtieth look does not run");
  assert.ok(!toolTexts(fake.requests, 9).some((c) => /looked at the code/.test(c)), "no note before the tenth look");
  assert.ok(toolTexts(fake.requests, 10).some((c) => /You have looked at the code 10 times in a row without changing anything\. You have enough context\. Write the code now with fs_write or fs_patch, then run the check\. If something is truly missing, say exactly what\./.test(c)));
  assert.ok(toolTexts(fake.requests, 20).some((c) => /looked at the code 20 times in a row/.test(c) && /Stop reading/.test(c)), "the twentieth look gets the stronger note");
  const guarded = env.service.store.listMetrics(5000).find((m) => m.kind === "model_call" && m.meta?.runId === handle.runId && m.meta?.explorationNudges !== undefined);
  assert.equal(guarded?.meta?.explorationNudges, 20);
  assert.equal(guarded?.meta?.verifyNudges, 0);
});

test("ask mode does not apply the exploration guard", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, distinctSearches(12), 8192);
  env.service.updateHarness({ maxSteps: 12 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.match(result.error ?? "", /^Step limit reached/, "only the step limit ended it");
  assert.equal(fake.requests.length, 13, "the last step is asked once more, because it called a tool");
  assert.ok(!toolTexts(fake.requests, 11).some((c) => /looked at the code/.test(c)));
});

test("a write resets the exploration streak", async (t) => {
  const write = toolReply([{ name: "fs_write", arguments: { path: "notes.txt", content: "hello" } }]);
  const { fake, env, session } = await scriptedEnv(t, [...distinctSearches(12), write, ...distinctSearches(12).map((r) => r), textReply("Done.")], 32_768);
  env.service.updateHarness({ maxSteps: 30 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const newest = (index: number): string => toolTexts(fake.requests, index).at(-1) ?? "";
  assert.ok(/looked at the code 10 times/.test(newest(10)), "the tenth look before the write gets the note");
  assert.ok(!/looked at the code/.test(newest(22)), "the ninth look after the write gets no note");
  assert.ok(/looked at the code 10 times/.test(newest(23)), "the streak counts again from the write");
});

test("searching again for the same words in a run returns the earlier result, not a second walk", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_search", arguments: { query: "Calc  Total" } }]),
    toolReply([{ name: "fs_search", arguments: { query: " calc total " } }]),
    textReply("Done."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const first = toolTexts(fake.requests, 1).at(-1) ?? "";
  const second = toolTexts(fake.requests, 2).at(-1) ?? "";
  assert.ok(!/already searched/.test(first));
  assert.match(second, /^You already searched for this\. Earlier result: /);
  assert.ok(second.includes(first.slice(0, 40)), "the earlier result is quoted");
});

test("a repeated search returns the whole earlier result, not a cut-off one", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_write", arguments: { path: "many.txt", content: Array.from({ length: 60 }, (_, i) => `bigword line ${i + 1} ${"x".repeat(20)}`).join("\n") } }]),
    toolReply([{ name: "fs_search", arguments: { query: "bigword" } }]),
    toolReply([{ name: "fs_search", arguments: { query: "bigword" } }]),
    textReply("Done."),
  ], 32_768);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const first = toolTexts(fake.requests, 2).at(-1) ?? "";
  const second = toolTexts(fake.requests, 3).at(-1) ?? "";
  assert.match(second, /^You already searched for this\. Earlier result: /);
  assert.ok(second.includes(first.slice(-80)), "the end of the earlier result is still quoted");
});

test("a search after a patch is run again, not answered from the memo", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_write", arguments: { path: "notes.txt", content: "alpha beta\n" } }]),
    toolReply([{ name: "fs_search", arguments: { query: "gamma" } }]),
    toolReply([{ name: "fs_patch", arguments: { path: "notes.txt", oldString: "alpha beta", newString: "alpha gamma" } }]),
    toolReply([{ name: "fs_search", arguments: { query: "gamma" } }]),
    textReply("Done."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const fresh = toolTexts(fake.requests, 4).at(-1) ?? "";
  assert.ok(!/already searched/.test(fresh), "the memo was cleared by the patch");
  assert.match(fresh, /notes\.txt:1: alpha gamma/);
});

test("a search with no matches says so, suggests a shorter word, and lists the top-level files", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [toolReply([{ name: "fs_search", arguments: { query: "zzqxnomatch" } }]), textReply("Done.")]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Fix the calc", mode: "build", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const empty = toolTexts(fake.requests, 1).at(-1) ?? "";
  assert.match(empty, /^No matches for "zzqxnomatch"\. Try one shorter word, or fs_list a folder\./);
  assert.match(empty, /package\.json/);
  assert.match(empty, /README\.md/);
});

const VERIFY_NUDGE = "You changed files but did not run a check afterwards. If the project has tests or a build, run them now, or say in one sentence why you can't. If there is nothing to run, don't write about tests or about what you can't run. Finish with a short report for the person: what you made or changed, the file name, how to open or use it, and in one short sentence that it wasn't tested.";

test("build mode nudges once when the model ends after editing without running a check", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_write", arguments: { path: "notes.mjs", content: "hello" } }]),
    textReply("I wrote the note."),
    textReply("There are no tests or build scripts to run."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Write a note", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "I wrote the note.", "nothing ran after the nudge, so the first reply stands");
  assert.equal(fake.requests.length, 3);
  assert.ok(fake.requests[2].messages.some((m) => m.role === "user" && m.content === VERIFY_NUDGE));
  const counted = env.service.store.listMetrics(5000).find((m) => m.kind === "model_call" && m.meta?.runId === handle.runId && m.meta?.verifyNudges !== undefined);
  assert.equal(counted?.meta?.verifyNudges, 1);
  assert.equal(counted?.meta?.explorationNudges, 0);
  assert.ok(!fake.requests[1].messages.some((m) => m.role === "user" && m.content === VERIFY_NUDGE), "the nudge comes after the reply, not before");
});

test("a check run after the last edit means the final answer is accepted without a nudge", async (t) => {
  const { fake, env, session } = await scriptedEnv(t, [
    toolReply([{ name: "fs_write", arguments: { path: "notes.mjs", content: "hello" } }]),
    toolReply([{ name: "run_check", arguments: { command: "node -e 0" } }]),
    textReply("All checks pass."),
  ]);
  const handle = env.service.runControl.startTurn(session.id, { text: "Write a note", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "All checks pass.");
  assert.equal(fake.requests.length, 3);
  assert.ok(!fake.requests[2].messages.some((m) => m.role === "user" && m.content === VERIFY_NUDGE));
});

test("an fs_edit_lines edit that its own check passed owes no re-check, so the final answer is accepted", async (t) => {
  const { fake, env, session, workspace } = await scriptedEnv(t, [
    toolReply([{ name: "fs_edit_lines", arguments: { path: "calc.mjs", startLine: 1, endLine: 1, replacement: "export const total = 2;" } }]),
    textReply("Changed the total."),
  ]);
  writeFileSync(join(workspace.path, "calc.mjs"), "export const total = 1;\n");
  const handle = env.service.runControl.startTurn(session.id, { text: "Change the total", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Changed the total.");
  assert.equal(fake.requests.length, 2);
  assert.ok(!fake.requests[1].messages.some((m) => m.role === "user" && m.content === VERIFY_NUDGE));
});

test("an fs_edit_lines edit with no checker still gets the re-check nudge", async (t) => {
  const { fake, env, session, workspace } = await scriptedEnv(t, [
    toolReply([{ name: "fs_edit_lines", arguments: { path: "notes.css", startLine: 1, endLine: 1, replacement: "hello" } }]),
    textReply("Changed the note."),
    textReply("Final answer."),
  ]);
  writeFileSync(join(workspace.path, "notes.css"), "alpha\n");
  const handle = env.service.runControl.startTurn(session.id, { text: "Change the note", mode: "build", access: "auto", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Changed the note.");
  assert.ok(fake.requests[2].messages.some((m) => m.role === "user" && m.content === VERIFY_NUDGE));
});

test("a long file read reaches the model capped at 6000 characters in a small window", async (t) => {
  const { fake, env, session, workspace } = await scriptedEnv(t, [toolReply([{ name: "fs_read", arguments: { path: "big.txt" } }]), textReply("Done.")], 8192);
  writeFileSync(join(workspace.path, "big.txt"), Array.from({ length: 400 }, (_, i) => `line ${i} ${"x".repeat(120)}`).join("\n"));
  const handle = env.service.runControl.startTurn(session.id, { text: "Read the big file.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const toolContent = fake.requests[1].messages.find((m) => m.role === "tool")?.content ?? "";
  assert.ok(toolContent.length <= 6000, `tool message ${toolContent.length} chars`);
  assert.match(toolContent, /\[Cut here: line \d+ is next, of 400\./);
});

test("when the run outgrows the model window, old tool outputs make room for notes and the owner sees that", async (t) => {
  const replies = [0, 1, 2, 3, 4].map((i) => toolReply([{ name: "fs_read", arguments: { path: `big${i}.txt` } }]));
  replies.push(textReply("Done."));
  const { fake, env, session, workspace } = await scriptedEnv(t, replies, 12288);
  for (let i = 0; i < 5; i++) {
    writeFileSync(join(workspace.path, `big${i}.txt`), Array.from({ length: 400 }, (_, n) => `line ${n} ${"x".repeat(120)}`).join("\n"));
  }
  const handle = env.service.runControl.startTurn(session.id, { text: "Read the big files.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const last = fake.requests[fake.requests.length - 1].messages;
  assert.ok(last.some((m) => m.role === "user" && /Your notes from earlier[\s\S]*big0\.txt: read, nothing special[\s\S]*- big0\.txt, lines 1-/.test(m.content ?? "")), "the oldest output is now notes");
  assert.ok(!last.some((m) => m.role === "tool" && /line 0 x/.test(m.content ?? "") && /big0/.test(m.content ?? "")), "and its text is gone");
  assert.ok(last.some((m) => m.role === "tool" && /Cut here/.test(m.content ?? "")), "the newest output is still there");
  const note = env.service.store.listEvents(session.id).find((event) => event.type === "note" && /Trimmed \d+ old messages .* kept notes on them/.test(String(event.data.text ?? "")));
  assert.ok(note, "a note says what was trimmed");
});

test("a reply cut off because the context was full shortens old outputs and continues without using up the cut-off limit", async (t) => {
  const fullCut = (path: string): ScriptedChunk[] => [
    { message: { content: "", tool_calls: [{ function: { name: "fs_read", arguments: { path } } }] }, done: false },
    { done: true, done_reason: "length", prompt_eval_count: 11900, eval_count: 150 },
  ];
  // A 12288-token window: the prompt plus reply near it means the context is full.
  const { fake, env, session, workspace } = await scriptedEnv(
    t,
    [
      toolReply([{ name: "fs_read", arguments: { path: "big0.txt" } }]),
      toolReply([{ name: "fs_read", arguments: { path: "big1.txt" } }]),
      toolReply([{ name: "fs_read", arguments: { path: "big2.txt" } }]),
      fullCut("big3.txt"),
      fullCut("big3.txt"),
      textReply("Done."),
    ],
    12288,
  );
  for (const name of ["big0.txt", "big1.txt", "big2.txt"]) {
    writeFileSync(join(workspace.path, name), Array.from({ length: 400 }, (_, n) => `line ${n} ${"x".repeat(120)}`).join("\n"));
  }
  const handle = env.service.runControl.startTurn(session.id, { text: "Read the big files.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.equal(result.text, "Done.");
  const afterCut = fake.requests[4].messages;
  assert.ok(afterCut.some((m) => m.role === "tool" && /earlier output omitted: fs_read big0\.txt/.test(m.content ?? "")), "older output stubbed after a full context");
  assert.ok(afterCut.some((m) => m.role === "user" && /ran out of context/.test(m.content ?? "")), "the model is told its tool calls did not run");
  assert.equal(fake.requests.length, 6, "both full-context cut-offs continued; neither used up the limit");
});

test("the run's metrics count how often context was trimmed", async (t) => {
  const replies = [0, 1, 2, 3, 4].map((i) => toolReply([{ name: "fs_read", arguments: { path: `big${i}.txt` } }]));
  replies.push(textReply("Done."));
  const { env, session, workspace } = await scriptedEnv(t, replies, 8192);
  for (let i = 0; i < 5; i++) {
    writeFileSync(join(workspace.path, `big${i}.txt`), Array.from({ length: 400 }, (_, n) => `line ${n} ${"x".repeat(120)}`).join("\n"));
  }
  const handle = env.service.runControl.startTurn(session.id, { text: "Read the big files.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const counted = env.service.store.listMetrics(5000).find((m) => m.kind === "model_call" && m.meta?.runId === handle.runId && m.meta?.contextTrims !== undefined);
  assert.ok((counted?.meta?.contextTrims as number) >= 1, "the trims are counted");
});

test("in a session with an earlier turn, trimming keeps this run's prompt", async (t) => {
  const replies = [0, 1, 2, 3, 4, 5].map((i) => toolReply([{ name: "fs_read", arguments: { path: `big${i}.txt` } }]));
  replies.push(textReply("Done."));
  const { fake, env, session, workspace } = await scriptedEnv(t, replies, 8192);
  for (let i = 0; i < 6; i++) {
    writeFileSync(join(workspace.path, `big${i}.txt`), Array.from({ length: 400 }, (_, n) => `line ${n} ${"x".repeat(120)}`).join("\n"));
  }
  env.service.emitEvent(session.id, undefined, "turn.started", { prompt: "An earlier question." });
  env.service.emitEvent(session.id, undefined, "assistant.message", { text: "An earlier answer." });
  const handle = env.service.runControl.startTurn(session.id, { text: "Read the big files.", mode: "ask", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  const last = fake.requests[fake.requests.length - 1].messages;
  assert.ok(last.some((m) => m.role === "user" && m.content === "Read the big files."), "this run's prompt is still sent");
});

// Six searches in one reply: a subagent gets at most six steps, so the guard can only be reached in one step's batch.
function searchBatch(from: number): ScriptedChunk[] {
  return toolReply(Array.from({ length: 6 }, (_, k) => ({ name: "fs_search", arguments: { query: `needle${from + k}` } })));
}

test("a subagent that keeps searching is nudged and stopped", async (t) => {
  const delegate = toolReply([{ name: "subagent", arguments: { prompt: "Find the needle in this project.", role: "explore" } }]);
  const batches = [0, 1, 2, 3, 4].map((i) => searchBatch(i * 6));
  const { fake, env, session } = await scriptedEnv(t, [delegate, ...batches, textReply("Done.")]);
  env.service.updateHarness({ maxSteps: 10 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Use a subagent to find the needle.", mode: "build", access: "ask", route: "private" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  // Requests 1-5 belong to the subagent (one per step); request 0 is the main delegation and request 6 the main final reply.
  assert.equal(fake.requests.length, 7);
  const subagentNote = env.service.store.listEvents(session.id).find((event) => event.type === "note" && event.data.kind === "subagent");
  assert.equal(subagentNote?.data.steps, 5, "the subagent stopped in its fifth step");
  assert.match(String(subagentNote?.data.text ?? ""), /stopped after 30 looks at the code in a row/);
  assert.doesNotMatch(String(subagentNote?.data.text ?? ""), /step-limit/);
  // Results of step N arrive in request N+1: the tenth look is in step 2 (request 3), the twentieth in step 4 (request 5).
  assert.ok(toolTexts(fake.requests, 3).some((c) => /You have looked at the code 10 times in a row/.test(c) && !/fs_write|fs_patch/.test(c)), "the tenth look gets a read-only nudge");
  assert.ok(toolTexts(fake.requests, 5).some((c) => /looked at the code 20 times in a row/.test(c)), "the twentieth look gets the stronger nudge");
});

test("a cancelled subagent stops at its next step and reports cancelled", async (t) => {
  const delegate = toolReply([{ name: "subagent", arguments: { prompt: "Find the needle in this project.", role: "explore" } }]);
  const { fake, env, session } = await scriptedEnv(
    t,
    [delegate, toolReply([{ name: "fs_search", arguments: { query: "needle" } }]), textReply("Never reached.")],
    4096,
    (index) => (index === 1 ? 1500 : 0),
  );
  env.service.updateHarness({ maxSteps: 10 });
  const handle = env.service.runControl.startTurn(session.id, { text: "Use a subagent to find the needle.", mode: "build", access: "ask", route: "private" });
  const waitStarted = Date.now();
  while (fake.requests.length < 2 && Date.now() - waitStarted < 5000) await new Promise((resolvePromise) => setTimeout(resolvePromise, 25));
  assert.equal(fake.requests.length, 2, "the subagent is waiting on the model");
  env.service.runControl.cancelRun(handle.runId);
  const result = await env.service.runControl.waitForRun(handle.runId);
  assert.equal(env.service.store.getRun(handle.runId)?.status, "cancelled");
  assert.equal(result.error, "Run cancelled.");
  await new Promise((resolvePromise) => setTimeout(resolvePromise, 2000));
  assert.equal(fake.requests.length, 2, "the subagent sends no further model call and runs no search");
  const subagentNote = env.service.store.listEvents(session.id).find((event) => event.type === "note" && event.data.kind === "subagent");
  assert.match(String(subagentNote?.data.text ?? ""), /cancelled/);
  assert.doesNotMatch(String(subagentNote?.data.text ?? ""), /step limit|step-limit/);
});

const LETTER = `Here is a refund request you can send.\n\nDear team,\n\nI will expect a full refund within 14 days, as the item arrived broken. Please let me know that you have received this.\n\n${"I have attached the receipt and two photos of the damage for your records.\n".repeat(4)}\nYours faithfully`;

test("a full answer that only sounds like a promise is not nudged", async (t) => {
  for (const reply of [`${LETTER}`, "The file is saved. Please let me know if I'll need to change anything.", "I'll remember that you asked. Let me know."]) {
    const { fake, env, session } = await scriptedEnv(t, [textReply(reply), textReply("Never reached.")]);
    const handle = env.service.runControl.startTurn(session.id, { text: "Write a refund request", mode: "build", access: "ask", route: "private" });
    const result = await env.service.runControl.waitForRun(handle.runId);
    assert.equal(result.text, reply);
    assert.equal(fake.requests.length, 1);
  }
});

test("a long answer is kept when the reply to the nudge does not replace it", async (t) => {
  const first = `${LETTER}\n\nI will now add a second version.`;
  for (const [second, kept] of [["I have provided the templates in my previous response.", first], ["", first], [`${first}\n\nAnd the second version, in full.`, `${first}\n\nAnd the second version, in full.`]] as const) {
    const { fake, env, session } = await scriptedEnv(t, [textReply(first), second ? textReply(second) : [{ done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 0 }]]);
    const handle = env.service.runControl.startTurn(session.id, { text: "Write a refund request", mode: "build", access: "ask", route: "private" });
    const result = await env.service.runControl.waitForRun(handle.runId);
    assert.equal(result.text, kept);
    assert.equal(fake.requests.length, 2);
  }
});

test("a promise to act is still nudged, whatever the wording", async (t) => {
  for (const reply of ["I'll now create the file.", "Sure. Let me start by reading the project.", "Next, I will run the tests.", "I’m going to write it now."]) {
    const { fake, env, session } = await scriptedEnv(t, [textReply(reply), textReply("Done.")]);
    const handle = env.service.runControl.startTurn(session.id, { text: "Make the file", mode: "build", access: "ask", route: "private" });
    const result = await env.service.runControl.waitForRun(handle.runId);
    assert.equal(result.text, "Done.", reply);
    assert.equal(fake.requests.length, 2, reply);
  }
});

test("no check is asked for after a document, or code with nothing to test it", async (t) => {
  for (const [path, bare] of [["letter.txt", false], ["docs/plan.md", false], ["site/page.html", true]] as const) {
    const { fake, env, session, workspace } = await scriptedEnv(t, [toolReply([{ name: "fs_write", arguments: { path, content: "hello" } }]), textReply("I made the file."), textReply("Never reached.")]);
    if (bare) {
      rmSync(join(workspace.path, "package.json"));
      rmSync(join(workspace.path, "test"), { recursive: true, force: true });
      rmSync(join(workspace.path, "tests"), { recursive: true, force: true });
    }
    const handle = env.service.runControl.startTurn(session.id, { text: "Make it", mode: "build", access: "auto", route: "private" });
    const result = await env.service.runControl.waitForRun(handle.runId);
    assert.equal(result.text, "I made the file.", path);
    assert.equal(fake.requests.length, 2, path);
  }
});

test("in a code project the check is still asked for, and its result reaches the person", async (t) => {
  for (const [command, later, expected] of [
    ["node -e 0", "The test passes.", /^The test passes\.$/],
    ["node -e \"process.exit(1)\"", "I ran it.", /^I ran it\.\n\nThe check did not pass:\n[\s\S]*exit 1/],
    ["node -e \"process.exit(1)\"", "", /^I changed the total\.\n\nThe check did not pass:/],
  ] as const) {
    const { fake, env, session } = await scriptedEnv(t, [
      toolReply([{ name: "fs_write", arguments: { path: "extra.mjs", content: "export const two = 2;" } }]),
      textReply("I changed the total."),
      toolReply([{ name: "run_check", arguments: { command } }]),
      later ? textReply(later) : [{ done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 0 }],
      later ? textReply(later) : [{ done: true, done_reason: "stop", prompt_eval_count: 1, eval_count: 0 }],
    ]);
    const handle = env.service.runControl.startTurn(session.id, { text: "Change it", mode: "build", access: "auto", route: "private" });
    const result = await env.service.runControl.waitForRun(handle.runId);
    assert.ok(fake.requests[2]!.messages.some((m) => m.role === "user" && m.content === VERIFY_NUDGE));
    assert.match(result.text, expected, command);
  }
});
