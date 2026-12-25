import test from "node:test";
import assert from "node:assert/strict";
import {
  FLARE_LAP_SECONDS,
  LIVING_FORMS,
  LIVING_MOODS,
  LIVING_RAMP,
  LivingNebula,
  MORPH_DURATION_MS as STUDIO_MORPH_DURATION_MS,
  autoLivingCharset,
  buildLivingCloudSet,
  livingGlyphSize,
  livingMoodFor,
  measureLivingCell,
  parseLivingPersona,
  selectFormCloud,
} from "../packages/nebula/src/index.ts";
import { NEBULA_MOODS, normalizeNebulaMood } from "../packages/nebula/src/index.ts";
import type {
  LivingCharset,
  LivingFraming,
  LivingForm,
  LivingMoodId,
  LivingPointer,
  LivingSettings,
  NebulaPersona,
} from "../packages/nebula/src/index.ts";

const FORMS: LivingForm[] = ["nebula", "sparky", "vesper"];
const DIRECTIONAL_GLYPHS = new Set(["~", "-", "|", "\\", "/", "=", "#", "*", "+"]);

interface FakeContext {
  font: string;
  fillStyle: string;
  textBaseline: string;
  clearRect(x: number, y: number, w: number, h: number): void;
  fillRect(x: number, y: number, w: number, h: number): void;
  fillText(text: string, x: number, y: number): void;
  measureText(text: string): { width: number };
}

function fakeContext(advance = 0.6): FakeContext {
  let font = "";
  return {
    get font() {
      return font;
    },
    set font(value: string) {
      font = value;
    },
    fillStyle: "",
    textBaseline: "alphabetic",
    clearRect() {},
    fillRect() {},
    fillText() {},
    measureText(text: string) {
      const match = /(\d+(?:\.\d+)?)px/.exec(font);
      const px = match ? Number(match[1]) : 10;
      return { width: text.length * px * advance };
    },
  };
}

interface DrawnText {
  ch: string;
  x: number;
  y: number;
  style: string;
}

interface DrawnRect {
  x: number;
  y: number;
  w: number;
  h: number;
  style: string;
}

interface Capture {
  ctx: FakeContext;
  texts: DrawnText[];
  rects: DrawnRect[];
  clears: () => number;
}

function captureContext(): Capture {
  const base = fakeContext();
  const texts: DrawnText[] = [];
  const rects: DrawnRect[] = [];
  let clears = 0;
  const ctx: FakeContext = {
    get font() {
      return base.font;
    },
    set font(value: string) {
      base.font = value;
    },
    get fillStyle() {
      return base.fillStyle;
    },
    set fillStyle(value: string) {
      base.fillStyle = value;
    },
    get textBaseline() {
      return base.textBaseline;
    },
    set textBaseline(value: string) {
      base.textBaseline = value;
    },
    clearRect() {
      clears++;
    },
    fillRect(x, y, w, h) {
      rects.push({ x, y, w, h, style: base.fillStyle });
    },
    fillText(ch, x, y) {
      texts.push({ ch, x, y, style: base.fillStyle });
    },
    measureText(text) {
      return base.measureText(text);
    },
  };
  return { ctx, texts, rects, clears: () => clears };
}

function settingsFor(overrides: Partial<LivingSettings> = {}): LivingSettings {
  return {
    form: "nebula",
    framing: "hero",
    charset: "directional",
    mood: "idle",
    particles: 1400,
    glyphSize: 7,
    glowIntensity: 0.45,
    morphDuration: 2.3,
    paused: false,
    compact: false,
    transparentBg: true,
    reducedMotion: false,
    ...overrides,
  };
}

interface RenderResult {
  engine: LivingNebula;
  settings: LivingSettings;
  capture: Capture;
  cssW: number;
  cssH: number;
  cols: number;
  rows: number;
  metrics: ReturnType<typeof measureLivingCell>;
  lastStats: ReturnType<LivingNebula["stepAndRender"]>;
}

function makeEngine(opts: { form?: LivingForm; framing?: LivingFraming; particles?: number; seed?: number } = {}): LivingNebula {
  return new LivingNebula(opts.form ?? "nebula", opts.framing ?? "hero", opts.particles ?? 1400, opts.seed ?? 42);
}

