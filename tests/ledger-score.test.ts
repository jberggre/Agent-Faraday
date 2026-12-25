import test from "node:test";
import assert from "node:assert/strict";
import {
  urgency,
  boost,
  score,
  DEFAULT_SCORE_CONFIG,
  type WindowState,
} from "../packages/kernel/src/ledger/score.ts";

const NOW = "2026-12-20T14:00:00.000Z";
const EPS = 1e-9;

// Session anchors make the time-left fraction exact: 5h window started 4h ago is 20% left,
// 100h window started 14h ago is 86% left.
const fiveHour: WindowState = {
  name: "5h",
  limit: 100,
  used: 10,
  anchor: { kind: "session", lengthMs: 5 * 3_600_000, startedAt: "2026-12-20T10:00:00.000Z" },
  ownerReserve: 0,
};

const weekly: WindowState = {
  name: "week",
  limit: 100,
  used: 95,
  anchor: { kind: "session", lengthMs: 100 * 3_600_000, startedAt: "2026-12-20T00:00:00.000Z" },
  ownerReserve: 0,
};

test("urgency takes the binding window: the nearly empty weekly window, not the 5h one", () => {
  const u = urgency([fiveHour, weekly], NOW);
  assert.ok(Math.abs(u - 0.05 / 0.86) < 0.001, `got ${u}`);
  assert.ok(u < 0.1);
});

test("urgency of a single window is remaining over time left", () => {
  assert.ok(Math.abs(urgency([fiveHour], NOW) - 4.5) < EPS);
});

test("urgency subtracts the owner reserve before dividing", () => {
  const reserved: WindowState = { ...fiveHour, ownerReserve: 0.4 };
  // remaining 0.9 minus reserve 0.4 = 0.5; time left 0.2 -> 2.5
  assert.ok(Math.abs(urgency([reserved], NOW) - 2.5) < EPS);
});

test("urgency counts a rolling window as 1", () => {
  const rolling: WindowState = {
    name: "minute",
    limit: 60,
    used: 0,
    anchor: { kind: "rolling", lengthMs: 60_000 },
    ownerReserve: 0,
  };
  assert.equal(urgency([rolling], NOW), 1);
});

test("urgency with no windows is 1", () => {
  assert.equal(urgency([], NOW), 1);
});

test("boost below pace is floored at the slow-down floor", () => {
  assert.equal(boost(0.35, DEFAULT_SCORE_CONFIG), 0.35);
  assert.equal(boost(0.1, DEFAULT_SCORE_CONFIG), 0.3);
});

test("boost at pace is 1 and above pace is weighted and capped", () => {
  assert.equal(boost(1, DEFAULT_SCORE_CONFIG), 1);
  assert.equal(boost(3, DEFAULT_SCORE_CONFIG), 2);
});

test("default score config is pinned", () => {
  assert.deepEqual(DEFAULT_SCORE_CONFIG, { boostWeight: 0.5, boostCap: 2, slowFloor: 0.3 });
});

test("a pool well behind pace scores below an on-pace pool with lower fit", () => {
  const behind = score(0.9, 0.35, "free", DEFAULT_SCORE_CONFIG);
  const onPace = score(0.8, 1, "free", DEFAULT_SCORE_CONFIG);
  assert.ok(Math.abs(behind - 0.315) < EPS, `got ${behind}`);
  assert.ok(Math.abs(onPace - 0.8) < EPS, `got ${onPace}`);
  assert.ok(behind < onPace);
});

test("a metered pool gets no boost and a cost penalty", () => {
  const metered = score(0.8, 3, "metered", DEFAULT_SCORE_CONFIG);
  assert.ok(Math.abs(metered - 0.8 * 0.85) < EPS, `got ${metered}`);
});
