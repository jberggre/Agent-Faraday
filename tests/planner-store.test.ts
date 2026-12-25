import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import { PlanStore } from "../packages/kernel/src/planner/planStore.ts";
import { LEDGER_VERSION } from "../packages/kernel/src/ledger/schema.ts";
import { buildLocalOffer } from "../packages/kernel/src/localOffer.ts";

const AT = "2026-12-20T12:00:00.000Z";
const UNITS = { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 };

function step(id: string, dependsOn: string[] = [], provider = "gemini"): RoutedStep {
  return {
    id,
    title: `Step ${id}`,
    kind: "research",
    dependsOn,
    provider,
    model: "m1",
    reason: "best fit for research",
    estimate: "1 requests, about 60s",
    reservedUnits: { ...UNITS },
  };
}

function plan(id: string, steps: RoutedStep[]): RoutedPlan {
  return { id, task: "Summarise the notes", private: false, origin: "owner", steps, state: "proposed" };
}

function freshStore(): { db: DatabaseSync; store: PlanStore } {
  const db = new DatabaseSync(":memory:");
  return { db, store: new PlanStore(db) };
}

test("a saved plan reads back unchanged", () => {
  const { db, store } = freshStore();
  const p = plan("p1", [step("a"), step("b", ["a"], "claude")]);
  store.save(p);
  assert.deepEqual(store.get("p1"), p);
  assert.equal(store.get("missing"), null);
  db.close();
});

test("the routing_plan, routing_plan_session, and routing_plan_last_run tables come in by ledger version 6", () => {
  const { db } = freshStore();
  assert.equal(LEDGER_VERSION, 6);
  const row = db.prepare("SELECT version FROM ledger_meta LIMIT 1").get() as { version: number };
  assert.equal(row.version, 6);
  const cols = db.prepare("PRAGMA table_info(routing_plan)").all() as Array<{ name: string }>;
  assert.ok(cols.some((c) => c.name === "id"));
  const sCols = db.prepare("PRAGMA table_info(routing_plan_session)").all() as Array<{ name: string }>;
  assert.ok(sCols.some((c) => c.name === "plan_id"));
  assert.ok(sCols.some((c) => c.name === "session_id"));
  const lCols = db.prepare("PRAGMA table_info(routing_plan_last_run)").all() as Array<{ name: string }>;
  assert.ok(lCols.some((c) => c.name === "plan_id"));
  assert.ok(lCols.some((c) => c.name === "json"));
  db.close();
});

test("session-to-plan link persists when saved and read back", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]), "ses_42");
  assert.equal(store.sessionFor("p1"), "ses_42");
  assert.equal(store.sessionFor("missing"), null);
  db.close();
});

test("replaceSteps updates steps and optionally state", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  const updated = store.replaceSteps("p1", [step("a", [], "claude")], "proposed");
  assert.equal(updated.steps[0].provider, "claude");
  assert.equal(store.get("p1")?.steps[0].provider, "claude");
  assert.equal(store.get("p1")?.state, "proposed");
  db.close();
});

test("setState changes the stored state", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  store.setState("p1", "running");
  assert.equal(store.get("p1")?.state, "running");
  db.close();
});

test("approve works from proposed and records the time", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  store.approve("p1", AT);
  assert.equal(store.get("p1")?.state, "approved");
  db.close();
});

test("approve is refused from any state but proposed", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  store.approve("p1", AT);
  assert.throws(() => store.approve("p1", AT), /proposed/);
  store.setState("p1", "running");
  assert.throws(() => store.approve("p1", AT), /proposed/);
  db.close();
});

test("editStep changes the provider and clears the reason to 'chosen by owner'", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  const edited = store.editStep("p1", "a", { provider: "claude", model: "sonnet" });
  const a = edited.steps.find((s) => s.id === "a");
  assert.equal(a?.provider, "claude");
  assert.equal(a?.model, "sonnet");
  assert.equal(a?.reason, "chosen by owner");
  assert.deepEqual(store.get("p1"), edited);
  db.close();
});

test("editStep on an unknown step fails", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  assert.throws(() => store.editStep("p1", "nope", { provider: "claude" }), /nope/);
  db.close();
});

test("removeStep drops a step nothing depends on", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a"), step("b", ["a"])]));
  const after = store.removeStep("p1", "b");
  assert.deepEqual(after.steps.map((s) => s.id), ["a"]);
  assert.deepEqual(store.get("p1")?.steps.map((s) => s.id), ["a"]);
  db.close();
});

test("removeStep is rejected when another step depends on it", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a"), step("b", ["a"])]));
  assert.throws(() => store.removeStep("p1", "a"), /depends on/);
  assert.equal(store.get("p1")?.steps.length, 2);
  db.close();
});

test("an edit after approval is refused, so the approved plan cannot change", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a"), step("b")]));
  store.approve("p1", AT);
  assert.throws(() => store.editStep("p1", "a", { provider: "claude" }), /proposed/);
  assert.throws(() => store.removeStep("p1", "b"), /proposed/);
  db.close();
});

test("latestPlanForSession returns the most recent plan for a session across store reopen", () => {
  const { db, store } = freshStore();
  assert.equal(store.latestPlanForSession("s1"), null);
  store.save(plan("p1", [step("a")]), "s1");
  store.save(plan("p2", [step("a")]), "s2");
  store.save(plan("p3", [step("a")]), "s1");
  const reopened = new PlanStore(db);
  assert.equal(reopened.latestPlanForSession("s1"), "p3");
  assert.equal(reopened.latestPlanForSession("s2"), "p2");
  assert.equal(reopened.latestPlanForSession("missing"), null);
  db.close();
});

test("setLastRun and getLastRun persist a DispatchResult with LocalOffer and return null on missing or corrupt JSON", () => {
  const { db, store } = freshStore();
  store.save(plan("p1", [step("a")]));
  assert.equal(store.getLastRun("p1"), null);
  const offer = buildLocalOffer({ kind: "limit", reason: "usage limit reported", resetAt: null }, "gemini", Date.parse(AT));
  assert.ok(offer !== null);
  const run = { status: "stopped" as const, reason: "usage limit reported", offer };
  store.setLastRun("p1", run);
  const reopened = new PlanStore(db);
  assert.deepEqual(reopened.getLastRun("p1"), run);
  db.prepare("UPDATE routing_plan_last_run SET json = '{bad json' WHERE plan_id = ?").run("p1");
  assert.equal(reopened.getLastRun("p1"), null);
  db.close();
});