function render(
  engine: LivingNebula,
  opts: {
    cols?: number;
    rows?: number;
    settings?: Partial<LivingSettings>;
    frames?: number;
    dt?: number;
    pointer?: LivingPointer;
    beforeEach?: (engine: LivingNebula, settings: LivingSettings, frame: number) => void;
  } = {},
): RenderResult {
  const settings = settingsFor(opts.settings);
  const cols = opts.cols ?? 64;
  const rows = opts.rows ?? 24;
  const measure = fakeContext();
  const metrics = measureLivingCell(measure, settings.glyphSize, settings.charset);
  const cssW = cols * metrics.cellW;
  const cssH = rows * metrics.cellH;
  const capture = captureContext();
  const frames = opts.frames ?? 1;
  const dt = opts.dt ?? 0.016;
  const pointer = opts.pointer ?? { active: false, wx: 0, wy: 0, vx: 0, vy: 0, down: false, strength: 0 };
  let lastStats: ReturnType<LivingNebula["stepAndRender"]> = { cols: 0, rows: 0, particles: 0, morphProgress: 1, isMorphing: false };
  for (let frame = 0; frame < frames; frame++) {
    opts.beforeEach?.(engine, settings, frame);
    lastStats = engine.stepAndRender(
      capture.ctx as unknown as CanvasRenderingContext2D,
      cssW - 0.02,
      cssH - 0.02,
      dt,
      settings,
      pointer,
    );
  }
  return { engine, settings, capture, cssW: cssW - 0.02, cssH: cssH - 0.02, cols, rows, metrics, lastStats };
}

/** Projects the captured glyph draws back onto the character grid. */
function gridFrom(result: RenderResult): string[] {
  const grid: string[][] = Array.from({ length: result.rows }, () => Array.from({ length: result.cols }, () => " "));
  const halfW = (result.cols * result.metrics.cellW) / 2;
  const halfH = (result.rows * result.metrics.cellH) / 2;
  const originX = result.cssW * 0.5 - halfW;
  const originY = result.cssH * 0.5 - halfH;
  for (const draw of result.capture.texts) {
    const col = Math.round((draw.x - originX) / result.metrics.cellW);
    const row = Math.round((draw.y - originY) / result.metrics.cellH);
    if (row >= 0 && row < result.rows && col >= 0 && col < result.cols) grid[row][col] = draw.ch;
  }
  return grid.map((row) => row.join(""));
}

function opSignature(result: RenderResult): string {
  return result.capture.texts.map((t) => `${t.ch}@${t.x.toFixed(3)},${t.y.toFixed(3)}:${t.style}`).join("|");
}

function colourSum(result: RenderResult): number {
  let sum = 0;
  for (const draw of result.capture.texts) {
    const match = /rgb\((\d+),(\d+),(\d+)\)/.exec(draw.style);
    if (match) sum += Number(match[1]) + Number(match[2]) + Number(match[3]);
  }
  return sum;
}

// ---------------------------------------------------------------- cloud data

test("living cloud sets are deterministic, cached, and every form has one particle per seed", () => {
  const a = buildLivingCloudSet(2000, 42);
  const b = buildLivingCloudSet(2000, 42);
  assert.equal(a, b, "cloud sets should be cached per particle count and seed");
  assert.notEqual(buildLivingCloudSet(2000, 7), a);
  for (const form of FORMS) {
    for (const framing of ["hero", "avatar"] as const) {
      const cloud = selectFormCloud(a, form, framing);
      assert.equal(cloud.count, 2000, `${form}/${framing} count`);
      assert.equal(cloud.x.length, 2000);
      assert.equal(cloud.y.length, 2000);
      assert.equal(cloud.band.length, 2000);
      assert.equal(cloud.feature.length, 2000);
      assert.equal(cloud.counts.total, 2000);
    }
  }
  assert.equal(a.nebulaHero.counts.blue, Math.round(2000 * 0.37));
  assert.equal(a.nebulaHero.counts.orange, Math.round(2000 * 0.32));
  assert.equal(a.nebulaHero.counts.cyan, Math.round(2000 * 0.22));
  assert.ok(a.delays.length >= Math.max(a.nebulaHero.count, a.nebulaAvatar.count, a.sparky.count, a.vesper.count));
});

