import test from "node:test";
import assert from "node:assert/strict";
import { HOVER_THROTTLE_MS, pointInRect, pointOverCompanion, shouldCheckHover } from "../apps/web/src/companionHit.ts";

const BOX = { left: 100, top: 50, right: 303, bottom: 253 };

test("a point inside the companion box is a hit", () => {
  assert.equal(pointInRect(200, 150, BOX), true);
  assert.equal(pointInRect(100, 50, BOX), true);
});

test("the right and bottom edges are outside the box", () => {
  assert.equal(pointInRect(303, 150, BOX), false);
  assert.equal(pointInRect(200, 253, BOX), false);
});

test("points outside the box are misses", () => {
  assert.equal(pointInRect(99, 150, BOX), false);
  assert.equal(pointInRect(200, 49, BOX), false);
  assert.equal(pointInRect(400, 400, BOX), false);
});

test("a zero-size box contains nothing", () => {
  assert.equal(pointInRect(10, 10, { left: 10, top: 10, right: 10, bottom: 10 }), false);
});

test("the pointer is over the companion on its body or on its handle, and nowhere else", () => {
  const handle = { left: 191, top: 50, right: 211, bottom: 70 };
  assert.equal(pointOverCompanion(200, 150, [BOX, handle]), true, "the body");
  assert.equal(pointOverCompanion(200, 60, [BOX, handle]), true, "the handle");
  assert.equal(pointOverCompanion(50, 60, [BOX, handle]), false, "outside both");
  assert.equal(pointOverCompanion(200, 150, []), false, "no boxes");
});

test("a handle that sits outside the body still counts as the companion", () => {
  const handle = { left: 400, top: 400, right: 420, bottom: 420 };
  assert.equal(pointOverCompanion(410, 410, [BOX, handle]), true);
});

test("hover checks run at most once per throttle window", () => {
  assert.equal(HOVER_THROTTLE_MS, 60);
  assert.equal(shouldCheckHover(1000, null), true, "the first check always runs");
  assert.equal(shouldCheckHover(1030, 1000), false, "inside the window");
  assert.equal(shouldCheckHover(1060, 1000), true, "at the window's edge");
});
