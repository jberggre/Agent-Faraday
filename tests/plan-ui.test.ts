// Tests for creating a plan from chat (planTaskFlow) and the PlanCard / WorkPage wiring.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import type { RoutedPlan } from "@faraday/protocol";
import { plainPlanError, requestPlan } from "../apps/web/src/planTaskFlow.ts";

function samplePlan(overrides: Partial<RoutedPlan> = {}): RoutedPlan {
  return {
    id: "plan-42",
    task: "Write unit tests for the parser",
    private: false,
    origin: "owner",
    state: "proposed",
    steps: [
      {
        id: "s1",
        title: "Read parser code",
        kind: "research",
        dependsOn: [],
        provider: "openrouter",
        model: "qwen-small",
        reason: "Fast for reading",
        estimate: "1 requests, about 30s",
        reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
      },
    ],
    ...overrides,
  };
}

test("requestPlan trims the task and returns the created plan", async () => {
  const calls: Array<{ task: string; sessionId: string }> = [];
  const result = await requestPlan("  Write unit tests  ", "sess-1", async (task, sessionId) => {
    calls.push({ task, sessionId });
    return samplePlan({ task });
  });
  assert.deepEqual(calls, [{ task: "Write unit tests", sessionId: "sess-1" }]);
  assert.equal(result.ok, true);
  if (result.ok) {
    assert.equal(result.plan.id, "plan-42");
    assert.equal(result.plan.task, "Write unit tests");
  }
});

test("requestPlan rejects a blank task without calling create", async () => {
  let called = false;
  const result = await requestPlan("   \n\t  ", "sess-1", async () => {
    called = true;
    return samplePlan();
  });
  assert.equal(called, false);
  assert.equal(result.ok, false);
  if (!result.ok) {
    assert.equal(result.plansOff, false);
    assert.equal(result.error, "Type what you want to plan first.");
  }
});

test("requestPlan turns daemon 'plans are off' into a plain-English message", async () => {
  const err = Object.assign(new Error("plans are off"), { status: 404 });
  const result = await requestPlan("Check logs", "sess-1", async () => {
    throw err;
  });
  assert.deepEqual(result, {
    ok: false,
    error: "Plans are turned off",
    plansOff: true,
  });
});

test("plainPlanError treats generic 404 route errors as plans turned off, but keeps 'no plan' errors", () => {
  const route404 = Object.assign(new Error("Request failed (404)"), { status: 404 });
  assert.deepEqual(plainPlanError(route404), {
    message: "Plans are turned off",
    plansOff: true,
  });

  const missingPlan = Object.assign(new Error("no plan plan-9"), { status: 404 });
  assert.deepEqual(plainPlanError(missingPlan), {
    message: "no plan plan-9",
    plansOff: false,
  });

  const badRequest = Object.assign(new Error("a task is required"), { status: 400 });
  assert.deepEqual(plainPlanError(badRequest), {
    message: "a task is required",
    plansOff: false,
  });
});

test("WorkPage wires Plan task button to createPlan only when plans are enabled and passes planId to SessionPlanCard", () => {
  const workPage = readFileSync(new URL("../apps/web/src/pages/WorkPage.tsx", import.meta.url), "utf8");
  assert.match(workPage, /import\s+\{\s*createPlan,\s*probePlansEnabled\s*\}\s+from\s+"\.\.\/planApi\.ts"/);
  assert.match(workPage, /import\s+\{\s*requestPlan\s*\}\s+from\s+"\.\.\/planTaskFlow\.ts"/);
  assert.match(workPage, /requestPlan\(content,\s*sessionId,\s*createPlan\)/);
  assert.match(workPage, /onPlan=\{plansEnabled \? \(\) => void planTask\(detail\.session\.id, text\) : undefined\}/);
  assert.match(workPage, /Plan task/);
  assert.match(workPage, /<SessionPlanCard\s+sessionId=\{detail\.session\.id\}\s+planId=\{planIdsBySession\[detail\.session\.id\]\s*\?\?\s*detail\.planId\}\s+notify=\{notify\}\s*\/>/);
});

test("planApi exports probePlansEnabled using GET /plans/__probe__ and caches once per tab", () => {
  const planApi = readFileSync(new URL("../apps/web/src/planApi.ts", import.meta.url), "utf8");
  assert.match(planApi, /export async function probePlansEnabled/);
  assert.match(planApi, /\/plans\/__probe__/);
  assert.match(planApi, /cachedPlansEnabled/);
  assert.match(planApi, /\^no plan __probe__\$/);
});

test("SessionPlanCard accepts an optional planId prop and refreshes after actions", () => {
  const planCard = readFileSync(new URL("../apps/web/src/PlanCard.tsx", import.meta.url), "utf8");
  assert.match(planCard, /planId\?:\s*string\s*\|\s*null/);
  assert.match(planCard, /recoverPlanIdForSession\(sessionId\)/);
  assert.match(planCard, /const planId = planIdProp \?\? recoveredPlanId/);
  assert.match(planCard, /const fresh = await loadPlan\(plan\.id\)/);
  assert.match(planCard, /approvePlan\(view\.plan\.id\)/);
  assert.match(planCard, /rejectPlan\(view\.plan\.id\)/);
  assert.match(planCard, /removePlanStep\(view\.plan\.id,\s*stepId\)/);
  assert.match(planCard, /editPlanStep\(view\.plan\.id,\s*stepId,\s*change\)/);
});

test("planApi persists planId in localStorage and recovers from daemon session endpoint", () => {
  const planApi = readFileSync(new URL("../apps/web/src/planApi.ts", import.meta.url), "utf8");
  assert.match(planApi, /localStorage\?\.getItem/);
  assert.match(planApi, /localStorage\?\.setItem/);
  assert.match(planApi, /export async function recoverPlanIdForSession/);
  assert.match(planApi, /\/sessions\/\$\{sessionId\}/);
});

test("SessionPlanCard polls while approved or running, cleans up the timer, and PlanCard renders LocalOffer", () => {
  const planCard = readFileSync(new URL("../apps/web/src/PlanCard.tsx", import.meta.url), "utf8");
  assert.match(planCard, /shouldPollPlan\(planState\)/);
  assert.match(planCard, /setInterval\(/);
  assert.match(planCard, /clearInterval\(timer\)/);
  assert.match(planCard, /view\.offer\s*&&/);
  assert.match(planCard, /view\.offer\.title/);
  assert.match(planCard, /view\.offer\.body/);
});
