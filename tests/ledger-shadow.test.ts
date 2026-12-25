import test from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { Workspace } from "@faraday/protocol";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { loadRoutingConfig } from "../packages/kernel/src/ledger/routingConfig.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { route, type RouteResult, type RouteStep } from "../packages/kernel/src/ledger/route.ts";
import {
  buildShadowCandidates,
  closeShadowLedger,
  runShadow,
  shadowDelegation,
  shadowWiringFor,
  stepKindForMode,
  type ShadowDeps,
} from "../packages/kernel/src/ledger/shadow.ts";
import { makeService } from "./helpers.ts";

const NOW = "2026-12-20T14:00:00.000Z";
const STEP: RouteStep = {
  kind: "build",
  private: false,
  estUnits: { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 },
  estDurationMs: 600_000,
};

type Entry = { kind: string; summary: string; options: { sessionId?: string; runId?: string; data?: Record<string, unknown> } };

function fakeAudit(): { entries: Entry[]; audit: ShadowDeps["audit"] } {
  const entries: Entry[] = [];
  return {
    entries,
    audit: (kind, summary, options) => {
      entries.push({ kind, summary, options });
      return undefined;
    },
  };
}

function freshDb(): DatabaseSync {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  return db;
}

function fakeRouter(choice: string): (step: RouteStep, candidates: unknown[], cfg: unknown, now: string) => RouteResult {
  return () => ({ choice, model: "*", reason: "best fit for build", score: 1 });
}

test("a differing choice is recorded as router.shadow with differs true", () => {
  const cfg = loadRoutingConfig(freshDb());
  const sink = fakeAudit();
  runShadow(STEP, [], NOW, "copilot", { cfg, audit: sink.audit, route: fakeRouter("gemini") });
  assert.equal(sink.entries.length, 1);
  assert.equal(sink.entries[0].kind, "router.shadow");
  assert.equal(sink.entries[0].options.data?.oldChoice, "copilot");
  assert.equal(sink.entries[0].options.data?.newChoice, "gemini");
  assert.equal(sink.entries[0].options.data?.differs, true);
  assert.equal(sink.entries[0].options.data?.stepKind, "build");
});

test("a matching choice is recorded with differs false", () => {
  const cfg = loadRoutingConfig(freshDb());
  const sink = fakeAudit();
  runShadow(STEP, [], NOW, "gemini", { cfg, audit: sink.audit, route: fakeRouter("gemini") });
  assert.equal(sink.entries.length, 1);
  assert.equal(sink.entries[0].options.data?.differs, false);
});

test("an exception in the new router is swallowed, logged once, and writes no row", () => {
  const cfg = loadRoutingConfig(freshDb());
  const sink = fakeAudit();
  const logs: string[] = [];
  const deps: ShadowDeps = {
    cfg,
    audit: sink.audit,
    log: (message) => logs.push(message),
    route: () => {
      throw new Error("router exploded");
    },
  };
  assert.doesNotThrow(() => runShadow(STEP, [], NOW, "copilot", deps));
  assert.doesNotThrow(() => runShadow(STEP, [], NOW, "copilot", deps));
  assert.equal(sink.entries.length, 0);
  assert.equal(logs.length, 1);
  assert.match(logs[0], /router exploded/);
});

test("the real router decides the new choice from seeded ledger rows", () => {
  const db = freshDb();
  const cfg = loadRoutingConfig(db);
  const candidates = buildShadowCandidates(db, NOW);
  assert.ok(candidates.length > 0);
  const expected = route(STEP, candidates, cfg, NOW).choice;
  const sink = fakeAudit();
  runShadow(STEP, candidates, NOW, "not-a-provider", { cfg, audit: sink.audit });
  assert.equal(sink.entries[0].options.data?.newChoice, expected);
  assert.equal(sink.entries[0].options.data?.differs, true);
});

test("audit rows carry only ids, the step kind and the choices, never prompt text", () => {
  const db = freshDb();
  const sink = fakeAudit();
  shadowDelegation(
    { db, deps: { cfg: loadRoutingConfig(db), audit: sink.audit } },
    { mode: "review", helperId: "copilot", now: NOW, private: false, sessionId: "sess-1", runId: "run-1" },
  );
  assert.equal(sink.entries.length, 1);
  const entry = sink.entries[0];
  assert.equal(entry.options.sessionId, "sess-1");
  assert.equal(entry.options.runId, "run-1");
  assert.deepEqual(Object.keys(entry.options.data ?? {}).sort(), ["differs", "newChoice", "oldChoice", "reason", "stepKind"]);
  assert.equal(entry.options.data?.stepKind, "review");
  assert.equal(entry.options.data?.oldChoice, "copilot");
  assert.doesNotMatch(entry.summary, /secret|prompt/i);
});

test("a closed ledger database is swallowed by shadowDelegation", () => {
  const db = freshDb();
  const sink = fakeAudit();
  const logs: string[] = [];
  const wiring = { db, deps: { cfg: loadRoutingConfig(db), audit: sink.audit, log: (m: string) => logs.push(m) } };
  db.close();
  assert.doesNotThrow(() =>
    shadowDelegation(wiring, { mode: "build", helperId: "copilot", now: NOW, private: false, sessionId: "s", runId: "r" }),
  );
  assert.equal(sink.entries.length, 0);
  assert.equal(logs.length, 1);
});

