// Pure free-space checks for the roaming companion. Only text and controls
// (the obstacles) are rasterised into a coarse occupancy grid, so overlap is a
// union: two obstacles covering the same cell count once. Panes and card
// padding are not obstacles: a body over an empty corner of a card is free.
import type { Bounds, Box, BodySize, Spot } from "./companionLayout.ts";

/** A spot is free when at most this share of the body's on-screen cells sit over an obstacle. */
export const FREE_SHARE_MAX = 0.15;
/** Grid cell size in CSS pixels. */
export const SPACE_CELL = 8;
/** Distance between candidate spots when scanning for free space. */
export const SPOT_STEP = 24;
/** A roam target is picked within this distance of the body when one is free, so most glides are short hops. */
export const HOP_RADIUS = 360;
/** Arrival: the body is this close to its target (CSS pixels) ... */
export const ARRIVE_DIST = 4;
/** ... and moving no faster than this (CSS pixels per second). */
export const ARRIVE_SPEED = 12;

const EPS = 1e-6;

export interface Occupancy {
  cell: number;
  cols: number;
  rows: number;
  covered: Uint8Array;
}

interface CellRange {
  c0: number;
  c1: number;
  r0: number;
  r1: number;
}

/** The cells a box touches, clipped to the grid. Empty ranges have c1 < c0 or r1 < r0. */
function rangeOf(box: Box, occ: Occupancy): CellRange {
  return {
    c0: Math.max(0, Math.floor(box.left / occ.cell)),
    c1: Math.min(occ.cols - 1, Math.floor((box.right - EPS) / occ.cell)),
    r0: Math.max(0, Math.floor(box.top / occ.cell)),
    r1: Math.min(occ.rows - 1, Math.floor((box.bottom - EPS) / occ.cell)),
  };
}

/** Rasterises the obstacle rectangles (text and controls) over the viewport. Any cell an obstacle touches counts as covered. */
export function buildOccupancy(
  obstacles: readonly Box[],
  viewport: { width: number; height: number },
  cell: number = SPACE_CELL,
): Occupancy {
  const cols = Math.max(1, Math.ceil(viewport.width / cell));
  const rows = Math.max(1, Math.ceil(viewport.height / cell));
  const covered = new Uint8Array(cols * rows);
  const occ: Occupancy = { cell, cols, rows, covered };
  for (const box of obstacles) {
    const { c0, c1, r0, r1 } = rangeOf(box, occ);
    for (let r = r0; r <= r1; r++) {
      for (let c = c0; c <= c1; c++) covered[r * cols + c] = 1;
    }
  }
  return occ;
}

/**
 * The share of the body's on-screen cells that sit over an obstacle, from 0 to 1.
 * A body with no on-screen cell at all counts as fully covered, so it is never free.
 */
export function overlapShare(occ: Occupancy, body: Box): number {
  const { c0, c1, r0, r1 } = rangeOf(body, occ);
  if (c1 < c0 || r1 < r0) return 1;
  let total = 0;
  let hit = 0;
  for (let r = r0; r <= r1; r++) {
    for (let c = c0; c <= c1; c++) {
      total++;
      if (occ.covered[r * occ.cols + c]) hit++;
    }
  }
  return hit / total;
}

/** True when a body placed at this box overlaps the obstacles by no more than the limit. */
export function isFreeBox(occ: Occupancy, box: Box, limit: number = FREE_SHARE_MAX): boolean {
  return overlapShare(occ, box) <= limit;
}

export function boxAt(spot: Spot, body: BodySize): Box {
  return { left: spot.x, top: spot.y, right: spot.x + body.width, bottom: spot.y + body.height };
}

/** True when a body at this top-left spot is mostly free of text and controls. */
export function isFreeSpot(occ: Occupancy, spot: Spot, body: BodySize, limit: number = FREE_SHARE_MAX): boolean {
  return isFreeBox(occ, boxAt(spot, body), limit);
}

/** Values from min to max in steps, always including max. */
function stepsBetween(min: number, max: number, step: number): number[] {
  const values: number[] = [];
  for (let v = min; v < max - EPS; v += step) values.push(v);
  values.push(max);
  return values;
}

/** Every candidate spot inside the bounds whose body is mostly free, in reading order. */
export function freeSpots(
  occ: Occupancy,
  bounds: Bounds,
  body: BodySize,
  step: number = SPOT_STEP,
  limit: number = FREE_SHARE_MAX,
): Spot[] {
  const spots: Spot[] = [];
  for (const y of stepsBetween(bounds.minY, bounds.maxY, step)) {
    for (const x of stepsBetween(bounds.minX, bounds.maxX, step)) {
      const spot = { x, y };
      if (isFreeSpot(occ, spot, body, limit)) spots.push(spot);
    }
  }
  return spots;
}

/** The spot itself when it is free, else the free candidate nearest to it; null when the page has no free spot. */
export function nearestFreeSpot(occ: Occupancy, bounds: Bounds, body: BodySize, from: Spot): Spot | null {
  if (isFreeSpot(occ, from, body)) return from;
  let best: Spot | null = null;
  let bestDistance = Infinity;
  for (const spot of freeSpots(occ, bounds, body)) {
    const distance = Math.hypot(spot.x - from.x, spot.y - from.y);
    if (distance < bestDistance) {
      bestDistance = distance;
      best = spot;
    }
  }
  return best;
}

/** A free spot chosen from the injected random source (values in [0, 1)); null when there is none. */
export function pickFreeSpot(spots: readonly Spot[], random: () => number): Spot | null {
  if (spots.length === 0) return null;
  return spots[Math.min(spots.length - 1, Math.floor(random() * spots.length))];
}

/** The candidate with the smallest overlap, first one winning a tie. Used when no spot is free. */
export function leastCoveredSpot(occ: Occupancy, candidates: readonly Spot[], body: BodySize): Spot | null {
  let best: Spot | null = null;
  let bestShare = Infinity;
  for (const spot of candidates) {
    const share = overlapShare(occ, boxAt(spot, body));
    if (share < bestShare) {
      bestShare = share;
      best = spot;
    }
  }
  return best;
}

/** How the body is drawn at a spot: "front" over the page when no text or control is under it, "behind" the page otherwise. */
export type Layer = "front" | "behind";

export function layerAt(occ: Occupancy, spot: Spot, body: BodySize): Layer {
  return isFreeSpot(occ, spot, body) ? "front" : "behind";
}

/** True when a moving body has reached its target and is slow enough to surface there. */
export function hasArrived(distance: number, speed: number): boolean {
  return distance <= ARRIVE_DIST && speed <= ARRIVE_SPEED;
}

/**
 * A roam target: a free spot drawn at random, or null when the page has none. From a
 * position, a free spot within the hop radius (other than where it already is) is
 * preferred, so the body does not glide across the whole page through text.
 */
export function chooseRoamSpot(
  occ: Occupancy,
  bounds: Bounds,
  body: BodySize,
  random: () => number,
  from?: Spot,
): Spot | null {
  const free = freeSpots(occ, bounds, body);
  if (from) {
    const near = free.filter((spot) => {
      const distance = Math.hypot(spot.x - from.x, spot.y - from.y);
      return distance > EPS && distance <= HOP_RADIUS;
    });
    const hop = pickFreeSpot(near, random);
    if (hop) return hop;
  }
  return pickFreeSpot(free, random);
}