test("cloud building clamps tiny particle counts and keeps finite coordinates", () => {
  const small = buildLivingCloudSet(200, 42);
  assert.equal(small.nebulaHero.counts.total, 1000);
  for (const form of FORMS) {
    const cloud = selectFormCloud(small, form, "hero");
    for (let i = 0; i < cloud.count; i++) {
      assert.ok(Number.isFinite(cloud.x[i]) && Number.isFinite(cloud.y[i]));
      assert.ok(cloud.x[i] > -3 && cloud.x[i] < 3 && cloud.y[i] > -3 && cloud.y[i] < 3);
      assert.ok(cloud.role[i] >= 0 && cloud.role[i] <= 1);
      assert.ok(cloud.band[i] >= 0 && cloud.band[i] <= 3);
    }
  }
});

test("forms carry their signature parts: wings and eye rings, Sparky's face, Vesper's owl face", () => {
  const clouds = buildLivingCloudSet(2400, 42);
  const hasFeature = (cloud: { feature: Uint8Array; count: number }, feature: number) => {
    for (let i = 0; i < cloud.count; i++) if (cloud.feature[i] === feature) return true;
    return false;
  };
  assert.ok(hasFeature(clouds.nebulaHero, 5), "hero nebula has orbiting ring dust");
  assert.ok(hasFeature(clouds.nebulaHero, 3), "hero nebula has a star core");
  assert.ok(hasFeature(clouds.nebulaAvatar, 3), "eye nebula has a star core");
  assert.ok(hasFeature(clouds.sparky, 1), "Sparky has bright eyes");
  assert.ok(hasFeature(clouds.sparky, 2), "Sparky has a mouth");
  assert.ok(hasFeature(clouds.vesper, 1), "Vesper has great eyes");
  assert.ok(hasFeature(clouds.vesper, 2), "Vesper has a beak and chest");
  assert.ok(clouds.nebulaHero.x.length === clouds.nebulaAvatar.x.length);
  // The hero and avatar clouds are different shapes.
  let differs = false;
  for (let i = 0; i < 200; i++) {
    if (clouds.nebulaHero.x[i] !== clouds.nebulaAvatar.x[i] || clouds.nebulaHero.y[i] !== clouds.nebulaAvatar.y[i]) differs = true;
  }
  assert.ok(differs);
});

// ---------------------------------------------------------------- formatting rules

test("glyph metrics match the studio: JetBrains Mono cells, braille sub-cells, clamped sizes", () => {
  const ctx = fakeContext();
  const directional = measureLivingCell(ctx, 7, "directional");
  assert.ok(Math.abs(directional.cellW - 7 * 0.6 * 0.98) < 1e-9);
  assert.ok(Math.abs(directional.cellH - 7 * 1.12) < 1e-9);
  const braille = measureLivingCell(ctx, 6, "braille");
  assert.equal(braille.cellW, 4.5);
  assert.equal(braille.cellH, 8);
  const small = measureLivingCell(ctx, 3, "directional");
  assert.equal(small.glyphPx, 5);
  assert.ok(Math.abs(small.cellW - 3.6) < 1e-9);
  assert.ok(Math.abs(small.cellH - 5.6) < 1e-9);
  assert.equal(livingGlyphSize(30), 14);
  assert.equal(livingGlyphSize(7.5), 7.5);
});

test("persona parsing, auto glyph engine and mood mapping follow the studio", () => {
  const parsed: NebulaPersona[] = [parseLivingPersona("sparky"), parseLivingPersona("vesper"), parseLivingPersona("nebula"), parseLivingPersona("eye"), parseLivingPersona(undefined)];
  assert.deepEqual(parsed, ["sparky", "vesper", "nebula", "nebula", "nebula"]);
  assert.equal(autoLivingCharset("nebula", "stage"), "directional");
  assert.equal(autoLivingCharset("vesper", "stage"), "directional");
  assert.equal(autoLivingCharset("sparky", "stage"), "dense");
  assert.equal(autoLivingCharset("nebula", "companion"), "directional");
  assert.equal(autoLivingCharset("sparky", "companion"), "braille");
  assert.equal(autoLivingCharset("vesper", "companion"), "braille");
  for (const mood of NEBULA_MOODS) {
    const mapped = livingMoodFor(mood);
    assert.ok(LIVING_MOODS.some((spec) => spec.id === mapped), `${mood} maps to a studio mood`);
  }
  assert.equal(livingMoodFor(normalizeNebulaMood("thermal_alert")), "thermal_alert");
  assert.equal(livingMoodFor(normalizeNebulaMood("working")), "thinking");
  assert.equal(livingMoodFor(normalizeNebulaMood("done")), "idle");
  assert.equal(LIVING_MOODS.length, 11);
  assert.equal(new Set(LIVING_MOODS.map((m) => m.id)).size, 11);
  assert.equal(LIVING_FORMS.length, 3);
  assert.equal(STUDIO_MORPH_DURATION_MS, 2300);
  assert.equal(FLARE_LAP_SECONDS, 5);
});