test("modes map to step kinds and unknown modes map to chat", () => {
  assert.equal(stepKindForMode("review"), "review");
  assert.equal(stepKindForMode("build"), "build");
  assert.equal(stepKindForMode("plan"), "plan");
  assert.equal(stepKindForMode("research"), "research");
  assert.equal(stepKindForMode("chat"), "chat");
  assert.equal(stepKindForMode("something-else"), "chat");
  assert.equal(stepKindForMode(undefined), "chat");
});

test("delegateToHelper is unchanged with the shadow flag off: no ledger file, no router rows", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const previous = process.env.FARADAY_SHADOW_ROUTER;
  delete process.env.FARADAY_SHADOW_ROUTER;
  try {
    const workspace = env.service.sessions.addWorkspace({ path: env.dataDir });
    await assert.rejects(
      env.service.subagents.delegateToHelper("nope", "prompt", workspace as Workspace, "s", "r", "build"),
      /Unknown helper: nope/,
    );
    assert.equal(existsSync(join(env.dataDir, "ledger.db")), false);
    assert.equal(env.service.store.listAudit(50).some((entry) => entry.kind === "router.shadow"), false);
  } finally {
    if (previous !== undefined) process.env.FARADAY_SHADOW_ROUTER = previous;
  }
});

test("with the shadow flag on, the ledger opens lazily and delegation still fails the same way", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const previous = process.env.FARADAY_SHADOW_ROUTER;
  process.env.FARADAY_SHADOW_ROUTER = "1";
  try {
    const workspace = env.service.sessions.addWorkspace({ path: env.dataDir });
    assert.equal(existsSync(join(env.dataDir, "ledger.db")), false);
    await assert.rejects(
      env.service.subagents.delegateToHelper("nope", "prompt", workspace as Workspace, "s", "r", "build"),
      /Unknown helper: nope/,
    );
    assert.equal(existsSync(join(env.dataDir, "ledger.db")), true);
    const rows = env.service.store.listAudit(50).filter((entry) => entry.kind === "router.shadow");
    assert.equal(rows.length, 1);
    assert.equal(rows[0].data.oldChoice, "nope");
    closeShadowLedger(env.dataDir);
  } finally {
    if (previous === undefined) delete process.env.FARADAY_SHADOW_ROUTER;
    else process.env.FARADAY_SHADOW_ROUTER = previous;
  }
});

test("buildShadowCandidates filters unready providers when ready set is passed", () => {
  const db = freshDb();
  const all = buildShadowCandidates(db, NOW);
  assert.ok(all.length > 0);
  const filtered = buildShadowCandidates(db, NOW, new Set(["copilot"]));
  const copilot = filtered.find((c) => c.providerId === "copilot");
  const others = filtered.filter((c) => c.providerId !== "copilot");
  assert.equal(copilot?.automatable, true);
  assert.ok(others.length > 0);
  assert.ok(others.every((c) => c.automatable === false));
});

test("shadowDelegation passes ready filter into buildShadowCandidates", () => {
  const db = freshDb();
  const sink = fakeAudit();
  let seen: Array<{ providerId: string; automatable: boolean }> = [];
  shadowDelegation(
    {
      db,
      deps: {
        cfg: loadRoutingConfig(db),
        audit: sink.audit,
        route: (_step, candidates) => {
          seen = candidates.map((c) => ({ providerId: c.providerId, automatable: c.automatable }));
          return { choice: "none", model: "*", reason: "test", score: 0 };
        },
      },
    },
    { mode: "build", helperId: "nope", now: NOW, private: false, ready: new Set(["copilot"]), sessionId: "s", runId: "r" },
  );
  assert.equal(sink.entries.length, 1);
  assert.equal(seen.find((c) => c.providerId === "copilot")?.automatable, true);
  assert.ok(seen.filter((c) => c.providerId !== "copilot").every((c) => c.automatable === false));
});

test("closeShadowLedger closes cached db handles cleanly", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const previous = process.env.FARADAY_SHADOW_ROUTER;
  process.env.FARADAY_SHADOW_ROUTER = "1";
  try {
    const wiring = shadowWiringFor(env.dataDir, fakeAudit().audit);
    assert.ok(wiring);
    closeShadowLedger(env.dataDir);
    assert.throws(() => wiring.db.prepare("SELECT 1").get());
  } finally {
    closeShadowLedger();
    if (previous === undefined) delete process.env.FARADAY_SHADOW_ROUTER;
    else process.env.FARADAY_SHADOW_ROUTER = previous;
  }
});

test("delegateToHelper excludes unkeyed API providers from shadow ready set", async (t) => {
  const env = await makeService();
  t.after(env.cleanup);
  const previousFlag = process.env.FARADAY_SHADOW_ROUTER;
  const previousKey = process.env.OPENAI_API_KEY;
  process.env.FARADAY_SHADOW_ROUTER = "1";
  delete process.env.OPENAI_API_KEY;
  try {
    const workspace = env.service.sessions.addWorkspace({ path: env.dataDir });
    await assert.rejects(
      env.service.subagents.delegateToHelper("nope", "prompt", workspace as Workspace, "s", "r", "build"),
      /Unknown helper: nope/,
    );
    const rows = env.service.store.listAudit(50).filter((entry) => entry.kind === "router.shadow");
    assert.equal(rows.length, 1);
    assert.notEqual(rows[0].data.newChoice, "openai");
    closeShadowLedger(env.dataDir);
  } finally {
    if (previousFlag === undefined) delete process.env.FARADAY_SHADOW_ROUTER;
    else process.env.FARADAY_SHADOW_ROUTER = previousFlag;
    if (previousKey === undefined) delete process.env.OPENAI_API_KEY;
    else process.env.OPENAI_API_KEY = previousKey;
  }
});
