import test from "node:test";
import assert from "node:assert/strict";
import {
  HANDLE_SIZE,
  PERCH_HIDDEN_SHARE,
  handleBox,
  nudgeSpot,
  clampToBounds,
  peekSpot,
  perchSpot,
  roamBounds,
  type CompanionLayout,
} from "../apps/web/src/companionLayout.ts";

const BODY = { width: 203, height: 203 };
// A 1440x900 window: a 232 px sidebar, a 60 px top bar, and a 340 px utility panel from x=1100.
const DESK: CompanionLayout = { viewportWidth: 1440, viewportHeight: 900, topInset: 60, sidebarRight: 232, panelLeft: 1100 };
// The same window with the sidebar off-canvas (mobile) and no panel open.
const BARE: CompanionLayout = { ...DESK, sidebarRight: 0, panelLeft: null };

function near(actual: number, expected: number): void {
  assert.ok(Math.abs(actual - expected) < 1e-9, `expected ${expected}, got ${actual}`);
}

test("roam bounds keep the whole body in the viewport, below the top bar", () => {
  assert.deepEqual(roamBounds(DESK, BODY), { minX: 10, maxX: 1440 - 203 - 10, minY: 70, maxY: 900 - 203 - 10 });
});

test("roam bounds never invert on a window smaller than the body", () => {
  const tiny = roamBounds({ ...DESK, viewportWidth: 150, viewportHeight: 120 }, BODY);
  assert.equal(tiny.maxX, 10);
  assert.equal(tiny.maxY, 70);
});

test("clampToBounds keeps a spot inside the roam bounds", () => {
  const bounds = roamBounds(DESK, BODY);
  assert.deepEqual(clampToBounds({ x: -40, y: 20 }, bounds), { x: 10, y: 70 });
  assert.deepEqual(clampToBounds({ x: 2000, y: 2000 }, bounds), { x: 1227, y: 687 });
  assert.deepEqual(clampToBounds({ x: 300, y: 300 }, bounds), { x: 300, y: 300 });
});

test("bottom left tucks behind the sidebar edge, with the rest in the corner", () => {
  const spot = perchSpot("bottom-left", DESK, BODY);
  near(spot.x, 232 - PERCH_HIDDEN_SHARE * 203);
  assert.equal(spot.y, 687);
  assert.ok(spot.x < 232, "the perched body is partly behind the sidebar");
});

test("bottom left falls back to the window corner when the sidebar is off-canvas", () => {
  assert.deepEqual(perchSpot("bottom-left", BARE, BODY), { x: 10, y: 687 });
});

test("bottom right parks in the corner and top right parks under the top bar", () => {
  assert.deepEqual(perchSpot("bottom-right", DESK, BODY), { x: 1227, y: 687 });
  const top = perchSpot("top-right", DESK, BODY);
  assert.equal(top.x, 1227);
  near(top.y, 60 - PERCH_HIDDEN_SHARE * 203);
});

test("a peek slides partly out from behind the sidebar edge, with its visible share outside", () => {
  const left = peekSpot("left", DESK, BODY, 300);
  near(left.x, 232 + 0.35 * 203 - 203);
  near(left.x + 203 - 232, 0.35 * 203);
});

test("a peek from the right slides out from behind the utility panel edge", () => {
  const right = peekSpot("right", DESK, BODY, 300);
  near(right.x, 1100 - 0.35 * 203);
  near(1100 - right.x, 0.35 * 203);
});

test("without a panel the right peek slides out from the window edge", () => {
  near(peekSpot("right", BARE, BODY, 300).x, 1440 - 0.35 * 203);
});

test("a peek keeps its height inside the roam bounds", () => {
  assert.equal(peekSpot("left", DESK, BODY, 2000).y, 687);
  assert.equal(peekSpot("right", DESK, BODY, 0).y, 70);
});

test("the grab handle is a 20 px square centred on the top edge of the body", () => {
  const handle = handleBox({ x: 100, y: 200 }, BODY);
  assert.equal(handle.right - handle.left, HANDLE_SIZE);
  assert.equal(handle.bottom - handle.top, HANDLE_SIZE);
  near((handle.left + handle.right) / 2, 100 + BODY.width / 2);
  assert.equal(handle.top, 200);
});

test("the grab handle stays inside the body's box", () => {
  const handle = handleBox({ x: 0, y: 0 }, BODY);
  assert.ok(handle.left >= 0 && handle.right <= BODY.width && handle.top >= 0 && handle.bottom <= BODY.height);
});

test("nudging moves a spot by a step and keeps it inside the roam bounds", () => {
  const bounds = roamBounds(DESK, BODY);
  assert.deepEqual(nudgeSpot({ x: 300, y: 300 }, 16, 0, bounds), { x: 316, y: 300 });
  assert.deepEqual(nudgeSpot({ x: bounds.minX, y: bounds.minY }, -50, -50, bounds), { x: bounds.minX, y: bounds.minY });
  const far = nudgeSpot({ x: bounds.maxX, y: bounds.maxY }, 500, 500, bounds);
  assert.deepEqual(far, { x: bounds.maxX, y: bounds.maxY });
});
