import test from "node:test";
import assert from "node:assert/strict";
import { pick } from "../packages/kernel/src/pacing.ts";
import type { Pool } from "../packages/kernel/src/pacing.ts";

const week = { windowStart: "2026-12-17T02:00:00Z", resetAt: "2026-12-24T02:00:00Z" };
const halfWeek = "2026-12-20T14:00:00Z"; // elapsed fraction 0.5
const ten = { windowStart: "2026-12-10T00:00:00Z", resetAt: "2026-12-20T00:00:00Z" };
const tenHalf = "2026-12-15T00:00:00Z"; // elapsed fraction 0.5
const paid = (id: string, used: number, w = week): Pool => ({ id, kind: "paid", used, limit: 100, ...w });
const free = (id: string, used: number): Pool => ({ id, kind: "free", used, limit: 100, ...week });

test("no pools means local", () => {
  assert.deepEqual(pick([], { private: false }, halfWeek), { choice: "local", reason: "local" });
});

test("private work always stays local", () => {
  assert.deepEqual(pick([free("f", 0), paid("p", 0)], { private: true }, halfWeek), { choice: "local", reason: "private" });
});

test("a free pool with headroom wins over paid", () => {
  assert.deepEqual(pick([paid("p", 0), free("f", 10)], { private: false }, halfWeek), { choice: "f", reason: "free" });
});

test("among free pools the one with the most remaining wins", () => {
  assert.equal(pick([free("a", 80), free("b", 20)], { private: false }, halfWeek).choice, "b");
});

test("an exhausted free pool is skipped and paid behind pace is used", () => {
  assert.deepEqual(pick([free("f", 100), paid("p", 20)], { private: false }, halfWeek), { choice: "p", reason: "paid-behind-pace" });
});

test("paid on pace is used with its own reason", () => {
  assert.deepEqual(pick([paid("p", 55)], { private: false }, halfWeek), { choice: "p", reason: "paid-on-pace" });
});

test("paid ahead of pace falls back to local", () => {
  assert.deepEqual(pick([paid("p", 70)], { private: false }, halfWeek), { choice: "local", reason: "local" });
});

test("behind pace is preferred over on pace", () => {
  assert.equal(pick([paid("on", 52), paid("behind", 10)], { private: false }, halfWeek).choice, "behind");
});

test("margin is inclusive: 10 points under pace is on pace, 11 under is behind", () => {
  assert.equal(pick([paid("p", 40, ten)], { private: false }, tenHalf).reason, "paid-on-pace");
  assert.equal(pick([paid("p", 39, ten)], { private: false }, tenHalf).reason, "paid-behind-pace");
});

test("margin is inclusive above: 10 points over is on pace, 11 over is local", () => {
  assert.equal(pick([paid("p", 60, ten)], { private: false }, tenHalf).reason, "paid-on-pace");
  assert.equal(pick([paid("p", 61, ten)], { private: false }, tenHalf).choice, "local");
});

test("the last 10 percent is held in reserve until the final 24 hours", () => {
  const month = { windowStart: "2026-12-01T00:00:00Z", resetAt: "2026-12-31T00:00:00Z" };
  assert.equal(pick([paid("p", 91, month)], { private: false }, "2026-12-27T00:00:00Z").choice, "local");
  assert.equal(pick([paid("p", 93, month)], { private: false }, "2026-12-30T12:00:00Z").choice, "p");
});

test("a fully used paid pool is never picked, even in the last 24 hours", () => {
  const month = { windowStart: "2026-12-01T00:00:00Z", resetAt: "2026-12-31T00:00:00Z" };
  assert.equal(pick([paid("p", 100, month)], { private: false }, "2026-12-30T12:00:00Z").choice, "local");
});

test("pools with a zero limit or a window that already ended are skipped", () => {
  const zero: Pool = { id: "z", kind: "free", used: 0, limit: 0, ...week };
  const stale: Pool = { id: "s", kind: "paid", used: 0, limit: 100, windowStart: "2026-12-01T00:00:00Z", resetAt: "2026-12-08T00:00:00Z" };
  assert.equal(pick([zero, stale], { private: false }, halfWeek).choice, "local");
});
