import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { defaultDataDir, listOllamaModels, probeOllamaModel } from "../packages/kernel/src/index.ts";
import { evaluateAction } from "../packages/kernel/src/policy.ts";
import type { FaradayService } from "../packages/kernel/src/index.ts";
import { copyFixture, makeService, tempDir } from "./helpers.ts";

function startFakeOllama(): Promise<{
  url: string;
  requests: Array<Record<string, unknown>>;
  close: () => Promise<void>;
}> {
  const requests: Array<Record<string, unknown>> = [];
  const server = createFakeServer(async (req, res) => {
    if (req.method === "GET" && req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(
        JSON.stringify({
          models: [
            { name: "fake:latest", size: 1_000_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } },
            { name: "embed-only:latest", size: 10_000_000, capabilities: ["embedding"] },
          ],
        }),
      );
      return;
    }
    if (req.method === "POST" && req.url === "/api/chat") {
      const chunks: Buffer[] = [];
      for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Record<string, unknown>;
      requests.push(body);
      const messages = (body.messages ?? []) as Array<{ role?: string; content?: string; tool_name?: string }>;
      const lastUser = [...messages].reverse().find((message) => message.role === "user")?.content ?? "";
      res.writeHead(200, { "content-type": body.stream ? "application/x-ndjson" : "application/json" });
      if (body.stream === false) {
        const isProbe = Array.isArray(body.tools) && (body.tools as Array<{ function?: { name?: string } }>).some((tool) => tool.function?.name === "lookup_count");
        if (isProbe) {
          res.end(JSON.stringify({ message: { content: "", tool_calls: [{ function: { name: "lookup_count", arguments: { value: 7 } } }] }, prompt_eval_count: 12, eval_count: 3 }));
        } else {
          res.end(JSON.stringify({ message: { content: "plain reply" }, prompt_eval_count: 5, eval_count: 2 }));
        }
        return;
      }
      const write = (value: Record<string, unknown>): void => {
        res.write(`${JSON.stringify(value)}\n`);
      };
      if (lastUser.includes("malformed")) {
        const sawToolError = messages.some((message) => message.role === "tool" && String(message.content ?? "").includes("TOOL ERROR"));
        if (sawToolError) {
          write({ message: { content: "Recovered from bad JSON." }, done: false });
          write({ done: true, prompt_eval_count: 20, eval_count: 5 });
        } else {
          write({ message: { content: "Trying a tool. ", tool_calls: [{ function: { name: "fs_read", arguments: "{bad" } }] }, done: false });
          write({ done: true, prompt_eval_count: 10, eval_count: 4 });
        }
        res.end();
        return;
      }
      if (lastUser.includes("Ask me which file")) {
        const sawAnswer = messages.some((message) => message.role === "tool" && String(message.content ?? "").includes("Owner answered: src/calc.mjs"));
        if (!sawAnswer) {
          write({ message: { content: "Checking. " }, done: false });
          write({ message: { content: "", tool_calls: [{ function: { name: "ask_owner", arguments: { question: "Which file should I read?" } } }] }, done: false });
          write({ done: true, prompt_eval_count: 15, eval_count: 7 });
        } else {
          write({ message: { content: "Owner said src/calc.mjs." }, done: false });
          write({ done: true, prompt_eval_count: 18, eval_count: 6 });
        }
        res.end();
        return;
      }
      write({ message: { content: "Done." }, done: false });
      write({ done: true, prompt_eval_count: 8, eval_count: 2 });
      res.end();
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
        requests,
        close: () => new Promise<void>((done) => server.close(() => done())),
      });
    });
  });
}

test("defaultDataDir keeps v2 separate from v1 and respects FARADAY_HOME and XDG_DATA_HOME", () => {
  const previousHome = process.env.FARADAY_HOME;
  const previousXdg = process.env.XDG_DATA_HOME;
  try {
    process.env.FARADAY_HOME = "/tmp/custom-faraday";
    assert.equal(defaultDataDir(), resolve("/tmp/custom-faraday"));
    delete process.env.FARADAY_HOME;
    process.env.XDG_DATA_HOME = "/tmp/xdg-home";
    assert.equal(defaultDataDir(), resolve("/tmp/xdg-home/faraday/v2"));
    delete process.env.XDG_DATA_HOME;
    assert.equal(defaultDataDir(), join(homedir(), ".local", "share", "faraday", "v2"));
  } finally {
    if (previousHome === undefined) delete process.env.FARADAY_HOME;
    else process.env.FARADAY_HOME = previousHome;
    if (previousXdg === undefined) delete process.env.XDG_DATA_HOME;
    else process.env.XDG_DATA_HOME = previousXdg;
  }
});

