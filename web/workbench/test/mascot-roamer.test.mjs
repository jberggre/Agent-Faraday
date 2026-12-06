import assert from "node:assert/strict";
import test from "node:test";

import { MascotRoamer } from "../components/mascot-roamer.js";
import { spriteCells } from "../components/mascot-art.js";

function fakeWindow() {
  let rafId = 1;
  const context = new Proxy(
    {
      save() {},
      restore() {},
      clearRect() {},
      fillRect() {},
      fillText() {},
      createLinearGradient: () => ({ addColorStop() {} }),
    },
    {
      get(target, prop) {
        return prop in target ? target[prop] : () => {};
      },
      set() {
        return true;
      },
    },
  );
  const canvas = {
    style: {},
    width: 0,
    height: 0,
    getContext: () => context,
    setAttribute() {},
    remove() {},
  };
  const doc = {
    hidden: false,
    body: { appendChild() {} },
    createElement: () => canvas,
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  const win = {
    innerWidth: 1600,
    innerHeight: 900,
    devicePixelRatio: 1,
    addEventListener() {},
    removeEventListener() {},
    requestAnimationFrame: () => rafId++,
    cancelAnimationFrame() {},
    matchMedia: () => ({ matches: false }),
    performance: { now: () => 0 },
  };
  return { doc, win, canvas };
}

test("a persona picked while the mascot is hidden is the one drawn when it returns", () => {
  const { doc, win } = fakeWindow();
  const roamer = new MascotRoamer({ document: doc, window: win, rng: () => 0.5 });
  roamer.update({ mascot: "nebula", shown: true });
  // A dialog opens (the mascot hides) and the person picks Vesper in it.
  roamer.update({ mascot: "vesper", shown: false });
  roamer.update({ mascot: "vesper", shown: true });
  assert.equal(roamer.particles.length, spriteCells("vesper").length);
  roamer.update({ mascot: "sparky", shown: true });
  assert.equal(roamer.particles.length, spriteCells("sparky").length);
  roamer.destroy?.();
});

test("toggling shown off hides the canvas and toggling back on restores it in a wing", () => {
  const { doc, win, canvas } = fakeWindow();
  const roamer = new MascotRoamer({ document: doc, window: win, rng: () => 0.5 });
  roamer.update({ mascot: "nebula", shown: true, reducedMotion: true });
  assert.equal(canvas.style.display, "");
  assert.ok(roamer.wings);
  assert.ok(roamer.home);
  roamer.update({ mascot: "nebula", shown: false, reducedMotion: true });
  assert.equal(canvas.style.display, "none");
  roamer.update({ mascot: "nebula", shown: true, reducedMotion: true });
  assert.equal(canvas.style.display, "");
  roamer.destroy?.();
});

test("clicking on a perched mascot disperses it to flow to the opposite wing while outside clicks do not", () => {
  const { doc, win } = fakeWindow();
  const roamer = new MascotRoamer({ document: doc, window: win, rng: () => 0.5 });
  roamer.update({ mascot: "nebula", shown: true, reducedMotion: false });
  assert.equal(roamer.phase, "perched");
  const startSide = roamer.side;
  const box = roamer.box;

  // Click far outside the mascot box: does not disperse.
  roamer.onPointerDown({ clientX: 10, clientY: 10, timeStamp: 100 });
  assert.equal(roamer.phase, "perched");

  // Click right on the mascot: disperses and flows to the opposite wing.
  roamer.onPointerDown({
    clientX: box.x + box.width / 2,
    clientY: box.y + box.height / 2,
    timeStamp: 200,
  });
  assert.equal(roamer.phase, "flowing");
  assert.notEqual(roamer.side, startSide);
  roamer.destroy?.();
});