// ---------------------------------------------------------------- rendering

test("the engine renders directional glyphs deterministically onto the canvas", () => {
  const a = render(makeEngine(), { settings: { charset: "directional", transparentBg: true }, frames: 3 });
  const b = render(makeEngine(), { settings: { charset: "directional", transparentBg: true }, frames: 3 });
  assert.ok(a.capture.texts.length > 40, "nebula should fill many cells");
  assert.equal(opSignature(a), opSignature(b), "same seed and timing should draw the same frame");
  const grid = gridFrom(a).join("\n");
  assert.ok(grid.replace(/\s/g, "").length > 30);
  for (const draw of a.capture.texts) {
    assert.equal([...draw.ch].length, 1);
    assert.ok(DIRECTIONAL_GLYPHS.has(draw.ch), `unexpected directional glyph ${JSON.stringify(draw.ch)}`);
  }
  assert.equal(a.lastStats.cols, a.cols);
  assert.equal(a.lastStats.rows, a.rows);
  assert.equal(a.lastStats.particles, 1400);
  assert.equal(a.lastStats.isMorphing, false);
  for (const draw of a.capture.texts) assert.match(draw.style, /^rgb\(\d+,\d+,\d+\)$/);
});

test("dense glyphs use the classic density ramp and braille uses 2x4 dot patterns", () => {
  const dense = render(makeEngine({ form: "sparky" }), { cols: 50, rows: 24, settings: { form: "sparky", charset: "dense", transparentBg: true } });
  assert.ok(dense.capture.texts.length > 20);
  for (const draw of dense.capture.texts) {
    assert.ok(LIVING_RAMP.includes(draw.ch), `dense glyph ${JSON.stringify(draw.ch)} should be on the ramp`);
    assert.equal(draw.ch.trim().length, 1);
  }
  const braille = render(makeEngine({ form: "vesper" }), { cols: 48, rows: 24, settings: { form: "vesper", charset: "braille", transparentBg: true } });
  assert.ok(braille.capture.texts.length > 20);
  for (const draw of braille.capture.texts) {
    const code = draw.ch.codePointAt(0) ?? 0;
    assert.ok(code >= 0x2801 && code <= 0x28ff, `braille glyph U+${code.toString(16)} out of range`);
  }
});

test("each form draws its own art, and the nebula eye and hero framings differ", () => {
  const grids = new Map<string, string>();
  for (const form of FORMS) {
    const framing: LivingFraming = form === "nebula" ? "hero" : "hero";
    const result = render(makeEngine({ form, framing }), { cols: 66, rows: 28, settings: { form, framing, charset: form === "sparky" ? "dense" : "directional" } });
    grids.set(form, gridFrom(result).join("\n"));
  }
  assert.notEqual(grids.get("nebula"), grids.get("sparky"));
  assert.notEqual(grids.get("nebula"), grids.get("vesper"));
  assert.notEqual(grids.get("sparky"), grids.get("vesper"));
  const hero = render(makeEngine({ form: "nebula", framing: "hero" }), { cols: 66, rows: 28, settings: { form: "nebula", framing: "hero" } });
  const avatar = render(makeEngine({ form: "nebula", framing: "avatar" }), { cols: 66, rows: 28, settings: { form: "nebula", framing: "avatar" } });
  assert.notEqual(gridFrom(hero).join("\n"), gridFrom(avatar).join("\n"));
  assert.notEqual(colourSum(hero), colourSum(avatar), "the eye framing uses its own palette");
});

test("frames animate over time and paused freezes the clock", () => {
  const moving = makeEngine();
  const first = render(moving, { settings: { transparentBg: true }, frames: 1 });
  const later = render(moving, { settings: { transparentBg: true }, frames: 1, dt: 0.04 });
  assert.notEqual(opSignature(first), opSignature(later));

  const frozen = makeEngine();
  const a = render(frozen, { settings: { transparentBg: true, paused: true }, frames: 1, dt: 0.03 });
  const b = render(frozen, { settings: { transparentBg: true, paused: true }, frames: 1, dt: 0.05 });
  assert.equal(opSignature(a), opSignature(b));
});

