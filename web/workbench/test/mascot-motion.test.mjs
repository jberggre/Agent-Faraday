import test from "node:test";
import assert from "node:assert/strict";

import { SPRITES, spriteCells, spriteSize } from "../components/mascot-art.js";
import {
  PHASES,
  boxesOverlap,
  computeGaze,
  computeWings,
  createParticles,
  findFreeBox,
  findWingSpot,
  nextPhase,
  phaseDuration,
  pickBehaviour,
  settleParticles,
  stepParticles,
} from "../components/mascot-motion.js";

const viewport = { width: 1600, height: 900 };
const seeded = (seed = 7) => () => {
  seed = (seed * 16807) % 2147483647;
  return (seed - 1) / 2147483646;
};

test("each mascot has its own plain-ASCII sprite and Nebula is ovular", () => {
  for (const id of ["nebula", "sparky", "vesper"]) {
    const cells = spriteCells(id);
    assert.ok(cells.length > 60, `${id} has enough cells`);
    assert.ok(
      cells.every((c) => /^[\x21-\x7e]$/.test(c.ch)),
      `${id} uses printable ASCII only`,
    );
    assert.ok(cells.some((c) => c.role === "eye"), `${id} tags eye cells for gaze tracking`);
    assert.ok(cells.some((c) => c.role === "body"), `${id} tags body cells`);
    const size = spriteSize(id);
    assert.ok(size.cols >= 20 && size.rows >= 10);
  }
  const neb = spriteSize("nebula");
  assert.ok(neb.cols * 5.6 > neb.rows * 9.6 * 1.3, "nebula should be noticeably wider than tall (ovular)");
  assert.notDeepEqual(SPRITES.nebula, SPRITES.sparky);
  assert.notDeepEqual(SPRITES.sparky, SPRITES.vesper);
});

test("findFreeBox returns a box clear of every button and inside the window", () => {
  const obstacles = [
    { x: 1075, y: 815, width: 60, height: 36 },
    { x: 520, y: 815, width: 120, height: 36 },
    { x: 0, y: 0, width: 260, height: 900 },
  ];
  const box = findFreeBox({ width: 150, height: 130 }, obstacles, viewport, { x: 1100, y: 830 });
  assert.ok(box);
  for (const o of obstacles) assert.equal(boxesOverlap(box, o, 6), false, JSON.stringify(o));
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width && box.y + box.height <= viewport.height);
});

test("findWingSpot keeps the mascot strictly in the left or right wing and out of center stage", () => {
  const bounds = { left: 264, right: 1600, top: 50, bottom: 900 };
  const stage = { x: 590, y: 50, width: 680, height: 850 };
  const wings = computeWings({ viewport, bounds, stage });
  assert.ok(wings.left.width > 200);
  assert.ok(wings.right.width > 200);

  const leftSpot = findWingSpot({ width: 180, height: 130 }, wings, [], { preferSide: "left" });
  assert.ok(leftSpot);
  assert.equal(leftSpot.side, "left");
  assert.equal(boxesOverlap(leftSpot, stage, 0), false);
  assert.ok(leftSpot.x >= wings.left.x && leftSpot.x + leftSpot.width <= wings.left.x + wings.left.width);

  const rightSpot = findWingSpot({ width: 180, height: 130 }, wings, [], { preferSide: "right" });
  assert.ok(rightSpot);
  assert.equal(rightSpot.side, "right");
  assert.equal(boxesOverlap(rightSpot, stage, 0), false);
  assert.ok(rightSpot.x >= wings.right.x && rightSpot.x + rightSpot.width <= wings.right.x + wings.right.width);
});

test("findWingSpot returns null when neither wing is wide enough (never overlaps center text)", () => {
  const narrow = computeWings({
    viewport: { width: 900, height: 800 },
    bounds: { left: 264, right: 900, top: 50, bottom: 800 },
    stage: { x: 280, y: 50, width: 600, height: 750 },
  });
  assert.equal(findWingSpot({ width: 150, height: 120 }, narrow, []), null);
});

test("particles stay continuously visible through perched and flowing phases without disappearing", () => {
  const cells = spriteCells("sparky");
  const rng = seeded();
  const particles = createParticles(cells, { x: 280, y: 200, width: 200, height: 200 }, rng);
  const fromOrigin = { x: 300, y: 240 };
  const toOrigin = { x: 1320, y: 360 };
  const cell = { w: 5.6, h: 9.6 };

  for (let i = 0; i < 90; i += 1) {
    stepParticles(particles, { phase: "perched", dt: 1 / 30, origin: fromOrigin, cell, time: i / 30 });
    assert.ok(particles.every((p) => p.alpha > 0.4), "perched particles never disappear");
  }
  for (let i = 0; i < 120; i += 1) {
    const progress = (i + 1) / 120;
    stepParticles(particles, {
      phase: "flowing",
      dt: 1 / 30,
      origin: toOrigin,
      fromOrigin,
      cell,
      time: 3 + i / 30,
      progress,
    });
    assert.ok(particles.every((p) => p.alpha > 0.4), "flowing particles never disappear");
  }
  for (let i = 0; i < 60; i += 1) {
    stepParticles(particles, { phase: "perched", dt: 1 / 30, origin: toOrigin, cell, time: 7 + i / 30 });
  }
  for (const p of particles) {
    assert.ok(Math.abs(p.x - (toOrigin.x + p.cx * cell.w)) < 4, "x settles on target wing");
    assert.ok(Math.abs(p.y - (toOrigin.y + p.cy * cell.h)) < 4, "y settles on target wing");
  }
});

