import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { PRIORITY } from "../live/mood.js";
import { NebulaFace, PHASE_FOR_MOOD, adaptScale, gridFor } from "../live/nebula-face.js";
import { PERSONA_ORDER, PHASE_ORDER } from "../live/nebula/phases.js";

const root = new URL("../../../", import.meta.url);

test("the built art is exactly the owner's source", async () => {
  const { compile, names } = await import(new URL("tools/build_nebula.mjs", root));
  for (const name of names()) {
    const built = readFileSync(new URL(`web/workbench/live/nebula/${name.replace(/\.ts$/, ".js")}`, root), "utf8");
    assert.equal(built, compile(name), `${name}: run node tools/build_nebula.mjs`);
  }
});

test("the art reaches nothing outside itself", () => {
  const dir = new URL("web/workbench/live/nebula/", root);
  for (const name of readdirSync(dir)) {
    const text = readFileSync(new URL(name, dir), "utf8");
    assert.doesNotMatch(text, /\b(fetch|XMLHttpRequest|WebSocket|localStorage|document\.|window\.|eval)\b/);
  }
});

test("every mood Faraday has is a phase the art has", () => {
  for (const mood of PRIORITY) assert.ok(PHASE_ORDER.includes(PHASE_FOR_MOOD[mood]), mood);
  assert.equal(PHASE_FOR_MOOD.sleeping, "sleeping");
  assert.equal(PHASE_FOR_MOOD.alert, "overheating");
});

function canvas() {
  const drawn = [];
  const context = {
    setTransform() {}, fillRect() {}, createRadialGradient: () => ({ addColorStop() {} }),
    fillText: (c, x, y) => drawn.push([c, x, y]),
  };
  return { drawn, node: { getContext: () => context, getBoundingClientRect: () => ({ width: 640, height: 360, left: 0, top: 0 }), addEventListener() {}, removeEventListener() {}, style: {} } };
}

function face(options = {}) {
  const c = canvas();
  const f = new NebulaFace(c.node, { autostart: false, storage: null, ...options });
  return { f, drawn: c.drawn };
}

for (const persona of PERSONA_ORDER) {
  test(`${persona} draws in every mood, and differently`, () => {
    const seen = new Set();
    for (const mood of PRIORITY) {
      const { f, drawn } = face();
      f.setPersona(persona);
      f.setMood(mood);
      for (let t = 1; t < 5000; t += 250) f.step(t);
      drawn.length = 0;
      f.step(5001);
      assert.ok(drawn.length > 200, `${persona}/${mood} drew ${drawn.length}`);
      for (const [, x, y] of drawn) assert.ok(Number.isFinite(x) && Number.isFinite(y));
      seen.add(f.state.phase);
    }
    assert.ok(seen.size >= 6);
  });
}

test("the mouth follows the real sound, not a made-up rhythm", () => {
  const { f } = face();
  f.setSpeechLevel(0.8);
  for (let t = 1; t < 2000; t += 50) f.step(t);
  assert.ok(Math.abs(f.state.speech.level - 0.8) < 0.01);
  f.setSpeechLevel(0);
  for (let t = 2000; t < 6000; t += 50) f.step(t);
  assert.equal(f.state.speech.level, 0);
  assert.equal(f.state.isTalking, false);
});

test("bad speech levels are harmless", () => {
  const { f } = face();
  for (const bad of [NaN, -4, 9, undefined, "x"]) { f.setSpeechLevel(bad); f.step(10); }
  assert.ok(f.state.speech.level >= 0 && f.state.speech.level <= 1);
});

test("handing work to another tool is shown as communing", () => {
  const { f } = face();
  f.setCommuning(true);
  for (let t = 1; t < 4000; t += 50) f.step(t);
  assert.ok(f.state.communeBlend > 0.9 && f.state.communing);
});

