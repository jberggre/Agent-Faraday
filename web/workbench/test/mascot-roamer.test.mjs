import assert from "node:assert/strict";
import test from "node:test";

import { MascotRoamer } from "../components/mascot-roamer.js";
import { spriteCells } from "../components/mascot-art.js";

function fakeWindow() {
  const context = new Proxy({}, { get: () => () => {}, set: () => true });
  const canvas = {
    style: {}, width: 0, height: 0,
    getContext: () => context,
    setAttribute() {}, remove() {},
  };
  const doc = {
    hidden: false,
    body: { appendChild() {} },
    createElement: () => canvas,
    addEventListener() {}, removeEventListener() {},
    querySelectorAll: () => [],
  };
  const win = {
    innerWidth: 1000, innerHeight: 700, devicePixelRatio: 1,
    addEventListener() {}, removeEventListener() {},
    requestAnimationFrame: () => 1, cancelAnimationFrame() {},
    matchMedia: () => ({ matches: false }),
    performance: { now: () => 0 },
  };
  return { doc, win };
}

test("a persona picked while the mascot is hidden is the one drawn when it returns", () => {
  const { doc, win } = fakeWindow();
  const roamer = new MascotRoamer({ document: doc, window: win, rng: () => 0.5 });
  roamer.update({ mascot: "nebula", shown: true });
  // A dialog opens (the mascot hides) and the person picks Vesper in it.
  roamer.update({ mascot: "vesper", shown: false });
  roamer.update({ mascot: "vesper", shown: true });
  assert.equal(roamer.particles.length, spriteCells("vesper").length);
  roamer.update({ mascot: "buddy", shown: true });
  assert.equal(roamer.particles.length, spriteCells("buddy").length);
  roamer.destroy?.();
});
