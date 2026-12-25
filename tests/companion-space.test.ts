import test from "node:test";
import assert from "node:assert/strict";
import type { Box, Spot } from "../apps/web/src/companionLayout.ts";
import {
  FREE_SHARE_MAX,
  HOP_RADIUS,
  buildOccupancy,
  chooseRoamSpot,
  freeSpots,
  hasArrived,
  isFreeSpot,
  layerAt,
  nearestFreeSpot,
  SPOT_STEP,
  leastCoveredSpot,
  overlapShare,
  pickFreeSpot,
} from "../apps/web/src/companionSpace.ts";

const VIEW = { width: 100, height: 100 };
const box = (left: number, top: number, right: number, bottom: number): Box => ({ left, top, right, bottom });

test("an obstacle covers every grid cell it touches, and nothing else", () => {
  const occ = buildOccupancy([box(0, 0, 20, 20)], VIEW, 10);
  assert.equal(occ.cols, 10);
  assert.equal(occ.rows, 10);
  const covered = [...occ.covered].reduce((sum, value) => sum + value, 0);
  assert.equal(covered, 4);
  assert.equal(occ.covered[0 * 10 + 1], 1);
  assert.equal(occ.covered[2 * 10 + 0], 0);
});

test("a box that ends exactly on a cell edge does not spill into the next cell", () => {
  const occ = buildOccupancy([box(10, 0, 20, 10)], VIEW, 10);
  assert.equal([...occ.covered].reduce((sum, value) => sum + value, 0), 1);
  assert.equal(occ.covered[1], 1);
});

test("overlap share is the covered share of the body's on-screen cells", () => {
  const occ = buildOccupancy([box(0, 0, 20, 20)], VIEW, 10);
  assert.equal(overlapShare(occ, box(0, 0, 40, 40)), 0.25);
  assert.equal(overlapShare(occ, box(0, 0, 20, 20)), 1);
  assert.equal(overlapShare(occ, box(50, 50, 70, 70)), 0);
});

test("overlap share is a union: two obstacles on the same cells count once", () => {
  // Cells 0-1 from the first obstacle and 1-2 from the second: three distinct cells of a four-cell body.
  const occ = buildOccupancy([box(0, 0, 20, 10), box(10, 0, 30, 10)], VIEW, 10);
  assert.equal(overlapShare(occ, box(0, 0, 40, 10)), 0.75);
});

test("a body with no on-screen cell at all counts as fully covered, so it is never free", () => {
  const occ = buildOccupancy([], VIEW, 10);
  assert.equal(overlapShare(occ, box(-60, -60, -10, -10)), 1);
  assert.equal(isFreeSpot(occ, { x: -60, y: -60 }, { width: 50, height: 50 }), false);
});

test("a body is free up to the limit and not beyond it", () => {
  const body = { width: 100, height: 100 };
  const big = { width: 1000, height: 1000 };
  assert.equal(FREE_SHARE_MAX, 0.15);
  // 10 cells in row 0 and 5 in row 1 of the body's 100 cells: exactly the limit, so free.
  const at = buildOccupancy([box(0, 0, 100, 10), box(0, 10, 50, 20)], big, 10);
  assert.equal(isFreeSpot(at, { x: 0, y: 0 }, body), true);
  // One more covered cell (16 of 100): over the limit.
  const over = buildOccupancy([box(0, 0, 100, 10), box(0, 10, 60, 20)], big, 10);
  assert.equal(isFreeSpot(over, { x: 0, y: 0 }, body), false);
});

test("a body over the empty corner of a card is free: card padding is not an obstacle", () => {
  // The obstacles are only the text lines and controls. A card's empty padding is simply not in the list.
  const view = { width: 300, height: 300 };
  const text = buildOccupancy([box(10, 10, 120, 30), box(10, 40, 120, 60)], view, 8);
  const body = { width: 100, height: 100 };
  assert.equal(isFreeSpot(text, { x: 150, y: 150 }, body), true, "the empty corner is free");
  assert.equal(isFreeSpot(text, { x: 0, y: 0 }, body), false, "a body over the text lines is not");
});

test("free spots skip the covered half and keep the bounds' far edge", () => {
  const view = { width: 200, height: 200 };
  const occ = buildOccupancy([box(0, 0, 100, 200)], view, 8);
  const spots = freeSpots(occ, { minX: 0, maxX: 150, minY: 0, maxY: 150 }, { width: 50, height: 50 }, 50);
  assert.ok(spots.some((spot) => spot.x === 150 && spot.y === 0), "the far edge is a candidate");
  assert.ok(!spots.some((spot) => spot.x === 0), "a spot over the covered half is never free");
  for (const spot of spots) {
    assert.ok(isFreeSpot(occ, spot, { width: 50, height: 50 }), "every returned spot is mostly free");
  }
});