test("an unknown face is ignored and the choice is remembered", () => {
  const kept = new Map();
  const storage = { getItem: (k) => kept.get(k) ?? null, setItem: (k, v) => kept.set(k, v) };
  const { f } = face({ storage });
  f.setPersona("vesper");
  f.setPersona("nobody");
  assert.equal(f.persona, "vesper");
  assert.equal(face({ storage }).f.persona, "vesper");
  assert.equal(face({ storage: { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } } }).f.persona, "nebula");
});

test("a slow computer gets larger cells, and a fast one gets the detail back", () => {
  assert.ok(adaptScale(1, 80) > 1);
  assert.ok(adaptScale(2, 5) < 2);
  assert.equal(adaptScale(1, 5), 1);
  assert.ok(adaptScale(3.9, 500) <= 4);
  let scale = 1;
  for (let i = 0; i < 200; i += 1) scale = adaptScale(scale, 60 / (scale * scale));
  assert.ok(60 / (scale * scale) < 34 && scale < 3);
});

test("a huge screen is bounded", () => {
  const grid = gridFor(7680, 4320, 1);
  assert.ok(grid.cols * grid.rows <= 16_000);
});

test("calm motion is honoured", () => {
  const { f } = face({ reducedMotion: true });
  f.step(16);
  assert.equal(f.state.reducedMotion, true);
});

test("stopping releases everything", () => {
  const { f } = face();
  f.destroy();
  assert.equal(f.frame, 0);
});

test("the old placeholder face is gone", () => {
  assert.equal(existsSync(new URL("web/workbench/live/face.js", root)), false);
});

test("palettes change the colours, survive a reload and refuse nonsense", () => {
  const kept = new Map();
  const storage = { getItem: (k) => kept.get(k) ?? null, setItem: (k, v) => kept.set(k, v) };
  const { f } = face({ storage });
  const before = JSON.stringify(f.phaseParams("idle").palette);
  f.setPalette("aurora");
  assert.notEqual(JSON.stringify(f.phaseParams("idle").palette), before);
  f.setPalette("constructor");
  assert.equal(f.palette, "aurora");
  f.setPalette("custom", { core: "#112233", primary: "javascript:alert(1)" });
  const again = face({ storage }).f;
  assert.equal(again.palette, "custom");
  assert.equal(again.custom.core, "#112233");
  assert.match(again.custom.primary, /^#[0-9A-F]{6}$/i);
  kept.set("faraday.live.palette", "{broken");
  assert.equal(face({ storage }).f.palette, "classic");
  f.step(10);
});

test("a feeling shows for a moment, and never hides a fault or a question", () => {
  const { f } = face();
  f.setMood("working");
  f.step(1);
  f.express("wonder");
  f.step(30);
  assert.equal(f.state.phase, "wonder");
  for (const mood of ["alert", "concerned", "listening"]) {
    f.setMood(mood);
    f.step(60);
    assert.equal(f.state.phase, PHASE_FOR_MOOD[mood]);
  }
  f.setMood("working");
  for (let t = 100; t < 8000; t += 100) f.step(t);
  assert.equal(f.state.phase, "thinking");
  f.express("constructor");
  f.step(8100);
  assert.equal(f.state.phase, "thinking");
});

test("a face that stands still is drawn again after the picture is resized, then rests", () => {
  const face = Object.create(NebulaFace.prototype);
  let drawn = 0;
  Object.assign(face, { lastDraw: 50, canvas: { getBoundingClientRect: () => ({ width: 10, height: 10 }) }, step: () => { drawn += 1; }, paint: () => {} });
  face.setRate(0);
  const tick = (now) => { try { face.tick(now); } catch {} };
  tick(1000); assert.equal(drawn, 0);
  face.resize();
  tick(2000); tick(3000);
  assert.equal(drawn, 1);

  face.setPersona("vesper");
  tick(4000); tick(5000);
  assert.equal(drawn, 2);

  face.setPalette("aurora");
  tick(6000); tick(7000);
  assert.equal(drawn, 3);
});