test("Ollama helpers list models, require tools capability and prove a real tool call", async (t) => {
  const fake = await startFakeOllama();
  t.after(() => fake.close());
  const models = await listOllamaModels(fake.url);
  assert.equal(models.length, 2);
  assert.equal(models.find((model) => model.name === "fake:latest")?.tools, true);
  assert.equal(models.find((model) => model.name === "embed-only:latest")?.tools, false);
  const passed = await probeOllamaModel(fake.url, "fake:latest");
  assert.equal(passed.ok, true, passed.detail);
  assert.deepEqual(passed.toolCall, { name: "lookup_count", arguments: { value: 7 } });
  const noTools = await probeOllamaModel(fake.url, "embed-only:latest");
  assert.equal(noTools.ok, false);
  assert.match(noTools.detail, /tools capability/i);
  const missing = await probeOllamaModel(fake.url, "not-installed:1b");
  assert.equal(missing.ok, false);
  assert.match(missing.detail, /not installed/i);
});

test("benchmark fails clearly when the requested local model is missing", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const fake = await startFakeOllama();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    await fake.close();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await env.service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: fake.url });
  await assert.rejects(
    () => env.service.ops.runBenchmark({ model: "missing:1b", timeoutMs: 5000 }),
    /not installed in Ollama/,
  );
});

test("local model run streams deltas, waits for ask_owner and preserves a proved passport", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const fake = await startFakeOllama();
  const fixture = copyFixture();
  const env = await makeService();
  t.after(async () => {
    env.cleanup();
    fixture.cleanup();
    await fake.close();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await env.service.connections.setLocalModel({
    localModel: "fake:latest",
    ollamaUrl: fake.url,
    localContextWindow: 8192,
    localTimeoutMs: 30_000,
  });
  assert.equal(env.service.config.config.models.localModel, "fake:latest");
  assert.equal(env.service.config.config.models.localContextWindow, 8192);

  const testResult = await env.service.connections.testLocalModel("fake:latest");
  assert.equal(testResult.ok, true, testResult.detail);
  assert.equal(env.service.passports.get("model", "ollama:fake:latest")?.status, "proven");
  await env.service.connections.refreshPassports();
  assert.equal(env.service.passports.get("model", "ollama:fake:latest")?.status, "proven", "refresh keeps the proved passport");

  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir, name: "Local test" });
  const session = env.service.sessions.createSession(workspace.id);
  let questionId = "";
  const unsubscribe = env.service.subscribe((event) => {
    if (event.type === "question.asked") {
      const question = event.data.question as { id?: string };
      if (question?.id) {
        questionId = question.id;
        setTimeout(() => {
          try {
            env.service.runControl.answerQuestion(question.id as string, "src/calc.mjs");
          } catch {
            // run failed before the answer
          }
        }, 20);
      }
    }
  });
  const handle = env.service.runControl.startTurn(session.id, { text: "Ask me which file to read, then answer.", mode: "ask", access: "ask", route: "auto" });
  const result = await env.service.runControl.waitForRun(handle.runId);
  unsubscribe();
  assert.equal(result.status, "done", result.error);
  assert.match(result.text, /Owner said src\/calc\.mjs/);
  assert.ok(questionId.length > 0, "a question was asked");
  assert.equal(env.service.store.getQuestion(questionId)?.status, "answered");
  assert.equal(env.service.store.getQuestion(questionId)?.answer, "src/calc.mjs");
  const events = env.service.store.listEvents(session.id);
  assert.ok(events.some((event) => event.type === "assistant.delta" && String(event.data.text).includes("Checking.")));
  assert.ok(events.some((event) => event.type === "question.asked"));
  assert.ok(events.some((event) => event.type === "question.answered" && event.data.answer === "src/calc.mjs"));
  const modelMetric = env.service.store.listMetrics(200).find((metric) => metric.kind === "model_call" && metric.meta?.runId === handle.runId);
  assert.equal(typeof modelMetric?.meta?.ttftMs, "number");
  const streamChat = fake.requests.find((body) => body.stream === true);
  assert.equal(streamChat?.think, false);
  assert.equal((streamChat?.options as { num_ctx?: number } | undefined)?.num_ctx, 8192);

  // Malformed tool arguments are reported to the model and retried, not executed.
  const retrySession = env.service.sessions.createSession(workspace.id);
  const retryHandle = env.service.runControl.startTurn(retrySession.id, { text: "Please test malformed arguments.", mode: "ask", access: "ask", route: "auto" });
  const retryResult = await env.service.runControl.waitForRun(retryHandle.runId);
  assert.equal(retryResult.status, "done", retryResult.error);
  assert.match(retryResult.text, /Recovered from bad JSON/);
  const retryEvents = env.service.store.listEvents(retrySession.id);
  assert.ok(retryEvents.some((event) => event.type === "note" && event.data.kind === "retry"));
  assert.ok(!retryEvents.some((event) => event.type === "tool.requested" && event.data.name === "fs_read"), "malformed arguments are not executed");
});