test("a perched mascot bobs gently and its eyes look toward the cursor", () => {
  const particles = createParticles(spriteCells("sparky"), { x: 280, y: 200, width: 200, height: 200 }, seeded(3));
  const origin = { x: 1320, y: 320 };
  const cell = { w: 5.6, h: 9.6 };
  settleParticles(particles, origin, cell);

  const first = particles[0];
  const ys = [];
  for (let i = 0; i < 90; i += 1) {
    stepParticles(particles, { phase: "perched", dt: 1 / 30, origin, cell, time: i / 30 });
    ys.push(first.y);
  }
  const span = Math.max(...ys) - Math.min(...ys);
  assert.ok(span > 1 && span < 12, `bob span ${span}`);

  const gaze = computeGaze({ x: 1600, y: 200 }, { x: 1400, y: 380 });
  assert.ok(gaze.x > 0.5 && gaze.y < -0.5, `gaze should point right and up: ${JSON.stringify(gaze)}`);

  settleParticles(particles, origin, cell);
  for (let i = 0; i < 45; i += 1) {
    stepParticles(particles, { phase: "perched", dt: 1 / 30, origin, cell, time: 0, gaze: { x: 1, y: 0 } });
  }
  const eye = particles.find((p) => p.role === "eye");
  const body = particles.find((p) => p.role === "body");
  assert.ok(eye && body);
  const eyeShift = eye.x - (origin.x + eye.cx * cell.w);
  const bodyShift = body.x - (origin.x + body.cx * cell.w);
  assert.ok(eyeShift > bodyShift + 3, `eye shifts more than body toward cursor (${eyeShift} vs ${bodyShift})`);
});

test("the life cycle alternates continuously between perched and flowing", () => {
  assert.deepEqual(PHASES, ["perched", "flowing"]);
  let phase = "perched";
  const seen = [];
  for (let i = 0; i < 4; i += 1) {
    seen.push(phase);
    phase = nextPhase(phase);
  }
  assert.deepEqual(seen, ["perched", "flowing", "perched", "flowing"]);
  const rng = seeded();
  for (const name of PHASES) {
    const seconds = phaseDuration(name, rng);
    assert.ok(seconds > 1 && seconds < 25, `${name} lasts ${seconds}s`);
  }
});

test("hovering only shyly peeks occasionally, while clicking on the mascot always disperses it to the opposite wing", () => {
  const wings = computeWings({
    viewport,
    bounds: { left: 264, right: 1600, top: 50, bottom: 900 },
    stage: { x: 590, y: 50, width: 680, height: 850 },
  });
  const mascot = { x: 320, y: 300, width: 180, height: 120, side: "left" };

  // Most hover approaches stay calm (rng >= shyChance).
  const calmHover = pickBehaviour({
    cursor: { x: 400, y: 350 },
    mascot,
    wings,
    obstacles: [],
    peeking: false,
    rng: () => 0.9,
  });
  assert.equal(calmHover.kind, null);

  // Occasional shy roll tucks partially behind the stage edge.
  const peeked = pickBehaviour({
    cursor: { x: 400, y: 350 },
    mascot,
    wings,
    obstacles: [],
    peeking: false,
    rng: () => 0.01,
  });
  assert.equal(peeked.kind, "peek");
  assert.equal(peeked.side, "left");
  assert.ok(peeked.box.x + peeked.box.width > wings.stage.x, "shy peek tucks partially behind stage edge");

  const dispersedOnPoke = pickBehaviour({
    cursor: { x: 560, y: 360 },
    mascot: peeked.box,
    wings,
    obstacles: [],
    peeking: true,
    rng: () => 0.01,
  });
  assert.equal(dispersedOnPoke.kind, "disperse");
  assert.equal(dispersedOnPoke.side, "right");
  assert.equal(boxesOverlap(dispersedOnPoke.box, wings.stage, 0), false);

  // Clicking on the mascot always disperses regardless of rng.
  const clicked = pickBehaviour({
    cursor: { x: 400, y: 350 },
    mascot,
    wings,
    obstacles: [],
    clicked: true,
    rng: () => 0.99,
  });
  assert.equal(clicked.kind, "disperse");
  assert.equal(clicked.side, "right");
  assert.equal(boxesOverlap(clicked.box, wings.stage, 0), false);

  const far = pickBehaviour({
    cursor: { x: 1400, y: 700 },
    mascot,
    wings,
    obstacles: [],
    rng: () => 0.01,
  });
  assert.equal(far.kind, null);
});
