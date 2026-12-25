import test from "node:test";
import assert from "node:assert/strict";
import { nudge } from "../apps/web/src/keepInView.ts";

test("a pop-up inside the window stays where it is", () => {
  assert.deepEqual(nudge({ left: 20, right: 300, top: 40, bottom: 200 }, 390, 780), { dx: 0, dy: 0 });
});

test("a pop-up past an edge is moved back by that much", () => {
  assert.deepEqual(nudge({ left: 191, right: 441, top: 142, bottom: 422 }, 390, 780), { dx: -59, dy: 0 });
  assert.deepEqual(nudge({ left: -38, right: 212, top: -10, bottom: 100 }, 390, 780), { dx: 46, dy: 18 });
  assert.deepEqual(nudge({ left: 0, right: 100, top: 500, bottom: 800 }, 390, 780), { dx: 8, dy: -28 });
});

test("a pop-up bigger than the window keeps its start on screen", () => {
  assert.deepEqual(nudge({ left: -50, right: 500, top: 20, bottom: 900 }, 390, 780), { dx: 58, dy: -12 });
});
