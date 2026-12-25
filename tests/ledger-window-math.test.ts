import test from "node:test";
import assert from "node:assert/strict";
import {
  timeLeftFraction,
  remainingFraction,
  nextReset,
  type WindowAnchor,
} from "../packages/kernel/src/ledger/windowMath.ts";

const weekly: WindowAnchor = {
  kind: "fixed",
  start: "2026-12-17T02:00:00.000Z",
  resetAt: "2026-12-24T02:00:00.000Z",
};

test("fixed window is half elapsed at the midpoint", () => {
  assert.equal(timeLeftFraction(weekly, "2026-12-20T14:00:00.000Z"), 0.5);
});

test("fixed window has no time left at its reset instant", () => {
  assert.equal(timeLeftFraction(weekly, "2026-12-24T02:00:00.000Z"), 0);
});

test("fixed window time left is clamped to 0..1 outside the window", () => {
  assert.equal(timeLeftFraction(weekly, "2026-12-30T00:00:00.000Z"), 0);
  assert.equal(timeLeftFraction(weekly, "2026-12-01T00:00:00.000Z"), 1);
});

test("rolling window has no time-left fraction", () => {
  const rolling: WindowAnchor = { kind: "rolling", lengthMs: 3_600_000 };
  assert.equal(timeLeftFraction(rolling, "2026-12-20T14:00:00.000Z"), null);
});

test("session window at the midpoint of its length is half left", () => {
  const session: WindowAnchor = {
    kind: "session",
    lengthMs: 5 * 3_600_000,
    startedAt: "2026-12-20T10:00:00.000Z",
  };
  assert.equal(timeLeftFraction(session, "2026-12-20T12:30:00.000Z"), 0.5);
});

test("session window that has not started has no time-left fraction", () => {
  const session: WindowAnchor = { kind: "session", lengthMs: 5 * 3_600_000, startedAt: null };
  assert.equal(timeLeftFraction(session, "2026-12-20T12:30:00.000Z"), null);
});

test("remaining fraction is 1 minus used over limit", () => {
  assert.equal(remainingFraction(100, 25), 0.75);
});

test("remaining fraction is clamped to zero when over the limit", () => {
  assert.equal(remainingFraction(100, 130), 0);
});

test("remaining fraction is clamped to one when nothing is used or usage is negative", () => {
  assert.equal(remainingFraction(100, -5), 1);
});

test("next reset of a fixed window before its reset is the reset instant", () => {
  assert.equal(nextReset(weekly, "2026-12-20T14:00:00.000Z"), "2026-12-24T02:00:00.000Z");
});

test("next reset of a fixed window after its reset is null", () => {
  assert.equal(nextReset(weekly, "2026-12-25T00:00:00.000Z"), null);
});

test("next reset of a rolling window is null", () => {
  assert.equal(nextReset({ kind: "rolling", lengthMs: 60_000 }, "2026-12-20T14:00:00.000Z"), null);
});

test("next reset of a running session is its start plus length", () => {
  const session: WindowAnchor = {
    kind: "session",
    lengthMs: 5 * 3_600_000,
    startedAt: "2026-12-20T10:00:00.000Z",
  };
  assert.equal(nextReset(session, "2026-12-20T12:30:00.000Z"), "2026-12-20T15:00:00.000Z");
});