test("opaqueness and the hero background are opt-in: transparent clears, opaque paints stars", () => {
  const transparent = render(makeEngine(), { settings: { transparentBg: true } });
  assert.equal(transparent.capture.clears(), 1);
  assert.equal(transparent.capture.rects.filter((r) => r.w > 200).length, 0, "no full-canvas background rect");
  const opaque = render(makeEngine(), { settings: { transparentBg: false } });
  assert.equal(opaque.capture.clears(), 0);
  assert.ok(opaque.capture.rects.some((r) => r.style === "#04060c"), "paints the studio night background");
  assert.ok(opaque.capture.texts.some((t) => t.ch === "*" || t.ch === "+" || t.ch === "."), "paints twinkling background stars");
  const avatar = render(makeEngine({ framing: "avatar" }), { settings: { framing: "avatar", transparentBg: false } });
  assert.ok(avatar.capture.rects.some((r) => r.style === "#04060c"));
  assert.ok(opaque.capture.texts.length > transparent.capture.texts.length);
});

test("glow renders plasma rects behind lit glyphs", () => {
  const none = render(makeEngine(), { settings: { glowIntensity: 0, transparentBg: true } });
  const lit = render(makeEngine(), { settings: { glowIntensity: 0.85, transparentBg: true } });
  assert.equal(none.capture.rects.length, 0);
  assert.ok(lit.capture.rects.length > 10, "glow should paint soft rects");
  for (const rect of lit.capture.rects.slice(0, 20)) assert.match(rect.style, /^rgba\(\d+,\d+,\d+,\d\.\d\d\)$/);
});

test("moods recolour and re-energise the gas; sleeping is dimmer than idle and alert burns hot", () => {
  const idle = render(makeEngine(), { settings: { mood: "idle", transparentBg: true }, frames: 2 });
  const sleeping = render(makeEngine(), { settings: { mood: "sleeping", transparentBg: true }, frames: 2 });
  const alert = render(makeEngine(), { settings: { mood: "thermal_alert", transparentBg: true }, frames: 2 });
  const speak = render(makeEngine(), { settings: { mood: "speaking", transparentBg: true }, frames: 2 });
  assert.notEqual(opSignature(idle), opSignature(alert));
  assert.notEqual(opSignature(idle), opSignature(speak));
  assert.ok(sleeping.capture.texts.length < idle.capture.texts.length, "sleeping draws fewer glyphs");
  assert.ok(colourSum(sleeping) < colourSum(idle));
  assert.ok(alert.capture.texts.length > 0);
  // Every studio mood is renderable and distinct from idle.
  for (const spec of LIVING_MOODS) {
    if (spec.id === "idle") continue;
    const result = render(makeEngine(), { settings: { mood: spec.id as LivingMoodId, transparentBg: true }, frames: 1 });
    assert.ok(result.capture.texts.length > 0, `${spec.id} should draw glyphs`);
    assert.notEqual(opSignature(result), opSignature(render(makeEngine(), { settings: { mood: "idle", transparentBg: true }, frames: 1 })));
  }
});

test("morphing swirls to a new form over morphDuration and jumpTo snaps for reduced motion", () => {
  const engine = makeEngine({ form: "nebula", framing: "hero" });
  const settled = render(engine, { settings: { form: "nebula", transparentBg: true }, frames: 2 });
  assert.equal(settled.lastStats.isMorphing, false);
  engine.morphTo("vesper", "hero");
  const start = render(engine, { settings: { form: "vesper", framing: "hero", transparentBg: true }, frames: 1, dt: 0.02 });
  assert.equal(start.lastStats.isMorphing, true);
  assert.ok(start.lastStats.morphProgress > 0 && start.lastStats.morphProgress < 0.1);
  assert.notEqual(opSignature(start), opSignature(settled));
  // Step through the morph duration: progress climbs and settles near 2.3 s.
  let lastProgress = start.lastStats.morphProgress;
  let steps = 1;
  let stats = start.lastStats;
  while (stats.isMorphing && steps < 100) {
    const frame = render(engine, { settings: { form: "vesper", framing: "hero", transparentBg: true }, frames: 1, dt: 0.05 });
    stats = frame.lastStats;
    assert.ok(stats.morphProgress >= lastProgress - 1e-9);
    lastProgress = stats.morphProgress;
    steps++;
  }
  assert.equal(stats.isMorphing, false);
  assert.ok(steps > 20 && steps < 60, `morph should span ~2.3 s of 0.05 s steps, got ${steps}`);

  // Switching form through settings also morphs; jumpTo snaps instantly.
  const fine = makeEngine({ form: "nebula", framing: "hero" });
  render(fine, { settings: { form: "nebula", transparentBg: true } });
  const morphing = render(fine, { settings: { form: "sparky", transparentBg: true } });
  assert.equal(morphing.lastStats.isMorphing, true);
  fine.jumpTo("vesper", "hero");
  const snapped = render(fine, { settings: { form: "vesper", transparentBg: true } });
  assert.equal(snapped.lastStats.isMorphing, false);
  assert.equal(snapped.lastStats.morphProgress, 1);
});

