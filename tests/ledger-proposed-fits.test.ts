import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { STEP_KINDS } from "@faraday/protocol";
import { HELPER_ADAPTERS } from "../packages/kernel/src/helperRegistry.ts";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig, SEED_PROVIDER_IDS } from "../packages/kernel/src/ledger/seed.ts";
import { loadRoutingConfig, proposeFitUpdate } from "../packages/kernel/src/ledger/routingConfig.ts";
import { EVIDENCE_SOURCES, proposedFitRows } from "../packages/kernel/src/ledger/proposedFits.ts";

const NOW = "2026-12-20T16:00:00.000Z";

test("every proposed row has a valid kind, a seeded provider id and a fit within 0..1", () => {
  const rows = proposedFitRows();
  assert.ok(rows.length > 0);
  for (const r of rows) {
    assert.ok((STEP_KINDS as readonly string[]).includes(r.kind), `unknown kind ${r.kind}`);
    assert.ok(SEED_PROVIDER_IDS.includes(r.providerId), `unknown provider ${r.providerId}`);
    assert.ok(Number.isFinite(r.fit) && r.fit >= 0 && r.fit <= 1, `fit out of range: ${r.fit}`);
  }
});

test("every step kind has at least one row and no pair appears twice", () => {
  const rows = proposedFitRows();
  for (const kind of STEP_KINDS) {
    assert.ok(rows.some((r) => r.kind === kind), `no row for ${kind}`);
  }
  const pairs = rows.map((r) => `${r.kind}/${r.providerId}`);
  assert.equal(new Set(pairs).size, pairs.length);
});

test("every row names its evidence source, and none is measured yet, so all are judgement", () => {
  for (const r of proposedFitRows()) {
    const label = r.evidence.split(":")[0];
    assert.ok((EVIDENCE_SOURCES as readonly string[]).includes(label), `bad evidence label in "${r.evidence}"`);
    assert.equal(label, "judgement", `${r.kind}/${r.providerId} is not marked judgement`);
    assert.ok(r.evidence.length > label.length + 2, `empty evidence for ${r.kind}/${r.providerId}`);
  }
});

test("blocked helpers get no proposed rows", () => {
  const blocked = HELPER_ADAPTERS.filter((a) => a.blockedReason).map((a) => a.id);
  assert.ok(blocked.length > 0);
  for (const r of proposedFitRows()) assert.ok(!blocked.includes(r.providerId), `${r.providerId} is blocked`);
});

test("rows are data only: proposing them all leaves every fit unchanged", () => {
  const db = new DatabaseSync(":memory:");
  migrateLedger(db);
  seedRoutingConfig(db, NOW);
  const cfg = loadRoutingConfig(db);
  for (const r of proposedFitRows()) {
    proposeFitUpdate(
      db,
      { stepKind: r.kind, providerId: r.providerId, value: r.fit, source: "owner-order", reason: r.evidence },
      NOW,
    );
  }
  for (const r of proposedFitRows()) assert.equal(cfg.fit(r.kind, r.providerId), 0.5);
  const n = db.prepare("SELECT COUNT(*) AS n FROM fit_update WHERE status = 'pending'").get() as { n: number };
  assert.equal(n.n, proposedFitRows().length);
  db.close();
});
