// End-to-end plan flow with fakes (plan 2 task 11), through a temp-data-folder daemon:
// "summarize this and then build a function" becomes a proposed plan with two routed steps and a
// verify step on another provider; nothing runs before approval; approval runs the steps in order
// through fake runners and the ledger records usage once per step; a usage limit stops the plan with
// a local offer; a route that changed before dispatch sends the plan back for approval.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { createFaradayServer, type FaradayServer } from "../apps/daemon/src/server.ts";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { tempDir } from "./helpers.ts";

const TOKEN = "plan-e2e-token";
const NOW = "2026-12-20T12:00:00.000Z";
const TWO_STEPS = JSON.stringify({
  steps: [
    { id: "s1", title: "Summarize this", kind: "research", dependsOn: [] },
    { id: "s2", title: "Build a function", kind: "build", dependsOn: ["s1"] },
  ],
});

type Json = Record<string, any>;

test("a two-step task is planned, approved, run in order, recorded, limited and re-checked", async (t) => {
  const previous = process.env.FARADAY_PLANS;
  process.env.FARADAY_PLANS = "1";
  const tmp = tempDir();
  const dataDir = join(tmp.dir, "data");
  const work = join(tmp.dir, "work");
  mkdirSync(join(tmp.dir, "web"), { recursive: true });
  mkdirSync(work, { recursive: true });
  const ran: string[] = [];
  const running: FaradayServer = await createFaradayServer({
    dataDir,
    port: 0,
    seedSample: false,
    startScheduler: false,
    token: TOKEN,
    webDist: join(tmp.dir, "web"),
    plans: {
      now: () => NOW,
      plannerModel: () => async () => TWO_STEPS,
      readyProviders: () => new Set(["agy", "copilot"]),
      runners: {
        helper: async (id, mode, ctx) => {
          ran.push(`${ctx.step.id}@${id}:${mode}`);
          if (ctx.plan.task.includes("limit") && ctx.step.kind === "build") {
            throw new Error(`${id} build failed: 429 Too Many Requests. Usage limit reached, try again in 2 hours.`);
          }
          return `${ctx.step.id} result`;
        },
        local: async () => {
          throw new Error("the e2e plans never run locally");
        },
      },
    },
  });
  const ledgerDb = new DatabaseSync(join(dataDir, "ledger.db"));
  t.after(async () => {
    ledgerDb.close();
    const closed = running.close();
    running.server.closeAllConnections?.();
    await closed;
    tmp.cleanup();
    if (previous === undefined) delete process.env.FARADAY_PLANS;
    else process.env.FARADAY_PLANS = previous;
  });
  const workspace = running.service.sessions.addWorkspace({ path: work, name: "Work" });
  const sessionId = running.service.sessions.createSession(workspace.id, "e2e").id;
  const base = running.url.replace(/\/$/, "");
  const call = async (method: string, path: string, body?: unknown) => {
    const res = await fetch(`${base}${path}`, {
      method,
      headers: { authorization: `Bearer ${TOKEN}`, "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: res.status, json: JSON.parse(await res.text()) as Json };
  };
  const settle = async (id: string): Promise<Json> => {
    for (let i = 0; i < 200; i += 1) {
      const got = (await call("GET", `/api/plans/${id}`)).json;
      if (got.lastRun !== undefined) return got;
      await new Promise((r) => setTimeout(r, 10));
    }
    assert.fail(`plan ${id} never finished`);
  };
  const usageKeys = (planId: string): string[] =>
    (ledgerDb.prepare("SELECT idem_key FROM usage_event WHERE idem_key LIKE ? ORDER BY idem_key").all(`${planId}:%`) as Array<{ idem_key: string }>)
      .map((row) => row.idem_key);
  const holds = (planId: string): number =>
    (ledgerDb.prepare("SELECT COUNT(*) AS n FROM reservation WHERE run_id = ?").get(planId) as { n: number }).n;

  // 1. Plan: two routed steps from the task, plus a verify step for the build on a different provider.
  const plan = (await call("POST", "/api/plans", { task: "summarize this and then build a function", sessionId })).json.plan;
  assert.equal(plan.state, "proposed");
  assert.deepEqual(plan.steps.map((s: Json) => [s.id, s.kind]), [["s1", "research"], ["s2", "build"], ["s2-verify", "review"]]);
  assert.ok(plan.steps.every((s: Json) => s.provider !== "local" && typeof s.reason === "string" && s.reason !== ""));
  assert.notEqual(plan.steps[2].provider, plan.steps[1].provider, "the build is reviewed by another provider");
  assert.equal(ran.length, 0, "nothing runs before approval");
  assert.equal(holds(plan.id), 3, "each routed step holds its estimate");

  // 2. Approve: steps run in dependency order, holds are released, usage is recorded once per step.
  assert.equal((await call("POST", `/api/plans/${plan.id}/approve`)).status, 200);
  const finished = await settle(plan.id);
  assert.equal(finished.lastRun.status, "ran");
  assert.equal(finished.plan.state, "done");
  assert.deepEqual(ran, [
    `s1@${plan.steps[0].provider}:research`,
    `s2@${plan.steps[1].provider}:build`,
    `s2-verify@${plan.steps[2].provider}:review`,
  ]);
  assert.equal(holds(plan.id), 0);
  assert.deepEqual(usageKeys(plan.id), [`${plan.id}:s1`, `${plan.id}:s2`, `${plan.id}:s2-verify`]);

  // 3. A usage limit on the build stops the plan with a local offer; the review never starts.
  ran.length = 0;
  const limited = (await call("POST", "/api/plans", { task: "summarize this and then build a function (limit)", sessionId })).json.plan;
  await call("POST", `/api/plans/${limited.id}/approve`);
  const stopped = await settle(limited.id);
  assert.equal(stopped.lastRun.status, "stopped");
  assert.match(stopped.lastRun.offer.title, /out of usage\. Run locally\?/);
  assert.deepEqual(stopped.lastRun.offer.actions, ["Run locally", "Wait", "Cancel"]);
  assert.equal(stopped.plan.state, "failed");
  assert.deepEqual(ran.map((r) => r.split("@")[0]), ["s1", "s2"], "no other provider is started after the limit");
  assert.equal(holds(limited.id), 0);
  const limitRow = ledgerDb.prepare("SELECT source FROM usage_event WHERE idem_key = ?").get(`${limited.id}:s2`) as { source: string };
  assert.equal(limitRow.source, "limit-error");

  // 4. The first step's pool runs dry between approval and dispatch: the plan comes back, nothing runs.
  ran.length = 0;
  const later = (await call("POST", "/api/plans", { task: "summarize this and then build a function", sessionId })).json.plan;
  const first = later.steps[0].provider;
  const poolId = (ledgerDb.prepare("SELECT pool_id FROM pool_member WHERE provider = ?").get(first) as { pool_id: string }).pool_id;
  ledgerDb.prepare(
    `INSERT INTO pool_window (id, pool_id, name, unit, limit_value, limit_source, anchor_kind, length_ms)
     VALUES ('e2e-cap', ?, 'e2e cap', 'requests', 3, 'manual', 'fixed', NULL)`,
  ).run(poolId);
  const ledger = new LedgerStore(ledgerDb);
  ledger.openWindowInstance("e2e-cap", "2026-12-20T00:00:00.000Z", "2026-12-21T00:00:00.000Z");
  ledger.recordUsage({ idemKey: "e2e-drain", at: NOW, provider: first, model: "*", stepKind: "chat", source: "manual", requests: 10, tokensIn: 0, tokensOut: 0, usd: 0 });
  await call("POST", `/api/plans/${later.id}/approve`);
  const again = await settle(later.id);
  assert.equal(again.lastRun.status, "needs-reapproval");
  assert.match(again.lastRun.reason, new RegExp(`approved for ${first}`));
  assert.equal(again.plan.state, "proposed", "the card is shown again");
  assert.equal(ran.length, 0);
});
