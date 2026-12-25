import test from "node:test";
import assert from "node:assert/strict";
import { startGrant, tick, stop } from "../packages/kernel/src/desktop/grant.ts";

const NOW = "2026-12-20T10:00:00.000Z";

test("startGrant defaults to a five minute active grant", () => {
  const g = startGrant("w1", 5, NOW);
  assert.equal(g.state, "active");
  assert.equal(g.windowId, "w1");
  assert.equal(g.startedAt, NOW);
  assert.equal(g.expiresAt, "2026-12-20T10:05:00.000Z");
});

test("startGrant clamps minutes above 30 down to 30", () => {
  const g = startGrant("w1", 99, NOW);
  assert.equal(g.expiresAt, "2026-12-20T10:30:00.000Z");
});

test("startGrant clamps minutes below 1 up to 1", () => {
  const g = startGrant("w1", 0, NOW);
  assert.equal(g.expiresAt, "2026-12-20T10:01:00.000Z");
});

test("startGrant uses five minutes when minutes is not a number", () => {
  const g = startGrant("w1", Number.NaN, NOW);
  assert.equal(g.expiresAt, "2026-12-20T10:05:00.000Z");
});

test("tick keeps an active grant active before expiry", () => {
  const g = startGrant("w1", 5, NOW);
  assert.equal(tick(g, "2026-12-20T10:04:59.000Z").state, "active");
});

test("tick after expiry gives expired", () => {
  const g = startGrant("w1", 5, NOW);
  assert.equal(tick(g, "2026-12-20T10:05:01.000Z").state, "expired");
});

test("stop marks a grant stopped and is idempotent", () => {
  const g = startGrant("w1", 5, NOW);
  const once = stop(g);
  assert.equal(once.state, "stopped");
  assert.deepEqual(stop(once), once);
});

test("a stopped grant stays stopped on tick", () => {
  const stopped = stop(startGrant("w1", 5, NOW));
  assert.equal(tick(stopped, "2026-12-20T10:01:00.000Z").state, "stopped");
});