test("harness benchmark runs fixed scenarios in temp copies and records the report", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  const report = await env.service.ops.runBenchmark({ timeoutMs: 30_000 });
  assert.equal(report.total, 7);
  assert.equal(report.scenarios.length, 7);
  for (const id of ["explain", "fix_check", "plan", "review", "approval_deny", "approval_allow", "helper_mock"]) {
    assert.ok(report.scenarios.some((scenario) => scenario.id === id), `missing scenario ${id}`);
  }
  assert.equal(typeof report.passRate, "number");
  assert.equal(typeof report.avgLatencyMs, "number");
  assert.equal(typeof report.toolPassRate, "number");
  const stored = env.service.store.listBenchmarks(5);
  assert.equal(stored[0]?.id, report.id);
  const brief = env.service.ops.brief().lines.map((line) => line.label);
  assert.ok(brief.includes("Monitor"));
  const monitor = await env.service.ops.runMonitor({ timeoutMs: 30_000 });
  assert.equal(monitor.benchmark.total, 7);
  assert.match(env.service.ops.monitorReport(), /Last monitor/);
  const job = env.service.ops.installMonitorJob({ kind: "every", minutes: 300 });
  assert.match(job.prompt, /harness monitor/i);
  assert.equal(env.service.ops.installMonitorJob({ kind: "every", minutes: 300 }).id, job.id);
});

test("new harness tools are registered and update_plan emits plan updates", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_FORCE_DEMO = "1";
  const env = await makeService();
  t.after(() => {
    env.cleanup();
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  for (const name of ["run_background", "process", "update_plan", "ask_owner", "web_search", "git_status", "git_diff", "browser_check", "harness_monitor"]) {
    assert.ok(env.service.tools.has(name), `tool ${name} is registered`);
  }
  const workspace = env.service.sessions.addWorkspace({ path: tempDir().dir, name: "Tool test" });
  const session = env.service.sessions.createSession(workspace.id);
  const toolCtx = {
    workspace,
    sessionId: session.id,
    runId: "run_test",
    privateMode: true,
    callbacks: {
      searchMemory: () => "",
      addMemory: () => "",
      draftMail: () => "",
      delegate: async () => "",
      subagent: async () => "",
      spawnBackground: async () => "",
      manageProcess: async () => "",
      askOwner: async () => "yes",
      updatePlan: (goal: string, steps: Array<{ title: string; status: string }>) => `${goal}:${steps.length}`,
      webSearch: async () => "",
      gitInfo: async () => "",
      browserCheck: async () => "",
      monitorReport: () => "",
    },
  };
  const updatePlan = env.service.tools.get("update_plan");
  assert.ok(updatePlan);
  const result = await updatePlan.run({ goal: "Ship", steps: [{ title: "Read", status: "in_progress" }, { title: "Write", status: "pending" }] }, toolCtx);
  assert.equal(result.ok, true);
  assert.match(result.output, /Ship:2/);
  const action = await updatePlan.action({ goal: "Ship", steps: ["Read"] }, toolCtx);
  for (const mode of ["build", "plan"] as const) {
    const verdict = evaluateAction(action, { workspace, sessionId: session.id, runId: "run_test", mode, access: "ask", privateMode: true, sandboxProven: true, autonomous: false, grants: [] });
    assert.equal(verdict.verdict, "allow", `writing down the plan needs no approval in ${mode} mode`);
  }
});

test("background processes are visible only inside their own session", async (t) => {
  const env = await makeService();
  const fixture = copyFixture();
  t.after(() => {
    env.cleanup();
    fixture.cleanup();
  });
  const workspace = env.service.sessions.addWorkspace({ path: fixture.dir, name: "Process test" });
  const sessionA = env.service.sessions.createSession(workspace.id);
  const sessionB = env.service.sessions.createSession(workspace.id);
  const svc = env.service as unknown as {
    spawnBackgroundProcess: (...args: unknown[]) => Promise<string>;
    manageBackgroundProcess: (...args: unknown[]) => Promise<string>;
  };
  const out = await svc.spawnBackgroundProcess(workspace, sessionA.id, "run_proc_test", true, "echo background-secret-token; sleep 2", false);
  const processId = /Started background process (proc_[a-z0-9]+)/.exec(out)?.[1];
  assert.ok(processId, "process id returned");
  const listB = await svc.manageBackgroundProcess(sessionB.id, workspace.id, "list", undefined, 20);
  assert.doesNotMatch(listB, /background-secret-token|proc_/);
  await assert.rejects(
    () => svc.manageBackgroundProcess(sessionB.id, workspace.id, "logs", processId, 20),
    /No background process/,
  );
  const logsA = await svc.manageBackgroundProcess(sessionA.id, workspace.id, "logs", processId, 20);
  assert.match(logsA, /background-secret-token/);
  await svc.manageBackgroundProcess(sessionA.id, workspace.id, "stop", processId, 20);
});
