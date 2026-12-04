import test from "node:test";
import assert from "node:assert/strict";

import { SPRITES, spriteCells, spriteSize } from "../components/mascot-art.js";
import {
  PHASES, boxesOverlap, createParticles, findFreeBox, hiddenFraction, nextPhase, phaseDuration, pickBehaviour, settleParticles, stepParticles,
} from "../components/mascot-motion.js";

const viewport = { width: 1400, height: 900 };
const seeded = (seed = 7) => () => { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646; };

test("each mascot has its own plain-ASCII sprite", () => {
  for (const id of ["nebula", "buddy", "vesper"]) {
    const cells = spriteCells(id);
    assert.ok(cells.length > 60, `${id} has enough cells`);
    assert.ok(cells.every((c) => /^[\x21-\x7e]$/.test(c.ch)), `${id} uses printable ASCII only`);
    const size = spriteSize(id);
    assert.ok(size.cols >= 20 && size.rows >= 10);
  }
  assert.notDeepEqual(SPRITES.nebula, SPRITES.buddy);
  assert.notDeepEqual(SPRITES.buddy, SPRITES.vesper);
});

test("findFreeBox returns a box clear of every button and inside the window", () => {
  const obstacles = [
    { x: 1075, y: 815, width: 60, height: 36 }, // Send
    { x: 520, y: 815, width: 120, height: 36 },
    { x: 0, y: 0, width: 260, height: 900 }, // sidebar
  ];
  const box = findFreeBox({ width: 150, height: 130 }, obstacles, viewport, { x: 1100, y: 830 });
  assert.ok(box);
  for (const o of obstacles) assert.equal(boxesOverlap(box, o, 6), false, JSON.stringify(o));
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width && box.y + box.height <= viewport.height);
});

test("findFreeBox gives up rather than cover a button when the window is full", () => {
  const wall = [{ x: 0, y: 0, width: 1400, height: 900 }];
  assert.equal(findFreeBox({ width: 150, height: 130 }, wall, viewport, { x: 700, y: 450 }), null);
});

test("particles form the sprite, hold it, then dissolve to nothing", () => {
  const cells = spriteCells("buddy");
  const rng = seeded();
  const particles = createParticles(cells, { x: 0, y: 0, width: 1400, height: 900 }, rng);
  const origin = { x: 400, y: 300 };
  const cell = { w: 6, h: 10 };
  for (let i = 0; i < 180; i += 1) stepParticles(particles, { phase: "forming", dt: 1 / 30, origin, cell, time: i / 30 });
  for (const p of particles) {
    assert.ok(Math.abs(p.x - (origin.x + p.cx * cell.w)) < 1.5, "x settles");
    assert.ok(Math.abs(p.y - (origin.y + p.cy * cell.h)) < 1.5, "y settles");
    assert.ok(p.alpha > 0.95);
  }
  for (let i = 0; i < 60; i += 1) stepParticles(particles, { phase: "dissolving", dt: 1 / 30, origin, cell, time: 6 + i / 30 });
  assert.ok(particles.every((p) => p.alpha < 0.05), "dissolved");
});

test("a bobbing mascot moves a little but stays near its place", () => {
  const particles = createParticles(spriteCells("vesper"), { x: 0, y: 0, width: 1400, height: 900 }, seeded(3));
  const origin = { x: 400, y: 300 };
  const cell = { w: 6, h: 10 };
  settleParticles(particles, origin, cell);
  const first = particles[0];
  const ys = [];
  for (let i = 0; i < 120; i += 1) {
    stepParticles(particles, { phase: "idle", dt: 1 / 30, origin, cell, time: i / 30 });
    ys.push(first.y);
  }
  const span = Math.max(...ys) - Math.min(...ys);
  assert.ok(span > 1 && span < 12, `bob span ${span}`);
});

test("the life cycle goes form, idle, dissolve, gone, form again", () => {
  assert.deepEqual(PHASES, ["forming", "idle", "dissolving", "gone"]);
  let phase = "forming";
  const seen = [];
  for (let i = 0; i < 5; i += 1) {
    seen.push(phase);
    phase = nextPhase(phase);
  }
  assert.deepEqual(seen, ["forming", "idle", "dissolving", "gone", "forming"]);
  const rng = seeded();
  for (const name of PHASES) {
    const seconds = phaseDuration(name, rng);
    assert.ok(seconds > 0.5 && seconds < 20, `${name} lasts ${seconds}s`);
  }
});

test("a fast cursor rushing at the mascot sends it behind a card; a slow far one does not", () => {
  const mascot = { x: 600, y: 400, width: 150, height: 130 };
  const cards = [{ x: 800, y: 380, width: 300, height: 200 }];
  const startled = pickBehaviour({
    cursor: { x: 640, y: 450 }, previous: { x: 1000, y: 700 }, dt: 0.05, mascot, cards, obstacles: [], viewport, rng: seeded(),
  });
  assert.equal(startled.kind, "hide");
  assert.ok(hiddenFraction(startled.box, cards) >= 0.6, "mostly behind the card");
  const calm = pickBehaviour({
    cursor: { x: 100, y: 100 }, previous: { x: 99, y: 100 }, dt: 0.05, mascot, cards, obstacles: [], viewport, rng: () => 0.99,
  });
  assert.equal(calm.kind, null);
});

test("following the cursor keeps a distance and never lands on a button", () => {
  const obstacles = [{ x: 560, y: 380, width: 100, height: 40 }];
  const result = pickBehaviour({
    cursor: { x: 610, y: 400 }, previous: { x: 605, y: 400 }, dt: 0.05, mascot: { x: 900, y: 500, width: 150, height: 130 },
    cards: [], obstacles, viewport, rng: () => 0.001, forceFollow: true,
  });
  assert.equal(result.kind, "follow");
  assert.equal(boxesOverlap(result.box, obstacles[0], 6), false);
  const cx = result.box.x + result.box.width / 2;
  const cy = result.box.y + result.box.height / 2;
  assert.ok(Math.hypot(cx - 610, cy - 400) > 90, "keeps off the pointer");
});