test("pickFreeSpot draws from the injected random source and returns null with no spots", () => {
  const spots: Spot[] = [
    { x: 1, y: 1 },
    { x: 2, y: 2 },
    { x: 3, y: 3 },
  ];
  assert.deepEqual(pickFreeSpot(spots, () => 0), { x: 1, y: 1 });
  assert.deepEqual(pickFreeSpot(spots, () => 0.999999), { x: 3, y: 3 });
  assert.equal(pickFreeSpot([], () => 0.5), null);
});

test("with no free spot the least covered corner wins, and the first one wins a tie", () => {
  const occ = buildOccupancy([box(0, 0, 50, 50)], VIEW, 10);
  const body = { width: 20, height: 20 };
  const covered = { x: 0, y: 0 };
  const clear = { x: 60, y: 60 };
  assert.deepEqual(leastCoveredSpot(occ, [covered, clear], body), clear);
  assert.deepEqual(leastCoveredSpot(occ, [clear, { x: 70, y: 70 }], body), clear);
  assert.equal(leastCoveredSpot(occ, [], body), null);
});

test("a free spot sits in front of the page, a crowded one goes behind it", () => {
  const view = { width: 200, height: 200 };
  const body = { width: 50, height: 50 };
  const text = buildOccupancy([box(0, 0, 20, 200)], view, 8);
  assert.equal(layerAt(text, { x: 110, y: 0 }, body), "front");
  assert.equal(layerAt(text, { x: 0, y: 0 }, body), "behind");
});

test("chooseRoamSpot only picks spots free of text and controls, and returns null when there are none", () => {
  const view = { width: 200, height: 200 };
  const bounds = { minX: 0, maxX: 150, minY: 0, maxY: 150 };
  const body = { width: 50, height: 50 };
  const left = buildOccupancy([box(0, 0, 100, 200)], view, 8);
  const pick = chooseRoamSpot(left, bounds, body, () => 0);
  assert.ok(pick && isFreeSpot(left, pick, body), "the spot picked is free");
  const everywhere = buildOccupancy([box(0, 0, 200, 200)], view, 8);
  assert.equal(chooseRoamSpot(everywhere, bounds, body, () => 0.5), null);
});

test("arrival needs the body near its target and nearly still", () => {
  assert.equal(hasArrived(0, 0), true);
  assert.equal(hasArrived(4, 12), true);
  assert.equal(hasArrived(4.5, 0), false, "still too far");
  assert.equal(hasArrived(1, 13), false, "still moving");
});

test("a roam target is a short hop when a free spot lies within the hop radius, else any free spot", () => {
  const view = { width: 2000, height: 400 };
  const bounds = { minX: 0, maxX: 1800, minY: 0, maxY: 300 };
  const body = { width: 50, height: 50 };
  // Text covers the whole page except two free strips: one near the origin, one far to the right.
  const text = buildOccupancy([box(0, 0, 200, 400), box(400, 0, 1400, 400), box(1500, 0, 2000, 400)], view, 8);
  // Free spots near x=0..150 (near the origin) and x=1500..1800 (far). From the origin the near strip is the hop.
  const near = chooseRoamSpot(text, bounds, body, () => 0.999, { x: 0, y: 0 });
  assert.ok(near && near.x <= 150 + HOP_RADIUS, "the hop stays within the hop radius");
  assert.ok(near && (near.x !== 0 || near.y !== 0), "a hop never stays on the current spot");
  // With no free spot in reach, the choice falls back to any free spot.
  const far = chooseRoamSpot(text, bounds, body, () => 0.999, { x: 900, y: 0 });
  assert.ok(far && far.x >= 1400, "no free spot in reach: any free spot is chosen");
});

test("a dropped spot that is crowded snaps to the nearest free spot, and null when the page has none", () => {
  const view = { width: 300, height: 100 };
  const bounds = { minX: 0, maxX: 250, minY: 0, maxY: 50 };
  const body = { width: 50, height: 50 };
  // Text covers x 0-200. Free strip from x=200 to the right edge.
  const text = buildOccupancy([box(0, 0, 200, 100)], view, 8);
  const snapped = nearestFreeSpot(text, bounds, body, { x: 40, y: 10 });
  assert.ok(snapped && isFreeSpot(text, snapped, body), "the snapped spot is free");
  assert.ok(snapped && Math.abs(snapped.x - 200) <= SPOT_STEP, "the snapped spot sits at the edge of the free strip");
  const free = { x: 220, y: 10 };
  assert.deepEqual(nearestFreeSpot(text, bounds, body, free), free, "a free drop stays where it was let go");
  const all = buildOccupancy([box(0, 0, 300, 100)], view, 8);
  assert.equal(nearestFreeSpot(all, bounds, body, { x: 40, y: 10 }), null);
});
