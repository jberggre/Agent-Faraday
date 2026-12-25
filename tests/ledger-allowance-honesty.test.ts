// No allowance number is shown unless something was measured, and an unconnected service never gets a bar.
import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { routeLedger, type LedgerPoolView } from "../apps/daemon/src/ledgerRoutes.ts";
import { migrateLedger } from "../packages/kernel/src/ledger/schema.ts";
import { seedRoutingConfig } from "../packages/kernel/src/ledger/seed.ts";
import { LedgerStore } from "../packages/kernel/src/ledger/ledgerStore.ts";
import { allowanceText, splitPools } from "../apps/web/src/ledgerModel.ts";
import { tempDir } from "./helpers.ts";
import { answeringWith } from "../apps/web/src/helperState.ts";

const NOW = "2026-12-20T14:00:00.000Z";
type Known = { keys?: string[]; helpers?: Record<string, "not_installed" | "installed" | "needs_login" | "connected"> };

function pools(dataDir: string, known: Known = {}): LedgerPoolView[] {
  const service = {
    dataDir,
    hasKey: (id: string) => Boolean(known.keys?.includes(id)),
    helperState: (id: string) => known.helpers?.[id] ?? ("not_installed" as const),
  };
  const out = routeLedger(service, "GET", "/api/ledger/pools", NOW);
  assert.equal(out?.status, 200);
  return (out!.body as { pools: LedgerPoolView[] }).pools;
}

test("with nothing connected, no window has a number", () => {
  const tmp = tempDir();
  try {
    const list = pools(tmp.dir);
    assert.ok(list.every((p) => p.link.state === "off"));
    assert.ok(list.every((p) => p.windows.every((w) => w.remainingFraction === null)));
    // Services with no way to connect them are not listed at all.
    assert.ok(!list.some((p) => p.id === "pool-sambanova-free" || p.id === "pool-gemini-cli"));
    assert.equal(list.find((p) => p.id === "pool-openrouter-free")?.link.connect, "provider");
    assert.equal(list.find((p) => p.id === "pool-agy-free")?.link.connect, "marketplace");
    assert.equal(splitPools(list).shown.length, 0);
    assert.equal(splitPools(list).folded.length, list.length);
  } finally {
    tmp.cleanup();
  }
});

test("a connected service that was never counted says so, and shows its limit as a limit", () => {
  const tmp = tempDir();
  try {
    const openrouter = pools(tmp.dir, { keys: ["openrouter"] }).find((p) => p.id === "pool-openrouter-free")!;
    assert.equal(openrouter.link.state, "ready");
    const daily = openrouter.windows.find((w) => w.name === "daily")!;
    assert.equal(daily.remainingFraction, null);
    assert.deepEqual(allowanceText(daily), { left: "Not checked yet", limit: "About 50 requests (estimate)" });
  } finally {
    tmp.cleanup();
  }
});

test("counted use gives a number that says whose count it is, and only while connected", () => {
  const tmp = tempDir();
  try {
    const db = new DatabaseSync(join(tmp.dir, "ledger.db"));
    migrateLedger(db);
    seedRoutingConfig(db, NOW);
    new LedgerStore(db).recordUsage({ idemKey: "a", at: "2026-12-20T13:00:00.000Z", provider: "copilot", model: "m", stepKind: "chat", source: "faraday", requests: 500, tokensIn: 0, tokensOut: 0, usd: 0 });
    db.close();
    const on = pools(tmp.dir, { helpers: { copilot: "connected" } }).find((p) => p.id === "pool-copilot-free")!;
    assert.equal(on.windows[0]?.remainingFraction, 0.75);
    assert.equal(allowanceText(on.windows[0]!).left, "75% left, counting only what Faraday used");
    assert.equal(on.lastEventAt, "2026-12-20T13:00:00.000Z");
    const off = pools(tmp.dir).find((p) => p.id === "pool-copilot-free");
    assert.ok(!off || off.windows[0]?.remainingFraction === null);
  } finally {
    tmp.cleanup();
  }
});

test("a helper that is installed but not checked is not called connected", () => {
  const tmp = tempDir();
  try {
    const agy = pools(tmp.dir, { helpers: { agy: "installed" } }).find((p) => p.id === "pool-agy-free")!;
    assert.equal(agy.link.state, "unchecked");
    assert.equal(agy.link.label, "Installed, not tested yet");
  } finally {
    tmp.cleanup();
  }
});

test("Today names the model that answers, not a count of routes that always exist", () => {
  assert.equal(answeringWith([{ route: "auto", chosen: "faraday-demo", kind: "demo" }]), "No model ready (demo only)");
  assert.equal(answeringWith([]), "No model ready (demo only)");
  assert.equal(answeringWith([{ route: "auto", chosen: "gemma4:12b", kind: "local" }]), "gemma4:12b");
});
