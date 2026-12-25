// View model for the Allowances table: plain-word check age, limit source badge, bar fraction and reset text.
// Pure: every function takes `now` as an ISO string, so no test reads the clock.
import test from "node:test";
import assert from "node:assert/strict";
import {
  barFraction,
  checkedLabel,
  limitSourceBadge,
  percentLeft,
  resetLabel,
} from "../apps/web/src/ledgerModel.ts";

const NOW = "2026-12-20T14:00:00.000Z";

test("a pool never used says it has not been checked", () => {
  assert.equal(checkedLabel(null, NOW), "Not checked yet");
  assert.equal(checkedLabel("not a time", NOW), "Not checked yet");
});

test("the check age is in plain words, singular and plural", () => {
  assert.equal(checkedLabel("2026-12-20T13:59:30.000Z", NOW), "Checked just now");
  assert.equal(checkedLabel("2026-12-20T13:59:00.000Z", NOW), "Checked 1 minute ago");
  assert.equal(checkedLabel("2026-12-20T13:55:00.000Z", NOW), "Checked 5 minutes ago");
  assert.equal(checkedLabel("2026-12-20T13:00:00.000Z", NOW), "Checked 1 hour ago");
  assert.equal(checkedLabel("2026-12-20T11:00:00.000Z", NOW), "Checked 3 hours ago");
  assert.equal(checkedLabel("2026-12-18T14:00:00.000Z", NOW), "Checked 2 days ago");
});

test("a time after now counts as just now rather than a negative age", () => {
  assert.equal(checkedLabel("2026-12-20T14:05:00.000Z", NOW), "Checked just now");
});

test("the limit source badge uses the three plain words", () => {
  assert.equal(limitSourceBadge("published"), "published");
  assert.equal(limitSourceBadge("estimated"), "estimated");
  assert.equal(limitSourceBadge("manual"), "learned");
  assert.equal(limitSourceBadge("something else"), "estimated");
});

test("the bar fraction stays between 0 and 1", () => {
  assert.equal(barFraction(0.5), 0.5);
  assert.equal(barFraction(1.4), 1);
  assert.equal(barFraction(-0.2), 0);
  assert.equal(barFraction(Number.NaN), 0);
});

test("the percentage text rounds and clamps", () => {
  assert.equal(percentLeft(0.72), "72% left");
  assert.equal(percentLeft(0), "0% left");
  assert.equal(percentLeft(2), "100% left");
});

test("the reset text says when there is no reset time", () => {
  assert.equal(resetLabel(null), "No set reset time");
  assert.ok(resetLabel("2026-12-21T08:00:00.000Z").startsWith("Resets "));
});
