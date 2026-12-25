// Plan routes over HTTP against a temp-data-folder daemon: off unless FARADAY_PLANS=1, every route
// behind the token, create returns a proposed plan and runs nothing, edit and remove change a
// proposed plan, approve starts the run, reject cancels. The model and the step runners are fakes.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { createFaradayServer, type FaradayServer } from "../apps/daemon/src/server.ts";
import { tempDir } from "./helpers.ts";

const TOKEN = "plan-route-token";
const TWO_STEPS = JSON.stringify({
  steps: [
    { id: "s1", title: "Summarize this", kind: "research", dependsOn: [] },
    { id: "s2", title: "Build a function", kind: "build", dependsOn: ["s1"] },
  ],
});

type Json = Record<string, any>;

async function startDaemon(t: test.TestContext) {
  const previous = process.env.FARADAY_PLANS;
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  const work = join(tmp.dir, "work");
  const secret = join(tmp.dir, "secret");
  mkdirSync(webDist, { recursive: true });
  mkdirSync(work, { recursive: true });
  mkdirSync(secret, { recursive: true });
  const ran: string[] = [];
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist,
    plans: {
      plannerModel: () => async () => TWO_STEPS,
      readyProviders: () => new Set(["agy", "copilot"]),
      runners: {
        helper: async (id, mode, ctx) => {
          ran.push(`${ctx.step.id}@${id}:${mode}`);
          return "fine";
        },
        local: async (ctx) => {
          ran.push(`${ctx.step.id}@local`);
          return "fine";
        },
      },
    },
  });
  t.after(async () => {
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_PLANS;
    else process.env.FARADAY_PLANS = previous;
  });
  const open = running.service.sessions.addWorkspace({ path: work, name: "Work" });
  const priv = running.service.sessions.addWorkspace({ path: secret, name: "Secret", private: true });
  const session = running.service.sessions.createSession(open.id, "plans");
  const privateSession = running.service.sessions.createSession(priv.id, "private plans");
  const base = running.url.replace(/\/$/, "");
  const call = async (method: string, path: string, body?: unknown, token: string | null = TOKEN) => {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (token !== null) headers.authorization = `Bearer ${token}`;
    const res = await fetch(`${base}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    return { status: res.status, json: JSON.parse(await res.text()) as Json };
  };
  return { call, ran, sessionId: session.id, privateSessionId: privateSession.id };
}

const ROUTES: Array<[string, string]> = [
  ["POST", "/api/plans"],
  ["GET", "/api/plans/plan_x"],
  ["POST", "/api/plans/plan_x/approve"],
  ["POST", "/api/plans/plan_x/steps/s1"],
  ["DELETE", "/api/plans/plan_x/steps/s1"],
  ["POST", "/api/plans/plan_x/reject"],
  ["POST", "/api/plans/plan_x/cancel"],
];

async function waitForState(call: Awaited<ReturnType<typeof startDaemon>>["call"], id: string, states: string[]): Promise<Json> {
  for (let i = 0; i < 100; i += 1) {
    const got = await call("GET", `/api/plans/${id}`);
    if (states.includes(got.json.plan.state)) return got.json;
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.fail(`plan ${id} never reached ${states.join(" or ")}`);
}

test("plans are off by default, and every plan route needs the token either way", async (t) => {
  const { call } = await startDaemon(t);
  delete process.env.FARADAY_PLANS;
  for (const [method, path] of ROUTES) {
    const body = method === "GET" ? undefined : {};
    const off = await call(method, path, body);
    assert.equal(off.status, 404, `${method} ${path}`);
    assert.deepEqual(off.json, { ok: false, error: "plans are off" });
    assert.equal((await call(method, path, body, null)).status, 401);
    assert.equal((await call(method, path, body, "wrong")).status, 401);
  }
  process.env.FARADAY_PLANS = "1";
  for (const [method, path] of ROUTES) {
    assert.equal((await call(method, path, method === "GET" ? undefined : {}, null)).status, 401, `${method} ${path} with the flag on`);
  }
});

test("create, edit, remove, approve and reject over HTTP", async (t) => {
  const { call, ran, sessionId } = await startDaemon(t);
  process.env.FARADAY_PLANS = "1";

  assert.equal((await call("POST", "/api/plans", { sessionId })).status, 400, "a task is required");
  assert.equal((await call("POST", "/api/plans", { task: "x", sessionId: "ses_nope" })).status, 400, "unknown session");
  assert.equal((await call("GET", "/api/plans/plan_nope")).status, 404);

  const made = await call("POST", "/api/plans", { task: "summarize this and then build a function", sessionId });
  assert.equal(made.status, 200);
  const plan = made.json.plan;
  assert.equal(plan.state, "proposed");
  assert.deepEqual(plan.steps.map((s: Json) => s.id), ["s1", "s2", "s2-verify"]);
  assert.equal(ran.length, 0, "nothing runs before approval");

  const edited = await call("POST", `/api/plans/${plan.id}/steps/s1`, { provider: "local" });
  assert.equal(edited.status, 200);
  assert.equal(edited.json.plan.steps[0].provider, "local");
  assert.equal(edited.json.plan.steps[0].reason, "chosen by owner");
  assert.equal((await call("POST", `/api/plans/${plan.id}/steps/s1`, { provider: "evil-cloud" })).status, 400);
  assert.equal((await call("POST", `/api/plans/${plan.id}/steps/s1`, { provider: 7 })).status, 400);
  assert.equal((await call("DELETE", `/api/plans/${plan.id}/steps/s1`)).status, 400, "s2 depends on s1");
  const removed = await call("DELETE", `/api/plans/${plan.id}/steps/s2-verify`);
  assert.deepEqual(removed.json.plan.steps.map((s: Json) => s.id), ["s1", "s2"]);

  const approved = await call("POST", `/api/plans/${plan.id}/approve`);
  assert.equal(approved.status, 200);
  const done = await waitForState(call, plan.id, ["done", "failed"]);
  assert.equal(done.plan.state, "done");
  assert.equal(done.lastRun.status, "ran");
  assert.deepEqual(ran.map((r) => r.split(":")[0]), ["s1@local", `s2@${plan.steps[1].provider}`]);
  assert.equal((await call("POST", `/api/plans/${plan.id}/approve`)).status, 409, "a finished plan is not approved again");

  const other = (await call("POST", "/api/plans", { task: "another", sessionId })).json.plan;
  const rejected = await call("POST", `/api/plans/${other.id}/reject`);
  assert.equal(rejected.json.plan.state, "rejected");
  assert.equal((await call("POST", `/api/plans/${other.id}/approve`)).status, 409);
});

test("a plan made in a private workspace is private and stays local; the body cannot turn that off", async (t) => {
  const { call, ran, privateSessionId } = await startDaemon(t);
  process.env.FARADAY_PLANS = "1";
  const made = await call("POST", "/api/plans", { task: "summarize this", sessionId: privateSessionId, private: false });
  assert.equal(made.status, 200);
  assert.equal(made.json.plan.private, true);
  assert.ok(made.json.plan.steps.every((s: Json) => s.provider === "local"));
  assert.equal((await call("POST", `/api/plans/${made.json.plan.id}/steps/s1`, { provider: "copilot" })).status, 400);
  await call("POST", `/api/plans/${made.json.plan.id}/approve`);
  await waitForState(call, made.json.plan.id, ["done", "failed"]);
  assert.ok(ran.every((r) => r.endsWith("@local")));
});

test("cancelling a running plan via reject stops it and marks it rejected", async (t) => {
  const previous = process.env.FARADAY_PLANS;
  const tmp = tempDir();
  const webDist = join(tmp.dir, "web");
  const work = join(tmp.dir, "work");
  mkdirSync(webDist, { recursive: true });
  mkdirSync(work, { recursive: true });
  const ran: string[] = [];
  let release: (() => void) | undefined;
  const running: FaradayServer = await createFaradayServer({
    dataDir: join(tmp.dir, "data"),
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist,
    plans: {
      plannerModel: () => async () => TWO_STEPS,
      readyProviders: () => new Set(["agy", "copilot"]),
      runners: {
        helper: async (id, _mode, ctx) => {
          ran.push(`${ctx.step.id}@${id}`);
          if (ctx.step.id === "s1") {
            await new Promise<void>((r) => {
              release = r;
            });
          }
          return "fine";
        },
        local: async (ctx) => {
          ran.push(`${ctx.step.id}@local`);
          return "fine";
        },
      },
    },
  });
  t.after(async () => {
    release?.();
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_PLANS;
    else process.env.FARADAY_PLANS = previous;
  });
  process.env.FARADAY_PLANS = "1";
  const open = running.service.sessions.addWorkspace({ path: work, name: "Work" });
  const session = running.service.sessions.createSession(open.id, "cancel plans");
  const base = running.url.replace(/\/$/, "");
  const call = async (method: string, path: string, body?: unknown) => {
    const res = await fetch(`${base}${path}`, {
      method,
      headers: { "content-type": "application/json", authorization: `Bearer ${TOKEN}` },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: res.status, json: JSON.parse(await res.text()) as Json };
  };
  const made = await call("POST", "/api/plans", { task: "cancel while running", sessionId: session.id });
  const id = made.json.plan.id;
  await call("POST", `/api/plans/${id}/approve`);
  await waitForState(call, id, ["running"]);
  const cancelled = await call("POST", `/api/plans/${id}/cancel`);
  assert.equal(cancelled.status, 200);
  assert.equal(cancelled.json.plan.state, "rejected");
  release?.();
  await new Promise((r) => setTimeout(r, 20));
  const after = await call("GET", `/api/plans/${id}`);
  assert.equal(after.json.plan.state, "rejected");
  assert.equal(ran.length, 1);
});

test("GET /api/sessions/:id includes planId when plans are enabled and omits it when off", async (t) => {
  const { call, sessionId } = await startDaemon(t);
  delete process.env.FARADAY_PLANS;
  const offRes = await call("GET", `/api/sessions/${sessionId}`);
  assert.equal(offRes.status, 200);
  assert.equal("planId" in offRes.json, false);

  process.env.FARADAY_PLANS = "1";
  const noneRes = await call("GET", `/api/sessions/${sessionId}`);
  assert.equal(noneRes.status, 200);
  assert.equal("planId" in noneRes.json, false);

  const made = await call("POST", "/api/plans", { task: "remember me across reload", sessionId });
  assert.equal(made.status, 200);
  const withPlan = await call("GET", `/api/sessions/${sessionId}`);
  assert.equal(withPlan.status, 200);
  assert.equal(withPlan.json.planId, made.json.plan.id);
});