test("the pointer field perturbs particles and click swirls, and world coordinates stay finite", () => {
  const still = render(makeEngine(), { settings: { transparentBg: true }, frames: 6, dt: 0.03 });
  const pushed = render(makeEngine(), {
    settings: { transparentBg: true },
    frames: 6,
    dt: 0.03,
    pointer: { active: true, wx: 0, wy: 0, vx: 0.2, vy: -0.1, down: false, strength: 1 },
  });
  const swirled = render(makeEngine(), {
    settings: { transparentBg: true },
    frames: 6,
    dt: 0.03,
    pointer: { active: true, wx: 0.1, wy: 0.05, vx: 0.2, vy: -0.1, down: true, strength: 1.45 },
  });
  assert.notEqual(opSignature(still), opSignature(pushed));
  assert.notEqual(opSignature(pushed), opSignature(swirled));

  const engine = makeEngine();
  render(engine, { cols: 60, rows: 30, settings: { transparentBg: true } });
  const rect = { left: 100, top: 50, width: 240, height: 180 };
  const settings = settingsFor({ charset: "directional", compact: true });
  const centre = engine.getWorldCoords(100 + 120, 50 + 90, rect, settings);
  assert.ok(Math.abs(centre.wx) < 0.2 && Math.abs(centre.wy) < 0.2, "canvas centre maps near world origin");
  const left = engine.getWorldCoords(100, 50 + 90, rect, settings);
  const right = engine.getWorldCoords(100 + 240, 50 + 90, rect, settings);
  assert.ok(Number.isFinite(left.wx) && Number.isFinite(right.wx));
  assert.ok(left.wx < 0 && right.wx > 0);
  const top = engine.getWorldCoords(100 + 120, 50, rect, settings);
  const bottom = engine.getWorldCoords(100 + 120, 50 + 180, rect, settings);
  assert.ok(top.wy < 0 && bottom.wy > 0);
});

test("compact framing and particle count changes are honoured", () => {
  const engine = makeEngine({ particles: 1400 });
  const normal = render(engine, { cols: 52, rows: 26, settings: { framing: "avatar", transparentBg: true } });
  const compact = render(engine, { cols: 52, rows: 26, settings: { framing: "avatar", compact: true, transparentBg: true } });
  assert.notEqual(opSignature(normal), opSignature(compact));
  const smaller = render(engine, { cols: 52, rows: 26, settings: { framing: "avatar", compact: true, transparentBg: true, particles: 1100 } });
  assert.equal(smaller.lastStats.particles, 1100);
  assert.notEqual(opSignature(compact), opSignature(smaller));
  const back = render(engine, { cols: 52, rows: 26, settings: { framing: "avatar", compact: true, transparentBg: true, particles: 1800 } });
  assert.equal(back.lastStats.particles, 1800);
});

test("reduced motion slows the clock without stopping the paint", () => {
  const normal = makeEngine();
  const reduced = makeEngine();
  const a1 = render(normal, { settings: { transparentBg: true }, frames: 1, dt: 0.04 });
  const a2 = render(normal, { settings: { transparentBg: true }, frames: 1, dt: 0.04 });
  const b1 = render(reduced, { settings: { transparentBg: true, reducedMotion: true }, frames: 1, dt: 0.04 });
  const b2 = render(reduced, { settings: { transparentBg: true, reducedMotion: true }, frames: 1, dt: 0.04 });
  assert.notEqual(opSignature(a1), opSignature(a2));
  assert.notEqual(opSignature(b1), opSignature(b2), "reduced motion still animates, just slower");
  assert.notEqual(opSignature(a2), opSignature(b2));
});
