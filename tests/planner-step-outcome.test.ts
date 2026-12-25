// One StepOutcome type: dispatchPlan owns it, the ACP runner's outcome maps into it, and a step's
// detail text reaches the reason a stopped plan gives.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { RoutedStep } from "@faraday/protocol";
import { toStepOutcome, type AcpOutcome, type StepOutcome as AcpStepOutcome } from "../packages/kernel/src/acp/acpRunner.ts";
import { dispatchPlan, type StepOutcome } from "../packages/kernel/src/planner/dispatchPlan.ts";
import { makeRunStep } from "../packages/kernel/src/planner/planRunStep.ts";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { PlanStore } from "../packages/kernel/src/planner/planStore.ts";

const AT = "2026-12-20T12:00:00.000Z";

test("the ACP runner's StepOutcome is the dispatch StepOutcome", () => {
  // Both directions compile only when the two names are the same type.
  const fromDispatch: AcpStepOutcome = { ok: true, kind: "done", detail: "x" } satisfies StepOutcome;
  const fromAcp: StepOutcome = fromDispatch;
  assert.equal(fromAcp.detail, "x");
});

test("an ACP outcome maps to a StepOutcome: text becomes the artifact, the reason becomes detail", () => {
  const acp: AcpOutcome = { ok: false, kind: "error", reason: "needs-sign-in", text: "please log in" };
  assert.deepEqual(toStepOutcome(acp), { ok: false, kind: "error", detail: "needs-sign-in", artifact: "please log in" });
  const done: AcpOutcome = { ok: true, kind: "done", text: "" };
  assert.deepEqual(toStepOutcome(done), { ok: true, kind: "done" });
  const limited: AcpOutcome = { ok: false, kind: "limit", resetAt: "2026-12-21T00:00:00.000Z", text: "quota" };
  assert.deepEqual(toStepOutcome(limited), {
    ok: false,
    kind: "limit",
    resetAt: "2026-12-21T00:00:00.000Z",
    artifact: "quota",
  });
});

test("a failed step's detail is part of the reason the plan stopped", async () => {
  const db = new DatabaseSync(":memory:");
  const store = new PlanStore(db);
  const ledger = new LedgerStore(db);
  const step: RoutedStep = {
    id: "s1",
    title: "Click through the site",
    kind: "gui",
    dependsOn: [],
    provider: "local",
    model: "local",
    reason: "r",
    estimate: "e",
    reservedUnits: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
  };
  store.save({ id: "p1", task: "t", private: false, origin: "owner", steps: [step], state: "proposed" });
  store.approve("p1", AT);
  const result = await dispatchPlan("p1", {
    store,
    ledger,
    recheck: () => null,
    runStep: async () => ({ ok: false, kind: "error", detail: "desktop control is not connected yet" }),
  }, AT);
  assert.equal(result.status, "stopped");
  assert.match(result.reason ?? "", /desktop control is not connected yet/);
});

test("makeRunStep classifies exit-0 helper output for limits and refusals", async () => {
  const step: RoutedStep = {
    id: "s1",
    title: "Draft a note",
    kind: "research",
    dependsOn: [],
    provider: "gemini",
    model: "gemini-2.5",
    reason: "r",
    estimate: "e",
    reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
  };
  const plan = { id: "p1", task: "t", private: false, origin: "owner" as const, steps: [step], state: "approved" as const };
  const limited: Array<string | undefined> = [];
  const runLimit = makeRunStep({
    plan,
    sessionId: "sess1",
    runId: "run1",
    ready: new Set(["gemini"]),
    now: "2026-12-20T14:00:00.000Z",
    onLimit: (_s, resetAt) => limited.push(resetAt),
    runners: {
      helper: async () => "You have hit your weekly limit. Resets 3pm (Europe/London).",
      local: async () => "",
      beginRun: () => "run1",
      endRun: () => {},
      autonomyStopped: () => false,
    },
  });
  const limitOut = await runLimit(step);
  assert.equal(limitOut.ok, false);
  assert.equal(limitOut.kind, "limit");
  assert.equal(limitOut.resetAt, "2026-12-20T15:00:00.000Z");
  assert.deepEqual(limited, ["2026-12-20T15:00:00.000Z"]);

  const runRefusal = makeRunStep({
    plan,
    sessionId: "sess1",
    runId: "run2",
    ready: new Set(["gemini"]),
    now: "2026-12-20T14:00:00.000Z",
    runners: {
      helper: async () => "I can't help with that request.",
      local: async () => "",
      beginRun: () => "run2",
      endRun: () => {},
      autonomyStopped: () => false,
    },
  });
  const refusalOut = await runRefusal(step);
  assert.equal(refusalOut.ok, false);
  assert.equal(refusalOut.kind, "refusal");
});

test("makeRunStep does not classify long exit-0 helper output mentioning rate limit or quota as a limit", async () => {
  const step: RoutedStep = {
    id: "s1",
    title: "Explain rate limits",
    kind: "research",
    dependsOn: [],
    provider: "gemini",
    model: "gemini-2.5",
    reason: "r",
    estimate: "e",
    reservedUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
  };
  const plan = { id: "p1", task: "t", private: false, origin: "owner" as const, steps: [step], state: "approved" as const };
  const limited: Array<string | undefined> = [];
  const longReply = "We handle rate limit and quota backoff cleanly across all providers. ".repeat(12);
  assert.ok(longReply.length >= 600);
  const runLong = makeRunStep({
    plan,
    sessionId: "sess1",
    runId: "run3",
    ready: new Set(["gemini"]),
    now: "2026-12-20T14:00:00.000Z",
    onLimit: (_s, resetAt) => limited.push(resetAt),
    runners: {
      helper: async () => longReply,
      local: async () => "",
      beginRun: () => "run3",
      endRun: () => {},
      autonomyStopped: () => false,
    },
  });
  const out = await runLong(step);
  assert.equal(out.ok, true);
  assert.equal(out.kind, "done");
  assert.deepEqual(limited, []);
});
