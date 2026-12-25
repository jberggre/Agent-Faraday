// Living ASCII avatar engine, ported from the Faraday Living ASCII Studio.
//
// Three forms are built from seeded particle clouds: Nebula (an eye of gas,
// with a "hero" winged framing and an "avatar" eye framing), Sparky (a
// starlight buddy) and Vesper (a wise owl). Every frame is painted onto a 2D
// canvas with one of three glyph engines:
//   - dense:       a classic density ramp of printable ASCII glyphs
//   - directional: printable ASCII glyphs chosen from the local flow direction
//   - braille:     2x4-dot Unicode braille sub-cells for fine starlight
//
// The module has no DOM dependency: it only needs a CanvasRenderingContext2D
// (or anything with the same font/fillText/fillRect/measureText surface), so
// the same engine drives the web UI, the art preview and the tests.
//
// Original studio defaults: nebula framing "hero", directional glyphs, 4000
// particles, glyph size 7, plasma glow 45%, morph 2.3 s, 5 s CCW flare orbit.

import type { NebulaMood } from "./mood.ts";

export type NebulaPersona = "nebula" | "sparky" | "vesper";
export type LivingForm = NebulaPersona;
export type LivingFraming = "hero" | "avatar";
export type LivingCharset = "dense" | "directional" | "braille";
export type LivingWave = "none" | "sonar" | "vortex" | "matrix" | "voice" | "radar" | "bloom" | "alarm" | "laser";
export type LivingEyeMode = "open" | "sleepy" | "happy" | "alert";

export type LivingMoodId =
  | "idle"
  | "listening"
  | "thinking"
  | "coding"
  | "speaking"
  | "verifying"
  | "print_complete"
  | "sleeping"
  | "thermal_alert"
  | "focused"
  | "working";

export interface LivingMoodSpec {
  id: LivingMoodId;
  label: string;
  key: string;
  caption: string;
  accent: string;
  wave: LivingWave;
  breatheAmp: number;
  breatheFreq: number;
  spinRate: number;
  flareSpeed: number;
  flareGain: number;
  flareCount: number;
  brightness: number;
  warmthShift: number;
  crimsonShift: number;
  emeraldShift: number;
  violetShift: number;
  cyanBoost: number;
  twinkleAmp: number;
  jitterAmp: number;
  corePulse: number;
  speakPulse: number;
  burnSpeed: number;
  turbulence: number;
  eyeMode: LivingEyeMode;
}

export interface LivingSettings {
  form: LivingForm;
  /** Nebula framing: "hero" (wings) or "avatar" (eye). Ignored by Sparky/Vesper. */
  framing: LivingFraming;
  charset: LivingCharset;
  mood: LivingMoodId;
  particles: number;
  /** Monospace glyph size in CSS pixels (studio slider: 5..12). */
  glyphSize: number;
  /** Plasma glow behind glyphs, 0..1.2 (studio slider: 0..120%). */
  glowIntensity: number;
  /** Form morph duration in seconds. */
  morphDuration: number;
  paused?: boolean;
  /** Compact world scale (0.84) for small surfaces. */
  compact?: boolean;
  transparentBg?: boolean;
  reducedMotion?: boolean;
}

export interface LivingPointer {
  active: boolean;
  wx: number;
  wy: number;
  vx: number;
  vy: number;
  down: boolean;
  strength: number;
}

export interface LivingRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface LivingStats {
  cols: number;
  rows: number;
  particles: number;
  morphProgress: number;
  isMorphing: boolean;
}

/** The classic density ramp, indexed by summed particle density. */
export const LIVING_RAMP = " .'`^,:;Il!i><~+_?1tcunxrzjXYJCQ0OZmwpqdbkhao*#MW&8%B@$";
/** The flare orbit takes five seconds per lap (counterclockwise). */
export const FLARE_LAP_SECONDS = 5;
export const MORPH_DURATION_MS = 2300;

export const LIVING_DEFAULTS: LivingSettings = {
  form: "nebula",
  framing: "hero",
  charset: "directional",
  mood: "idle",
  particles: 4000,
  glyphSize: 7,
  glowIntensity: 0.45,
  morphDuration: 2.3,
  paused: false,
  compact: false,
  transparentBg: false,
  reducedMotion: false,
};

export const LIVING_FORMS: ReadonlyArray<{ id: LivingForm; label: string; subtitle: string }> = [
  { id: "nebula", label: "Nebula", subtitle: "God's Eye Helix" },
  { id: "sparky", label: "Sparky", subtitle: "Starlight Companion" },
  { id: "vesper", label: "Vesper", subtitle: "Wise Owl" },
];

export const LIVING_MOODS: ReadonlyArray<LivingMoodSpec> = [
  { id: "idle", label: "Idle", key: "i", caption: "Calm burning corona · 5s flare orbit", accent: "#38bdf8", wave: "none", breatheAmp: 0.018, breatheFreq: 1.25, spinRate: 0.045, flareSpeed: 1, flareGain: 1.15, flareCount: 1, brightness: 1.02, warmthShift: 0, crimsonShift: 0, emeraldShift: 0, violetShift: 0, cyanBoost: 0, twinkleAmp: 0.16, jitterAmp: 0, corePulse: 0.18, speakPulse: 0, burnSpeed: 1, turbulence: 0.011, eyeMode: "open" },
  { id: "listening", label: "Listening", key: "l", caption: "Aqua sonar ripples · attentive cyan glow", accent: "#22d3ee", wave: "sonar", breatheAmp: 0.036, breatheFreq: 2.3, spinRate: 0.06, flareSpeed: 1.4, flareGain: 1.35, flareCount: 1, brightness: 1.16, warmthShift: -0.72, crimsonShift: 0, emeraldShift: 0.18, violetShift: 0, cyanBoost: 0.85, twinkleAmp: 0.25, jitterAmp: 0, corePulse: 0.45, speakPulse: 0.15, burnSpeed: 1.25, turbulence: 0.012, eyeMode: "open" },
  { id: "thinking", label: "Thinking", key: "t", caption: "Violet orbital swirl · dual rotating flares", accent: "#a78bfa", wave: "vortex", breatheAmp: 0.03, breatheFreq: 2, spinRate: 0.46, flareSpeed: 2.4, flareGain: 1.65, flareCount: 2, brightness: 1.12, warmthShift: -0.35, crimsonShift: 0, emeraldShift: 0, violetShift: 0.82, cyanBoost: 0.42, twinkleAmp: 0.34, jitterAmp: 0.002, corePulse: 0.42, speakPulse: 0, burnSpeed: 1.85, turbulence: 0.028, eyeMode: "open" },
  { id: "coding", label: "Coding", key: "c", caption: "Emerald-cyan cadence · crisp scanlines", accent: "#34d399", wave: "matrix", breatheAmp: 0.012, breatheFreq: 3.4, spinRate: 0.12, flareSpeed: 2, flareGain: 1.35, flareCount: 2, brightness: 1.18, warmthShift: -0.58, crimsonShift: 0, emeraldShift: 0.78, violetShift: 0, cyanBoost: 0.65, twinkleAmp: 0.36, jitterAmp: 0.001, corePulse: 0.32, speakPulse: 0, burnSpeed: 1.45, turbulence: 0.015, eyeMode: "open" },
  { id: "speaking", label: "Speaking", key: "s", caption: "Golden voice wave · rhythmic core pulse", accent: "#fbbf24", wave: "voice", breatheAmp: 0.052, breatheFreq: 5.4, spinRate: 0.09, flareSpeed: 1.65, flareGain: 1.75, flareCount: 2, brightness: 1.24, warmthShift: 0.48, crimsonShift: 0, emeraldShift: 0, violetShift: 0, cyanBoost: 0, twinkleAmp: 0.24, jitterAmp: 0.002, corePulse: 0.65, speakPulse: 1, burnSpeed: 1.7, turbulence: 0.018, eyeMode: "happy" },
  { id: "verifying", label: "Verifying", key: "v", caption: "Teal radar sweep · boundary inspection", accent: "#2dd4bf", wave: "radar", breatheAmp: 0.008, breatheFreq: 1.5, spinRate: 0.025, flareSpeed: 0.9, flareGain: 1.9, flareCount: 1, brightness: 1.12, warmthShift: -0.68, crimsonShift: 0, emeraldShift: 0.52, violetShift: 0, cyanBoost: 0.72, twinkleAmp: 0.14, jitterAmp: 0, corePulse: 0.24, speakPulse: 0, burnSpeed: 0.75, turbulence: 0.004, eyeMode: "open" },
  { id: "print_complete", label: "Print complete", key: "p", caption: "Golden starburst · warm celebratory bloom", accent: "#fde047", wave: "bloom", breatheAmp: 0.06, breatheFreq: 2.8, spinRate: 0.22, flareSpeed: 2.2, flareGain: 2.2, flareCount: 3, brightness: 1.38, warmthShift: 0.74, crimsonShift: 0, emeraldShift: 0, violetShift: 0, cyanBoost: 0.2, twinkleAmp: 0.52, jitterAmp: 0, corePulse: 0.8, speakPulse: 0.45, burnSpeed: 2, turbulence: 0.022, eyeMode: "happy" },
  { id: "sleeping", label: "Sleeping", key: "z", caption: "Deep indigo lullaby · quiet low power", accent: "#818cf8", wave: "none", breatheAmp: 0.022, breatheFreq: 0.42, spinRate: 0.008, flareSpeed: 0.22, flareGain: 0.28, flareCount: 1, brightness: 0.36, warmthShift: -0.62, crimsonShift: 0, emeraldShift: 0, violetShift: 0.65, cyanBoost: -0.25, twinkleAmp: 0.08, jitterAmp: 0, corePulse: 0.06, speakPulse: 0, burnSpeed: 0.28, turbulence: 0.003, eyeMode: "sleepy" },
  { id: "thermal_alert", label: "Thermal alert", key: "a", caption: "Crimson ember surge · triple flare warning", accent: "#ef4444", wave: "alarm", breatheAmp: 0.056, breatheFreq: 7.4, spinRate: 0.55, flareSpeed: 3.6, flareGain: 2.5, flareCount: 3, brightness: 1.42, warmthShift: 1, crimsonShift: 0.92, emeraldShift: 0, violetShift: 0, cyanBoost: -0.8, twinkleAmp: 0.48, jitterAmp: 0.015, corePulse: 0.85, speakPulse: 0.3, burnSpeed: 3.2, turbulence: 0.045, eyeMode: "alert" },
  { id: "focused", label: "Focused", key: "f", caption: "Laser alignment · razor cross-beam lock", accent: "#38bdf8", wave: "laser", breatheAmp: 0.004, breatheFreq: 0.9, spinRate: 0.012, flareSpeed: 1.1, flareGain: 1.25, flareCount: 1, brightness: 1.15, warmthShift: -0.42, crimsonShift: 0, emeraldShift: 0, violetShift: 0, cyanBoost: 0.55, twinkleAmp: 0.06, jitterAmp: 0, corePulse: 0.48, speakPulse: 0, burnSpeed: 0.9, turbulence: 0.002, eyeMode: "open" },
  { id: "working", label: "Working", key: "w", caption: "Twin flame drive · active high energy", accent: "#f59e0b", wave: "vortex", breatheAmp: 0.032, breatheFreq: 2.9, spinRate: 0.28, flareSpeed: 2.1, flareGain: 1.75, flareCount: 2, brightness: 1.22, warmthShift: 0.42, crimsonShift: 0, emeraldShift: 0, violetShift: 0, cyanBoost: 0.22, twinkleAmp: 0.32, jitterAmp: 0.003, corePulse: 0.44, speakPulse: 0.12, burnSpeed: 2.35, turbulence: 0.024, eyeMode: "open" },
];

const MOOD_BY_ID: Record<LivingMoodId, LivingMoodSpec> = LIVING_MOODS.reduce(
  (acc, mood) => {
    acc[mood.id] = mood;
    return acc;
  },
  {} as Record<LivingMoodId, LivingMoodSpec>,
);

/** Maps the app's mood vocabulary onto the studio's eleven mood states. */
const APP_MOOD_TO_LIVING: Record<NebulaMood, LivingMoodId> = {
  idle: "idle",
  listening: "listening",
  thinking: "thinking",
  coding: "coding",
  speaking: "speaking",
  verifying: "verifying",
  sleeping: "sleeping",
  alert: "thermal_alert",
};

export function livingMoodFor(mood: NebulaMood): LivingMoodId {
  return APP_MOOD_TO_LIVING[mood] ?? "idle";
}

/** The studio's automatic glyph engine choice for a form and view. */
export function autoLivingCharset(form: LivingForm, view: "stage" | "companion"): LivingCharset {
  if (view === "companion") return form === "nebula" ? "directional" : "braille";
  return form === "nebula" || form === "vesper" ? "directional" : "dense";
}

export function parseLivingPersona(value: string | undefined | null): NebulaPersona {
  return value === "sparky" || value === "vesper" ? value : "nebula";
}

// ------------------------------------------------------------------ palette

type PaletteStop = readonly [number, number, number, number];

/** Hero/Sparky/Vesper palette: blue -> magenta rind -> teal -> ember ring -> gold -> white. */
const PALETTE_LIVING: readonly PaletteStop[] = [
  [0, 10, 28, 92],
  [0.09, 22, 66, 170],
  [0.17, 48, 120, 220],
  [0.24, 98, 86, 152],
  [0.255, 96, 68, 56],
  [0.265, 18, 56, 134],
  [0.36, 42, 134, 224],
  [0.45, 122, 204, 248],
  [0.52, 206, 236, 255],
  [0.56, 168, 60, 18],
  [0.66, 232, 110, 26],
  [0.76, 252, 162, 46],
  [0.84, 255, 220, 112],
  [0.88, 208, 238, 255],
  [0.95, 250, 249, 255],
  [1, 255, 250, 228],
];

/** Avatar eye palette: deep blue-violet rim, teal iris, ember ring, gold-white core. */
const PALETTE_EYE: readonly PaletteStop[] = [
  [0, 14, 34, 112],
  [0.1, 42, 74, 168],
  [0.19, 116, 82, 168],
  [0.25, 192, 94, 102],
  [0.26, 16, 62, 118],
  [0.37, 42, 162, 210],
  [0.48, 148, 228, 246],
  [0.56, 190, 74, 34],
  [0.69, 244, 122, 34],
  [0.8, 255, 192, 72],
  [0.84, 255, 232, 148],
  [0.88, 202, 240, 255],
  [1, 255, 250, 234],
];

function buildPalette(stops: readonly PaletteStop[]): Float32Array {
  const table = new Float32Array(256 * 3);
  const last = stops[stops.length - 1];
  for (let i = 0; i < 256; i++) {
    const t = i / 255;
    let r = last[1];
    let g = last[2];
    let b = last[3];
    for (let s = 0; s < stops.length - 1; s++) {
      const a = stops[s];
      const c = stops[s + 1];
      if (t <= c[0]) {
        const span = c[0] - a[0];
        const k = span <= 0 ? 0 : (t - a[0]) / span;
        r = a[1] + (c[1] - a[1]) * k;
        g = a[2] + (c[2] - a[2]) * k;
        b = a[3] + (c[3] - a[3]) * k;
        break;
      }
    }
    table[i * 3] = r;
    table[i * 3 + 1] = g;
    table[i * 3 + 2] = b;
  }
  return table;
}

const PALETTE_LIVING_LUT = buildPalette(PALETTE_LIVING);
const PALETTE_EYE_LUT = buildPalette(PALETTE_EYE);

// ------------------------------------------------------------------ seeded random

class SeededRandom {
  private state: number;

  constructor(seed: number) {
    this.state = seed >>> 0;
  }

  next(): number {
    this.state = (this.state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(this.state ^ (this.state >>> 15), 1 | this.state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  uniform(low: number, high: number): number {
    return low + (high - low) * this.next();
  }

  triangular(low: number, high: number, mode: number): number {
    const u = this.next();
    return u < (mode - low) / (high - low)
      ? low + Math.sqrt(u * (high - low) * (mode - low))
      : high - Math.sqrt((1 - u) * (high - low) * (high - mode));
  }

  gauss(mean = 0, sd = 1): number {
    let a = 0;
    let b = 0;
    while (a === 0) a = this.next();
    while (b === 0) b = this.next();
    return mean + Math.sqrt(-2 * Math.log(a)) * Math.cos(Math.PI * 2 * b) * sd;
  }
}

interface SeededParticle {
  x: number;
  y: number;
  role: number;
  energy: number;
  isStar: number;
  feature: number;
}

interface ParticleCounts {
  blue: number;
  orange: number;
  cyan: number;
  stars: number;
  total: number;
}

export interface FormCloud {
  count: number;
  counts: ParticleCounts;
  x: Float32Array;
  y: Float32Array;
  role: Float32Array;
  energy: Float32Array;
  /** 0 = blue gas, 1 = orange gas, 2 = cyan gas, 3 = stars. */
  band: Uint8Array;
  isStar: Uint8Array;
  /** 0 = body, 1 = facial features (eyes, beak), 2 = mouth/star, 3 = core, 4 = ambient haze, 5 = ring dust. */
  feature: Uint8Array;
}

export interface LivingCloudSet {
  nebulaHero: FormCloud;
  nebulaAvatar: FormCloud;
  sparky: FormCloud;
  vesper: FormCloud;
  delays: Float32Array;
}

function sortByAngle(particles: SeededParticle[]): SeededParticle[] {
  return particles.sort((a, b) => {
    const aa = Math.atan2(a.y, a.x);
    const ab = Math.atan2(b.y, b.x);
    if (aa === ab) return a.x * a.x + a.y * a.y - (b.x * b.x + b.y * b.y);
    return aa - ab;
  });
}

function packCloud(
  counts: ParticleCounts,
  blue: SeededParticle[],
  orange: SeededParticle[],
  cyan: SeededParticle[],
  stars: SeededParticle[],
): FormCloud {
  const bands = [sortByAngle(blue), sortByAngle(orange), sortByAngle(cyan), sortByAngle(stars)];
  const total = bands.reduce((sum, list) => sum + list.length, 0);
  const x = new Float32Array(total);
  const y = new Float32Array(total);
  const role = new Float32Array(total);
  const energy = new Float32Array(total);
  const band = new Uint8Array(total);
  const isStar = new Uint8Array(total);
  const feature = new Uint8Array(total);
  let cursor = 0;
  for (let b = 0; b < 4; b++) {
    const list = bands[b];
    for (let i = 0; i < list.length; i++) {
      const p = list[i];
      x[cursor] = p.x;
      y[cursor] = p.y;
      role[cursor] = p.role;
      energy[cursor] = p.energy;
      band[cursor] = b;
      isStar[cursor] = p.isStar;
      feature[cursor] = p.feature;
      cursor++;
    }
  }
  return { count: total, counts, x, y, role, energy, band, isStar, feature };
}

function rotate(x: number, y: number, angle: number): [number, number] {
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  return [x * c - y * s, x * s + y * c];
}

/** Wavy ring radius modulation shared by the nebula cloud builders. */
function ringWave(angle: number, phase: number): number {
  return (
    0.036 * Math.sin(angle * 7 + phase) +
    0.025 * Math.cos(angle * 13 - phase * 0.7) +
    0.018 * Math.sin(angle * 23 + phase * 1.3) +
    0.012 * Math.cos(angle * 37 + phase * 0.4)
  );
}

/** Nebula "hero" framing: a winged eye of gas with a star core and sparkle rays. */
function buildNebulaHeroCloud(counts: ParticleCounts, seed: number): FormCloud {
  const rng = new SeededRandom(seed + 101);
  const blue: SeededParticle[] = [];
  const orange: SeededParticle[] = [];
  const cyan: SeededParticle[] = [];
  const stars: SeededParticle[] = [];
  const tilt = -0.18;
  const rx = 1.24;
  const ry = 0.9;

  const wingCount = Math.round(counts.blue * 0.56);
  for (let i = 0; i < wingCount; i++) {
    const side = i % 2 === 0 ? -1 : 1;
    const kind = i % 3;
    const jitter = rng.next();
    const angle = rng.gauss(0, kind === 0 ? 46 / 100 : 0.78);
    const radius = kind === 0 ? rng.triangular(0.8, 1.88, 1.22) : rng.triangular(0.72, 1.72, 1.05);
    const curl = Math.sin(radius * 5.2 + side * 0.8 + angle * 2.5) * 0.14;
    const ripple = Math.cos(angle * 9 + radius * 4.5) * 0.08;
    const px = side * (Math.cos(angle) * radius + ripple * 0.4);
    const py = Math.sin(angle) * radius * 0.68 + curl + side * -0.05;
    const shimmer = Math.abs(Math.sin(radius * 6.5 + angle * 3.1));
    const role = shimmer > 0.72 ? rng.uniform(0.11, 0.21) : rng.uniform(0, 0.12);
    const fade = Math.max(0.24, 1.05 - Math.max(0, radius - 0.95) * 0.62);
    blue.push({ x: px, y: py, role, energy: (0.48 + shimmer * 0.55) * fade * (0.72 + jitter * 0.42), isStar: 0, feature: 4 });
  }

  const irisCount = Math.round(counts.blue * 0.34);
  for (let i = 0; i < irisCount; i++) {
    const k = i % 72;
    const baseAngle = (k / 72) * Math.PI * 2;
    const rim = 0.26 + 0.3 * Math.abs(Math.sin(k * 2.3 + seed * 0.5));
    const r = rng.next() ** 0.82;
    const angle = baseAngle + rng.gauss(0, 0.032);
    const radius = 0.68 + r * rim;
    const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
    const role = r < 0.22 ? rng.uniform(0.17, 0.24) : rng.uniform(0.02, 0.16);
    blue.push({ x: px, y: py, role, energy: (0.94 - r * 0.48) * rng.uniform(0.7, 1.15), isStar: 0, feature: 0 });
  }

  const hazeCount = counts.blue - wingCount - irisCount;
  for (let i = 0; i < hazeCount; i++) {
    if (i < hazeCount * 0.72) {
      const angle = rng.uniform(0, Math.PI * 2);
      const radius = rng.triangular(0.05, 0.65, 0.32);
      blue.push({ x: -1.58 + Math.cos(angle) * radius * 1.15, y: 0.48 + Math.sin(angle) * radius * 0.72, role: rng.uniform(0.245, 0.258), energy: rng.uniform(0.26, 0.58), isStar: 0, feature: 4 });
    } else {
      blue.push({ x: rng.uniform(1.18, 1.95), y: rng.uniform(-0.88, -0.18), role: rng.uniform(0.245, 0.258), energy: rng.uniform(0.22, 0.46), isStar: 0, feature: 4 });
    }
  }

  const innerRing = Math.round(counts.orange * 0.3);
  for (let i = 0; i < innerRing; i++) {
    const angle = (i / Math.max(1, innerRing)) * Math.PI * 2 + rng.gauss(0, 0.024);
    const wave = ringWave(angle, 1.4);
    const radius = rng.triangular(0.41, 0.56, 0.48) + wave * 0.8;
    const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
    const hot = angle > 0.35 && angle < 1.2 ? 0.06 : 0;
    orange.push({ x: px, y: py, role: Math.min(0.84, rng.uniform(0.56, 0.73) + hot), energy: rng.uniform(0.82, 1.28), isStar: 0, feature: 0 });
  }

  const outerRing = Math.round(counts.orange * 0.42);
  for (let i = 0; i < outerRing; i++) {
    const angle = (i / Math.max(1, outerRing)) * Math.PI * 2 + rng.gauss(0, 0.02);
    const wave = ringWave(angle, 2.7);
    const flame = Math.abs(Math.sin(angle * 6 + 0.5)) ** 2.2 * 0.055;
    const radius = rng.triangular(0.55, 0.74, 0.635) + wave + flame;
    const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
    const flareA = Math.exp(-((((angle - 0.78 + Math.PI) % (Math.PI * 2)) - Math.PI) ** 2) / 0.45);
    const flareB = Math.exp(-((((angle + 2.35 + Math.PI) % (Math.PI * 2)) - Math.PI) ** 2) / 0.65);
    const boost = Math.max(flareA, flareB * 0.75);
    orange.push({ x: px, y: py, role: Math.min(0.84, rng.uniform(0.62, 0.79) + boost * 0.08), energy: rng.uniform(0.92, 1.38) * (1 + boost * 0.45), isStar: 0, feature: 0 });
  }

  const dustRing = counts.orange - innerRing - outerRing;
  for (let i = 0; i < dustRing; i++) {
    const k = i % 44;
    const baseAngle = (k / 44) * Math.PI * 2;
    const r = rng.next() ** 0.85;
    const angle = baseAngle + rng.gauss(0, 0.036) + r * 0.065 * Math.sin(k * 3.1);
    const radius = 0.66 + r * (0.18 + 0.2 * Math.abs(Math.sin(k * 1.9)));
    const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
    orange.push({ x: px, y: py, role: rng.uniform(0.56, 0.78), energy: (0.94 - r * 0.45) * rng.uniform(0.8, 1.3), isStar: 0, feature: 5 });
  }

  const discCount = Math.round(counts.cyan * 0.62);
  for (let i = 0; i < discCount; i++) {
    const angle = ((i % 64) / 64) * Math.PI * 2 + rng.gauss(0, 0.02);
    const r = rng.next();
    const radius = 0.11 + r * 0.34;
    const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
    const role = r < 0.25 ? rng.uniform(0.265, 0.34) : rng.uniform(0.36, 0.515);
    const gain = r > 0.55 ? 1.15 : 0.78;
    cyan.push({ x: px, y: py, role, energy: rng.uniform(0.55, 1.12) * gain, isStar: 0, feature: 0 });
  }

  const rimCount = counts.cyan - discCount;
  for (let i = 0; i < rimCount; i++) {
    const angle = (i / Math.max(1, rimCount)) * Math.PI * 2 + rng.gauss(0, 0.025);
    const radius = rng.triangular(0.31, 0.46, 0.39) + ringWave(angle, 0.7) * 0.4;
    const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
    cyan.push({ x: px, y: py, role: rng.uniform(0.34, 0.52), energy: rng.uniform(0.84, 1.3), isStar: 0, feature: 0 });
  }

  const coreStars = Math.max(24, Math.round(counts.stars * 0.12));
  for (let i = 0; i < coreStars; i++) {
    const angle = rng.uniform(0, Math.PI * 2);
    const radius = rng.triangular(0, 0.068, 0.015);
    stars.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.95, 1), energy: 1.9 - radius * 7.5, isStar: 1, feature: 3 });
  }

  const rayTotal = Math.max(60, Math.round(counts.stars * 0.24));
  const axes: ReadonlyArray<readonly [number, number, number]> = [
    [1, 0, 0.58],
    [-1, 0, 0.58],
    [0, 1, 0.44],
    [0, -1, 0.44],
  ];
  const perRay = Math.floor(rayTotal / 4);
  let raysPlaced = 0;
  for (const [ax, ay, length] of axes) {
    for (let i = 1; i <= perRay; i++) {
      const k = i / perRay;
      const d = 0.03 + k ** 1.08 * length;
      stars.push({ x: ax * d, y: ay * d, role: k < 0.3 ? 0.98 : 0.92 - k * 0.04, energy: 1.65 - k * 0.85, isStar: 1, feature: 3 });
      raysPlaced++;
    }
  }

  const fieldStars = counts.stars - coreStars - raysPlaced;
  for (let i = 0; i < fieldStars; i++) {
    if (i < fieldStars * 0.36) {
      const angle = rng.uniform(0, Math.PI * 2);
      const radius = rng.triangular(0.24, 0.56, 0.37);
      const [px, py] = rotate(Math.cos(angle) * radius * rx, Math.sin(angle) * radius * ry, tilt);
      stars.push({ x: px, y: py, role: rng.next() > 0.45 ? rng.uniform(0.88, 0.99) : rng.uniform(0.8, 0.86), energy: rng.uniform(0.75, 1.38), isStar: 1, feature: 0 });
    } else {
      stars.push({ x: rng.uniform(-1.98, 1.98), y: rng.uniform(-1.05, 1.05), role: rng.next() > 0.25 ? rng.uniform(0.88, 0.98) : rng.uniform(0.76, 0.84), energy: rng.uniform(0.45, 1.32), isStar: 1, feature: 4 });
    }
  }

  return packCloud(counts, blue, orange, cyan, stars);
}

/** Nebula "avatar" framing: a clean eye nebula (violet rim, teal iris, ember ring, star core). */
function buildNebulaAvatarCloud(counts: ParticleCounts, seed: number): FormCloud {
  const rng = new SeededRandom(seed + 211);
  const blue: SeededParticle[] = [];
  const orange: SeededParticle[] = [];
  const cyan: SeededParticle[] = [];
  const stars: SeededParticle[] = [];

  for (let i = 0; i < counts.blue; i++) {
    const k = i % 84;
    const baseAngle = (k / 84) * Math.PI * 2;
    const rim = 0.2 + 0.14 * Math.abs(Math.sin(k * 3.1 + seed * 0.3));
    const r = rng.next() ** 0.88;
    const angle = baseAngle + rng.gauss(0, 0.018);
    const radius = 0.67 + r * rim;
    const role = r < 0.24 ? rng.uniform(0.21, 0.25) : r < 0.58 ? rng.uniform(0.11, 0.2) : rng.uniform(0, 0.1);
    blue.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role, energy: (1.02 - r * 0.56) * rng.uniform(0.76, 1.18), isStar: 0, feature: 0 });
  }

  const innerRing = Math.round(counts.orange * 0.38);
  for (let i = 0; i < innerRing; i++) {
    const angle = (i / Math.max(1, innerRing)) * Math.PI * 2 + rng.gauss(0, 0.016);
    const wobble = 0.014 * Math.sin(angle * 21) + 0.008 * Math.cos(angle * 37);
    const radius = rng.triangular(0.42, 0.54, 0.48) + wobble;
    orange.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.56, 0.68), energy: rng.uniform(0.84, 1.18), isStar: 0, feature: 0 });
  }

  const midRing = Math.round(counts.orange * 0.44);
  for (let i = 0; i < midRing; i++) {
    const angle = (i / Math.max(1, midRing)) * Math.PI * 2 + rng.gauss(0, 0.014);
    const wobble = 0.016 * Math.sin(angle * 26 + 0.8) + 0.01 * Math.cos(angle * 43);
    const radius = rng.triangular(0.58, 0.7, 0.638) + wobble;
    orange.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.69, 0.83), energy: rng.uniform(0.98, 1.38), isStar: 0, feature: 0 });
  }

  for (let i = innerRing + midRing; i < counts.orange; i++) {
    const angle = rng.uniform(0, Math.PI * 2);
    const t = rng.next();
    const radius = 0.66 + t * 0.18;
    orange.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.6, 0.8), energy: (0.9 - t * 0.42) * rng.uniform(0.8, 1.25), isStar: 0, feature: 5 });
  }

  const irisCount = Math.round(counts.cyan * 0.52);
  for (let i = 0; i < irisCount; i++) {
    const angle = ((i % 54) / 54) * Math.PI * 2 + rng.gauss(0, 0.02);
    const r = rng.next();
    const radius = 0.14 + r * 0.24;
    cyan.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: r < 0.35 ? rng.uniform(0.26, 0.34) : rng.uniform(0.35, 0.48), energy: (0.48 + r * 0.62) * rng.uniform(0.8, 1.16), isStar: 0, feature: 0 });
  }

  for (let i = irisCount; i < counts.cyan; i++) {
    const angle = ((i - irisCount) / Math.max(1, counts.cyan - irisCount)) * Math.PI * 2 + rng.gauss(0, 0.016);
    const radius = rng.triangular(0.32, 0.4, 0.365) + 0.008 * Math.sin(angle * 32);
    cyan.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.35, 0.49), energy: rng.uniform(0.88, 1.28), isStar: 0, feature: 0 });
  }

  const coreStars = Math.max(20, Math.round(counts.stars * 0.26));
  for (let i = 0; i < coreStars; i++) {
    const angle = rng.uniform(0, Math.PI * 2);
    const radius = rng.triangular(0, 0.056, 0.012);
    stars.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.92, 1), energy: 1.85 - radius * 9, isStar: 1, feature: 3 });
  }

  for (let i = coreStars; i < counts.stars; i++) {
    const angle = rng.uniform(0, Math.PI * 2);
    const radius = i % 3 === 0 ? rng.uniform(0.58, 0.68) : rng.uniform(0.28, 0.96);
    stars.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, role: rng.uniform(0.88, 0.99), energy: rng.uniform(0.45, 1.15), isStar: 1, feature: 0 });
  }

  return packCloud(counts, blue, orange, cyan, stars);
}

/** Sparky: a floating starlight buddy with two bright eyes, brows, a smile, arms and a cloud base. */
function buildSparkyCloud(counts: ParticleCounts, seed: number): FormCloud {
  const rng = new SeededRandom(seed + 313);
  const blue: SeededParticle[] = [];
  const orange: SeededParticle[] = [];
  const cyan: SeededParticle[] = [];
  const stars: SeededParticle[] = [];

  const bodyCount = Math.round(counts.blue * 0.44);
  for (let i = 0; i < bodyCount; i++) {
    const angle = rng.uniform(0, Math.PI * 2);
    const r = Math.sqrt(rng.next());
    const px = Math.cos(angle) * r * 0.56;
    const sy = Math.sin(angle);
    const stretch = sy < 0 ? 0.24 : 0.44;
    const py = 0.52 + sy * r * stretch;
    const role = rng.uniform(0.03, 0.19);
    const energy = (0.48 + r * 0.58) * rng.uniform(0.62, 1.05);
    blue.push({ x: px, y: py, role, energy, isStar: 0, feature: 0 });
  }

  const armCount = Math.round(counts.blue * 0.24);
  for (const side of [-1, 1]) {
    const perSide = Math.floor(armCount / 2);
    for (let i = 0; i < perSide; i++) {
      const k = i / Math.max(1, perSide - 1);
      const px = side * (0.46 + k * 0.34);
      const py = 0.42 + k ** 1.35 * 0.36 + rng.gauss(0, 0.015);
      blue.push({ x: px, y: py, role: rng.uniform(0.08, 0.22), energy: (0.85 - k * 0.48) * rng.uniform(0.75, 1.15), isStar: 0, feature: 0 });
    }
  }

  const cloudCount = counts.blue - bodyCount - Math.floor(armCount / 2) * 2;
  for (let i = 0; i < cloudCount; i++) {
    if (i < cloudCount * 0.62) {
      const angle = (i / Math.max(1, Math.round(cloudCount * 0.62))) * Math.PI * 2;
      const radius = rng.triangular(0.56, 0.69, 0.61);
      blue.push({ x: Math.cos(angle) * radius * 1.12, y: -0.14 + Math.sin(angle) * radius * 0.9, role: rng.uniform(0.02, 0.17), energy: rng.uniform(0.32, 0.68), isStar: 0, feature: 4 });
    } else {
      const angle = rng.uniform(0, Math.PI * 2);
      const radius = rng.uniform(0.74, 1.36);
      blue.push({ x: Math.cos(angle) * radius * 1.18, y: Math.sin(angle) * radius * 0.85, role: rng.uniform(0, 0.12), energy: rng.uniform(0.18, 0.42), isStar: 0, feature: 4 });
    }
  }

  const headCount = Math.round(counts.cyan * 0.56);
  for (let i = 0; i < headCount; i++) {
    const angle = (i / Math.max(1, headCount)) * Math.PI * 2;
    const jitter = rng.gauss(0, 0.012);
    const rx = 0.44 + jitter;
    const ry = 0.32 + jitter * 0.8;
    cyan.push({ x: Math.cos(angle) * rx, y: -0.14 + Math.sin(angle) * ry, role: rng.uniform(0.38, 0.52), energy: rng.uniform(0.95, 1.32), isStar: 0, feature: 0 });
  }

  const ringCount = Math.round(counts.cyan * 0.24);
  for (let i = 0; i < ringCount; i++) {
    const angle = (i / Math.max(1, ringCount)) * Math.PI * 2;
    const px = Math.cos(angle) * (0.495 + rng.gauss(0, 0.01));
    const py = -0.14 + Math.sin(angle) * (0.375 + rng.gauss(0, 0.01));
    cyan.push({ x: px, y: py, role: rng.uniform(0.28, 0.42), energy: rng.uniform(0.55, 0.88), isStar: 0, feature: 0 });
  }

  const smileCount = counts.cyan - headCount - ringCount;
  for (let i = 0; i < smileCount; i++) {
    const t = (i / Math.max(1, smileCount - 1)) * 2 - 1;
    cyan.push({ x: t * 0.5, y: 0.315 + t ** 2 * 0.14 + rng.gauss(0, 0.01), role: rng.uniform(0.34, 0.5), energy: (1 - Math.abs(t) * 0.45) * rng.uniform(0.75, 1.12), isStar: 0, feature: 0 });
  }

  const eyeCount = Math.round(counts.orange * 0.38);
  const perEye = Math.floor(eyeCount / 2);
  for (const side of [-1, 1]) {
    for (let i = 0; i < perEye; i++) {
      const ux = rng.uniform(-1, 1);
      const uy = rng.uniform(-1, 1);
      const d = ux * ux + uy * uy;
      if (d > 1) {
        const inv = 1 / Math.sqrt(d);
        orange.push({ x: side * 0.165 + ux * inv * 0.062, y: -0.14 + uy * inv * 0.095, role: rng.uniform(0.68, 0.82), energy: 1.24, isStar: 0, feature: 1 });
      } else {
        orange.push({ x: side * 0.165 + ux * 0.062, y: -0.14 + uy * 0.095, role: rng.uniform(0.72, 0.84), energy: 1.38 - d * 0.35, isStar: 0, feature: 1 });
      }
    }
  }

  const mouthCount = Math.round(counts.orange * 0.28);
  for (let i = 0; i < mouthCount; i++) {
    const angle = (i / Math.max(1, mouthCount)) * Math.PI * 2 + rng.gauss(0, 0.03);
    const radius = rng.triangular(0.088, 0.128, 0.106);
    orange.push({ x: Math.cos(angle) * radius, y: 0.54 + Math.sin(angle) * radius, role: rng.uniform(0.66, 0.84), energy: 1.28, isStar: 0, feature: 2 });
  }

  const browCount = counts.orange - perEye * 2 - mouthCount;
  for (let i = 0; i < browCount; i++) {
    const angle = (i / Math.max(1, browCount)) * Math.PI * 2 + rng.gauss(0, 0.015);
    const [px, py] = rotate(Math.cos(angle) * 0.72, Math.sin(angle) * 0.16, -0.22);
    const energy = Math.sin(angle) > 0.25 ? 0.32 : 0.92;
    orange.push({ x: px, y: -0.14 + py, role: rng.uniform(0.64, 0.82), energy: energy * rng.uniform(0.7, 1.15), isStar: 0, feature: 0 });
  }

  const eyeStars = Math.max(36, Math.round(counts.stars * 0.28));
  const perEyeStars = Math.floor(eyeStars / 2);
  for (const side of [-1, 1]) {
    for (let i = 0; i < perEyeStars; i++) {
      if (i < perEyeStars * 0.6) {
        stars.push({ x: side * 0.165 - 0.014 + rng.gauss(0, 0.018), y: -0.172 + rng.gauss(0, 0.018), role: 1, energy: 1.82, isStar: 1, feature: 1 });
      } else {
        stars.push({ x: side * 0.165 + 0.018 + rng.gauss(0, 0.01), y: -0.105 + rng.gauss(0, 0.01), role: 0.95, energy: 1.35, isStar: 1, feature: 1 });
      }
    }
  }

  const mouthStars = Math.max(20, Math.round(counts.stars * 0.14));
  for (let i = 0; i < mouthStars; i++) {
    const angle = rng.uniform(0, Math.PI * 2);
    const radius = rng.triangular(0, 0.036, 0.008);
    stars.push({ x: Math.cos(angle) * radius, y: 0.54 + Math.sin(angle) * radius, role: 0.99, energy: 1.78, isStar: 1, feature: 2 });
  }

  const skyStars = counts.stars - perEyeStars * 2 - mouthStars;
  for (let i = 0; i < skyStars; i++) {
    if (i < skyStars * 0.52) {
      const angle = rng.uniform(0, Math.PI * 2);
      const radius = rng.uniform(0.56, 1.08);
      stars.push({ x: Math.cos(angle) * radius * 1.1, y: -0.05 + Math.sin(angle) * radius * 0.88, role: rng.uniform(0.88, 0.98), energy: rng.uniform(0.42, 0.95), isStar: 1, feature: 0 });
    } else {
      stars.push({ x: rng.uniform(-1.92, 1.92), y: rng.uniform(-1.02, 1.02), role: rng.uniform(0.88, 0.97), energy: rng.uniform(0.28, 0.78), isStar: 1, feature: 4 });
    }
  }

  return packCloud(counts, blue, orange, cyan, stars);
}

/** Vesper: a large wise owl with ear tufts, two great gold eyes, a gold beak, chest feathers and a perch. */
function buildVesperCloud(counts: ParticleCounts, seed: number): FormCloud {
  const rng = new SeededRandom(seed + 419);
  const blue: SeededParticle[] = [];
  const orange: SeededParticle[] = [];
  const cyan: SeededParticle[] = [];
  const stars: SeededParticle[] = [];

  const bodyCount = Math.round(counts.blue * 0.46);
  for (let i = 0; i < bodyCount; i++) {
    const angle = (i / Math.max(1, bodyCount)) * Math.PI * 2 + rng.gauss(0, 0.025);
    const radius = rng.triangular(0.41, 0.58, 0.495);
    let px = Math.cos(angle) * radius * 0.99;
    const py = 0.12 + Math.sin(angle) * radius * 1.16;
    if (Math.abs(px) > 0.27 && py > -0.1 && py < 0.56) px *= 1.24 + 0.06 * Math.sin(py * 28);
    blue.push({ x: px, y: py, role: rng.uniform(0.01, 0.22), energy: rng.uniform(0.6, 1.08), isStar: 0, feature: 0 });
  }

  const tuftCount = Math.round(counts.blue * 0.12);
  for (const side of [-1, 1]) {
    for (let i = 0; i < tuftCount; i++) {
      const k = i / Math.max(1, tuftCount - 1);
      const spread = (1 - k * 0.68) * 0.045;
      blue.push({ x: side * (0.16 + k * 0.28 + rng.gauss(0, spread)), y: -0.34 - k * 0.3 + rng.gauss(0, 0.016), role: rng.uniform(0.08, 0.24), energy: rng.uniform(0.76, 1.18), isStar: 0, feature: 0 });
    }
  }

  const branchCount = Math.round(counts.blue * 0.14);
  for (let i = 0; i < branchCount; i++) {
    const t = i / Math.max(1, branchCount - 1);
    blue.push({ x: -0.74 + t * 1.48, y: 0.72 - Math.sin(t * Math.PI) * 0.045 + rng.gauss(0, 0.016), role: rng.uniform(0.03, 0.21), energy: rng.uniform(0.56, 0.98), isStar: 0, feature: 0 });
  }

  const restCount = counts.blue - bodyCount - tuftCount * 2 - branchCount;
  for (let i = 0; i < restCount; i++) {
    if (i < restCount * 0.42) {
      const x = rng.uniform(-0.22, 0.22);
      const t = rng.next();
      blue.push({ x: x * (1 - t * 0.4), y: 0.64 + t * 0.25, role: rng.uniform(0.02, 0.18), energy: rng.uniform(0.45, 0.88), isStar: 0, feature: 0 });
    } else {
      const side = i % 2 === 0 ? -1 : 1;
      blue.push({ x: side * rng.triangular(0.68, 1.46, 0.95), y: rng.gauss(0.05, 0.44), role: rng.uniform(0, 0.14), energy: rng.uniform(0.24, 0.56), isStar: 0, feature: 4 });
    }
  }

  const eyeRings = Math.round(counts.orange * 0.34);
  for (const side of [-1, 1]) {
    for (let i = 0; i < eyeRings; i++) {
      const angle = (i / Math.max(1, eyeRings)) * Math.PI * 2 + rng.gauss(0, 0.025);
      const radius = rng.triangular(0.09, 0.155, 0.122);
      const role = Math.min(0.84, 0.59 + (0.155 - radius) * 3.8);
      orange.push({ x: side * 0.202 + Math.cos(angle) * radius, y: -0.17 + Math.sin(angle) * radius, role, energy: 1.32, isStar: 0, feature: 1 });
    }
  }

  const beakCount = Math.round(counts.orange * 0.15);
  for (let i = 0; i < beakCount; i++) {
    const r = rng.next() ** 0.7;
    const half = (1 - r) * 0.09;
    orange.push({ x: rng.uniform(-half, half), y: -0.105 + r * 0.215, role: rng.uniform(0.68, 0.84), energy: 1.36, isStar: 0, feature: 2 });
  }

  const chestCount = counts.orange - eyeRings * 2 - beakCount;
  for (let i = 0; i < chestCount; i++) {
    orange.push({ x: rng.gauss(0, 0.15), y: rng.uniform(0.18, 0.56), role: rng.uniform(0.58, 0.78), energy: rng.uniform(0.52, 0.94), isStar: 0, feature: 2 });
  }

  const pupilCount = Math.round(counts.cyan * 0.3);
  for (const side of [-1, 1]) {
    for (let i = 0; i < pupilCount; i++) {
      const k = i / Math.max(1, pupilCount - 1);
      const angle = -0.68 * Math.PI + k * 1.58 * Math.PI;
      const rx = 0.22 + rng.gauss(0, 0.014);
      const ry = 0.22 + rng.gauss(0, 0.014);
      let px = side * 0.202 + side * Math.cos(angle) * rx;
      let py = -0.17 + Math.sin(angle) * ry;
      if (Math.abs(px) < 0.095 && py < -0.1) py += (0.095 - Math.abs(px)) * 0.96;
      cyan.push({ x: px, y: py, role: rng.uniform(0.32, 0.5), energy: rng.uniform(0.76, 1.18), isStar: 0, feature: 0 });
    }
  }

  const chestFeathers = counts.cyan - pupilCount * 2;
  const featherShare = [0.26, 0.23, 0.2, 0.17, 0.14];
  let placed = 0;
  for (let row = 0; row < featherShare.length; row++) {
    const rowCount = row === featherShare.length - 1 ? chestFeathers - placed : Math.round(chestFeathers * featherShare[row]);
    placed += rowCount;
    for (let i = 0; i < rowCount; i++) {
      const k = (i + 0.5) / Math.max(1, rowCount);
      const px = (k - 0.5) * (0.62 - row * 0.088);
      const scallop = Math.abs(Math.sin(k * Math.PI * (5 - row * 0.5))) * 0.044;
      const py = 0.2 + row * 0.088 + scallop + rng.gauss(0, 0.01);
      cyan.push({ x: px, y: py, role: rng.uniform(0.3, 0.48), energy: rng.uniform(0.68, 1.06), isStar: 0, feature: 0 });
    }
  }

  const eyeStars = Math.max(14, Math.round(counts.stars * 0.11));
  for (const side of [-1, 1]) {
    for (let i = 0; i < eyeStars; i++) {
      stars.push({ x: side * 0.202 - 0.04 + rng.gauss(0, 0.011), y: -0.212 + rng.gauss(0, 0.011), role: 0.99, energy: 1.76, isStar: 1, feature: 1 });
    }
  }

  const beakStars = Math.max(14, Math.round(counts.stars * 0.12));
  for (let i = 0; i < beakStars; i++) {
    stars.push({ x: rng.gauss(0, 0.018), y: 0.035 + rng.gauss(0, 0.022), role: 0.97, energy: 1.54, isStar: 1, feature: 2 });
  }

  const skyStars = counts.stars - eyeStars * 2 - beakStars;
  for (let i = 0; i < skyStars; i++) {
    if (i < skyStars * 0.52) {
      const angle = rng.uniform(0, Math.PI * 2);
      const radius = rng.uniform(0.58, 1.02);
      stars.push({ x: Math.cos(angle) * radius, y: Math.sin(angle) * radius * 0.92, role: rng.uniform(0.88, 0.99), energy: rng.uniform(0.6, 1.15), isStar: 1, feature: 0 });
    } else {
      stars.push({ x: rng.uniform(-1.92, 1.92), y: rng.uniform(-1.02, 1.02), role: rng.uniform(0.88, 0.97), energy: rng.uniform(0.36, 0.95), isStar: 1, feature: 4 });
    }
  }

  return packCloud(counts, blue, orange, cyan, stars);
}

const CLOUD_CACHE = new Map<string, LivingCloudSet>();

/** Builds the four particle clouds for a particle count. Results are cached per count and seed. */
export function buildLivingCloudSet(particleCount: number, seed = 42): LivingCloudSet {
  const total = Math.max(1000, Math.round(particleCount));
  const key = `${total}:${seed}`;
  const cached = CLOUD_CACHE.get(key);
  if (cached) return cached;
  const counts: ParticleCounts = {
    blue: Math.round(total * 0.37),
    orange: Math.round(total * 0.32),
    cyan: Math.round(total * 0.22),
    stars: total - Math.round(total * 0.37) - Math.round(total * 0.32) - Math.round(total * 0.22),
    total,
  };
  const delayRng = new SeededRandom(seed + 999);
  const nebulaHero = buildNebulaHeroCloud(counts, seed);
  const nebulaAvatar = buildNebulaAvatarCloud(counts, seed);
  const sparky = buildSparkyCloud(counts, seed);
  const vesper = buildVesperCloud(counts, seed);
  const maxCount = Math.max(nebulaHero.count, nebulaAvatar.count, sparky.count, vesper.count, total);
  const delays = new Float32Array(maxCount);
  for (let i = 0; i < maxCount; i++) delays[i] = delayRng.next() * 0.25;
  const set: LivingCloudSet = { nebulaHero, nebulaAvatar, sparky, vesper, delays };
  CLOUD_CACHE.set(key, set);
  return set;
}

export function selectFormCloud(clouds: LivingCloudSet, form: LivingForm, framing: LivingFraming): FormCloud {
  if (form === "nebula") return framing === "hero" ? clouds.nebulaHero : clouds.nebulaAvatar;
  return form === "sparky" ? clouds.sparky : clouds.vesper;
}

// ---------------------------------------------------------------- glyph helpers

// Braille dot bit values for the 2x4 sub-cell grid.
const BRAILLE_BITS: ReadonlyArray<readonly [number, number]> = [
  [1, 8],
  [2, 16],
  [4, 32],
  [64, 128],
];

const DIRECTIONAL_BASE = ["~", "-", "|", "\\", "/"];
const DIRECTIONAL_MID = ["=", "=", "|", "\\", "/"];
const DIRECTIONAL_HIGH = ["=", "#", "|", "*", "*"];

/** Picks a directional glyph index from 1..4 for a flow vector. */
function directionGlyph(x: number, y: number): number {
  const angle = Math.abs(Math.atan2(y, x));
  if (angle < 0.36 || angle > 2.78) return 1;
  if (angle > 1.21 && angle < 1.93) return 2;
  return x * y > 0 ? 3 : 4;
}

/** Cheap smooth 2D flow noise used for gas turbulence. */
function flowNoise(x: number, y: number, t: number): number {
  const a = Math.sin(x * 2.2 + Math.cos(y * 1.9 + t * 0.55) * 1.35);
  const b = Math.cos(y * 3.5 - Math.sin(x * 2.9 - t * 0.48) * 1.15);
  const c = Math.sin((x + y) * 5.4 + t * 0.72);
  const d = Math.cos((x - y) * 8.6 - t * 0.92);
  return (a * 0.38 + b * 0.3 + c * 0.2 + d * 0.12) * 0.5 + 0.5;
}

/** Applies the mood's colour shifts. `band` is 0 blue, 1 orange, 2 cyan, 3 stars. */
function shiftColour(r: number, g: number, b: number, mood: LivingMoodSpec, band: number): [number, number, number] {
  let rr = r;
  let gg = g;
  let bb = b;
  if (mood.warmthShift > 0) {
    const s = mood.warmthShift;
    rr += (255 - rr) * s * 0.55;
    gg += (168 - gg) * s * 0.28;
    bb *= Math.max(0.18, 1 - s * 0.58);
  } else if (mood.warmthShift < 0) {
    const s = -mood.warmthShift;
    rr *= Math.max(0.16, 1 - s * 0.58);
    gg += (196 - gg) * s * 0.34;
    bb += (255 - bb) * s * 0.56;
  }
  if (mood.emeraldShift > 0) {
    const s = mood.emeraldShift;
    rr *= 1 - s * 0.65;
    gg += (242 - gg) * s * 0.52;
    bb += (168 - bb) * s * 0.24;
  }
  if (mood.violetShift > 0) {
    const s = mood.violetShift;
    rr += (164 - rr) * s * 0.46;
    gg *= 1 - s * 0.36;
    bb += (255 - bb) * s * 0.52;
  }
  if (mood.crimsonShift > 0) {
    const s = mood.crimsonShift;
    rr += (255 - rr) * s * 0.72;
    gg *= 1 - s * 0.56;
    bb *= 1 - s * 0.82;
  }
  if (mood.cyanBoost > 0 && band === 2) {
    gg += (248 - gg) * mood.cyanBoost * 0.55;
    bb += (255 - bb) * mood.cyanBoost * 0.6;
  } else if (mood.cyanBoost < 0 && band === 2) {
    gg *= Math.max(0.32, 1 + mood.cyanBoost * 0.65);
    bb *= Math.max(0.28, 1 + mood.cyanBoost * 0.65);
  }
  return [rr, gg, bb];
}

// ---------------------------------------------------------------- text metrics

/** Studio editor canvas font: 500-weight JetBrains Mono at the clamped glyph size. */
export function livingGlyphSize(glyphSize: number): number {
  return Math.max(5, Math.min(14, glyphSize));
}

export function livingFontString(glyphSize: number): string {
  return `500 ${livingGlyphSize(glyphSize)}px "JetBrains Mono", ui-monospace, monospace`;
}

export interface LivingCellMetrics {
  cellW: number;
  cellH: number;
  glyphPx: number;
}

/**
 * Cell size of the glyph grid, matching the engine's own measurement. Callers
 * that size a canvas by grid cells should set `ctx.font = livingFontString()`
 * first (or pass any context/measureText with the same font).
 */
export function measureLivingCell(
  ctx: { font: string; measureText(text: string): { width: number } },
  glyphSize: number,
  charset: LivingCharset,
): LivingCellMetrics {
  const glyphPx = livingGlyphSize(glyphSize);
  ctx.font = livingFontString(glyphPx);
  const advance = ctx.measureText("M").width;
  const braille = charset === "braille";
  return {
    glyphPx,
    cellW: braille ? Math.max(4.5, advance * 0.92) : Math.max(3.6, advance * 0.98),
    cellH: braille ? Math.max(8, glyphPx * 1.15) : Math.max(5.5, glyphPx * 1.12),
  };
}

// ------------------------------------------------------------------ the engine

/**
 * Stateful living avatar engine. Create one per canvas, call `stepAndRender`
 * each animation frame with the frame delta in seconds, and use `morphTo` when
 * the avatar changes form (parts swirl into the new shape over `morphDuration`).
 */
export class LivingNebula {
  private morphT = 1;
  private swirlRad = 0;
  private morphSign = 1;
  private clock = 0;
  private seed: number;
  private particleCount: number;
  private activeForm: LivingForm;
  private activeFraming: LivingFraming;
  private cloudSet: LivingCloudSet;
  private dstCloud: FormCloud;
  private srcX: Float32Array;
  private srcY: Float32Array;
  private srcRole: Float32Array;
  private srcEnergy: Float32Array;
  private liveX: Float32Array;
  private liveY: Float32Array;
  private liveRole: Float32Array;
  private liveEnergy: Float32Array;
  private dispX: Float32Array;
  private dispY: Float32Array;
  private velX: Float32Array;
  private velY: Float32Array;
  private bufW = 0;
  private bufH = 0;
  private dens = new Float32Array(0);
  private rbuf = new Float32Array(0);
  private gbuf = new Float32Array(0);
  private bbuf = new Float32Array(0);
  private hint = new Uint8Array(0);
  private lastCols = 0;
  private lastRows = 0;
  private cellW = 5;
  private cellH = 9;
  private lastFontSize = 0;
  private lastCharset = "";
  private colorCache = new Map<number, string>();
  private glowCache = new Map<number, string>();
  private bgStarCount = 280;
  private bgStarX: Float32Array;
  private bgStarY: Float32Array;
  private bgStarPhase: Float32Array;
  private bgStarWarm: Uint8Array;
  private bgStarBright: Float32Array;

  constructor(form: LivingForm, framing: LivingFraming, particleCount: number, seed = 42) {
    this.seed = seed;
    this.particleCount = Math.max(1000, Math.round(particleCount));
    this.activeForm = form;
    this.activeFraming = form === "nebula" ? framing : "hero";
    this.cloudSet = buildLivingCloudSet(this.particleCount, seed);
    this.dstCloud = selectFormCloud(this.cloudSet, form, this.activeFraming);
    const n = this.dstCloud.count;
    this.srcX = new Float32Array(this.dstCloud.x);
    this.srcY = new Float32Array(this.dstCloud.y);
    this.srcRole = new Float32Array(this.dstCloud.role);
    this.srcEnergy = new Float32Array(this.dstCloud.energy);
    this.liveX = new Float32Array(this.dstCloud.x);
    this.liveY = new Float32Array(this.dstCloud.y);
    this.liveRole = new Float32Array(this.dstCloud.role);
    this.liveEnergy = new Float32Array(this.dstCloud.energy);
    this.dispX = new Float32Array(n);
    this.dispY = new Float32Array(n);
    this.velX = new Float32Array(n);
    this.velY = new Float32Array(n);

    let state = (seed + 777) >>> 0;
    const next = (): number => {
      state = (state + 1831565813) >>> 0;
      let t = Math.imul(state ^ (state >>> 15), 1 | state);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    this.bgStarX = new Float32Array(this.bgStarCount);
    this.bgStarY = new Float32Array(this.bgStarCount);
    this.bgStarPhase = new Float32Array(this.bgStarCount);
    this.bgStarWarm = new Uint8Array(this.bgStarCount);
    this.bgStarBright = new Float32Array(this.bgStarCount);
    for (let i = 0; i < this.bgStarCount; i++) {
      this.bgStarX[i] = next() * 2 - 1;
      this.bgStarY[i] = next() * 2 - 1;
      this.bgStarPhase[i] = next() * Math.PI * 2;
      this.bgStarWarm[i] = next() > 0.62 ? 1 : 0;
      this.bgStarBright[i] = 0.25 + next() ** 2.2 * 0.95;
    }
  }

  /** Changes the particle count, rebuilding the particle clouds. */
  setParticleCount(count: number, form: LivingForm = this.activeForm, framing: LivingFraming = this.activeFraming): void {
    const next = Math.max(1000, Math.min(7000, Math.round(count)));
    if (next === this.particleCount) return;
    this.particleCount = next;
    this.cloudSet = buildLivingCloudSet(next, this.seed);
    this.dstCloud = selectFormCloud(this.cloudSet, form, framing);
    const n = this.dstCloud.count;
    this.srcX = new Float32Array(this.dstCloud.x);
    this.srcY = new Float32Array(this.dstCloud.y);
    this.srcRole = new Float32Array(this.dstCloud.role);
    this.srcEnergy = new Float32Array(this.dstCloud.energy);
    this.liveX = new Float32Array(this.dstCloud.x);
    this.liveY = new Float32Array(this.dstCloud.y);
    this.liveRole = new Float32Array(this.dstCloud.role);
    this.liveEnergy = new Float32Array(this.dstCloud.energy);
    this.dispX = new Float32Array(n);
    this.dispY = new Float32Array(n);
    this.velX = new Float32Array(n);
    this.velY = new Float32Array(n);
    this.activeForm = form;
    this.activeFraming = framing;
    this.morphT = 1;
    this.swirlRad = 0;
  }

  /** Starts a counterclockwise swirl morph to a new form or framing. */
  morphTo(form: LivingForm, framing: LivingFraming): void {
    const nextFraming = form === "nebula" ? framing : "hero";
    if (form === this.activeForm && nextFraming === this.activeFraming) return;
    this.srcX.set(this.liveX);
    this.srcY.set(this.liveY);
    this.srcRole.set(this.liveRole);
    this.srcEnergy.set(this.liveEnergy);
    this.dstCloud = selectFormCloud(this.cloudSet, form, nextFraming);
    this.activeForm = form;
    this.activeFraming = nextFraming;
    this.morphT = 0;
    this.morphSign *= -1;
    this.swirlRad = 1.38 * this.morphSign;
  }

  /** Snaps to a new form or framing immediately (used for reduced motion). */
  jumpTo(form: LivingForm, framing: LivingFraming): void {
    const nextFraming = form === "nebula" ? framing : "hero";
    if (form === this.activeForm && nextFraming === this.activeFraming) return;
    this.dstCloud = selectFormCloud(this.cloudSet, form, nextFraming);
    this.activeForm = form;
    this.activeFraming = nextFraming;
    const n = this.dstCloud.count;
    if (n !== this.srcX.length) {
      this.srcX = new Float32Array(n);
      this.srcY = new Float32Array(n);
      this.srcRole = new Float32Array(n);
      this.srcEnergy = new Float32Array(n);
      this.liveX = new Float32Array(n);
      this.liveY = new Float32Array(n);
      this.liveRole = new Float32Array(n);
      this.liveEnergy = new Float32Array(n);
      this.dispX = new Float32Array(n);
      this.dispY = new Float32Array(n);
      this.velX = new Float32Array(n);
      this.velY = new Float32Array(n);
    }
    this.srcX.set(this.dstCloud.x);
    this.srcY.set(this.dstCloud.y);
    this.srcRole.set(this.dstCloud.role);
    this.srcEnergy.set(this.dstCloud.energy);
    this.liveX.set(this.dstCloud.x);
    this.liveY.set(this.dstCloud.y);
    this.liveRole.set(this.dstCloud.role);
    this.liveEnergy.set(this.dstCloud.energy);
    this.dispX.fill(0);
    this.dispY.fill(0);
    this.velX.fill(0);
    this.velY.fill(0);
    this.morphT = 1;
    this.swirlRad = 0;
  }

  /** Re-measures the glyph grid on the next frame (after a web font loads or the font size changes). */
  resetMetrics(): void {
    this.lastFontSize = 0;
    this.lastCharset = "";
  }

  /** Current form and framing. */
  get form(): LivingForm {
    return this.activeForm;
  }

  get framing(): LivingFraming {
    return this.activeFraming;
  }

  private ensureBuffers(w: number, h: number): void {
    if (w === this.bufW && h === this.bufH) return;
    this.bufW = w;
    this.bufH = h;
    const n = w * h;
    this.dens = new Float32Array(n);
    this.rbuf = new Float32Array(n);
    this.gbuf = new Float32Array(n);
    this.bbuf = new Float32Array(n);
    this.hint = new Uint8Array(n);
  }

  private fgColor(r: number, g: number, b: number): string {
    const rr = Math.max(0, Math.min(255, r)) & 248;
    const gg = Math.max(0, Math.min(255, g)) & 248;
    const bb = Math.max(0, Math.min(255, b)) & 248;
    const key = (rr << 16) | (gg << 8) | bb;
    let css = this.colorCache.get(key);
    if (!css) {
      css = `rgb(${rr},${gg},${bb})`;
      if (this.colorCache.size > 4096) this.colorCache.clear();
      this.colorCache.set(key, css);
    }
    return css;
  }

  private glowColor(r: number, g: number, b: number, alpha: number): string {
    const rr = Math.max(0, Math.min(255, r)) & 240;
    const gg = Math.max(0, Math.min(255, g)) & 240;
    const bb = Math.max(0, Math.min(255, b)) & 240;
    const key = ((alpha & 31) << 24) | (rr << 16) | (gg << 8) | bb;
    let css = this.glowCache.get(key);
    if (!css) {
      css = `rgba(${rr},${gg},${bb},${((alpha / 31) * 0.56).toFixed(2)})`;
      if (this.glowCache.size > 4096) this.glowCache.clear();
      this.glowCache.set(key, css);
    }
    return css;
  }

  /**
   * Advances the simulation by `dt` seconds and paints one frame into `ctx`.
   * `width` and `height` are the logical (CSS pixel) canvas size.
   */
  stepAndRender(
    ctx: CanvasRenderingContext2D,
    width: number,
    height: number,
    dt: number,
    settings: LivingSettings,
    pointer: LivingPointer = { active: false, wx: 0, wy: 0, vx: 0, vy: 0, down: false, strength: 0 },
  ): LivingStats {
    if (width <= 0 || height <= 0) {
      return { cols: 0, rows: 0, particles: this.particleCount, morphProgress: this.morphT, isMorphing: false };
    }
    if (settings.particles !== this.particleCount) {
      this.setParticleCount(settings.particles, settings.form, settings.framing);
    }
    if (settings.form !== this.activeForm || settings.framing !== this.activeFraming) {
      this.morphTo(settings.form, settings.framing);
    }
    const mood = MOOD_BY_ID[settings.mood] ?? MOOD_BY_ID.idle;
    const timeScale = settings.reducedMotion ? 0.25 : 1;
    if (!settings.paused) {
      const step = Math.min(0.05, Math.max(1e-3, dt));
      this.clock += step * timeScale;
      if (this.morphT < 1) {
        const duration = Math.max(0.4, settings.morphDuration);
        this.morphT = Math.min(1, this.morphT + step / duration);
      }
    }
    const glyphPx = livingGlyphSize(settings.glyphSize);
    const braille = settings.charset === "braille";
    const font = livingFontString(glyphPx);
    if (glyphPx !== this.lastFontSize || settings.charset !== this.lastCharset) {
      ctx.font = font;
      const metrics = measureLivingCell(ctx, glyphPx, settings.charset);
      this.cellW = metrics.cellW;
      this.cellH = metrics.cellH;
      this.lastFontSize = glyphPx;
      this.lastCharset = settings.charset;
    }
    // Minimum grid of 18x12 (studio) except on tiny orb canvas where we allow a 4x4 floor.
    const cols = Math.max(4, Math.ceil(width / this.cellW));
    const rows = Math.max(4, Math.ceil(height / this.cellH));
    this.lastCols = cols;
    this.lastRows = rows;
    const bufW = braille ? cols * 2 : cols;
    const bufH = braille ? rows * 4 : rows;
    this.ensureBuffers(bufW, bufH);
    const dens = this.dens;
    const rbuf = this.rbuf;
    const gbuf = this.gbuf;
    const bbuf = this.bbuf;
    const hint = this.hint;
    dens.fill(0);
    rbuf.fill(0);
    gbuf.fill(0);
    bbuf.fill(0);
    hint.fill(0);

    const halfW = bufW * 0.5;
    const halfH = bufH * 0.5;
    const cellRatio = braille ? this.cellH / 4 / (this.cellW / 2) : this.cellH / this.cellW;
    const heroWings = this.activeForm === "nebula" && this.activeFraming === "hero";
    const worldScale = Math.min(halfW / cellRatio, halfH) * (settings.compact ? 0.84 : heroWings ? 0.88 : 0.82);
    const palette = this.activeFraming === "avatar" ? PALETTE_EYE_LUT : PALETTE_LIVING_LUT;
    const morph = this.morphT;
    const settled = morph >= 0.999;
    const heroEase = this.activeForm === "nebula" ? Math.max(0, Math.min(1, (morph - 0.55) / 0.45)) : 0;
    const wingsEase = heroWings ? heroEase : 0;
    const avatarEyeEase = this.activeForm === "nebula" && this.activeFraming === "avatar" ? heroEase : 0;
    const clock = this.clock;
    const burn = clock * mood.burnSpeed;
    const breathe = 1 + mood.breatheAmp * Math.sin(clock * mood.breatheFreq);
    const flareAngle = -((clock * mood.flareSpeed * Math.PI * 2) / FLARE_LAP_SECONDS);
    const radarAngle = (clock * 1.9) % (Math.PI * 2);
    const spin = this.activeForm === "nebula" ? clock * mood.spinRate : Math.sin(clock * 0.5) * 0.015;
    const speakPulse = mood.speakPulse > 0 ? 0.5 + 0.5 * Math.sin(clock * 12) * Math.sin(clock * 4.4 + 0.6) : 0;
    const corePulse = 1 + mood.corePulse * (0.5 + 0.5 * Math.sin(clock * 3.4));
    const directional = settings.charset === "directional";
    const glyphRampIndex = LIVING_RAMP;
    const rampMax = glyphRampIndex.length - 1;

    // ---- analytic nebula core (drawn in world space before the particles) ----
    if (wingsEase > 0.02 || avatarEyeEase > 0.02) {
      const rotC = Math.cos(0.18);
      const rotS = Math.sin(0.18);
      const isHero = wingsEase > 0.02;
      const ease = isHero ? wingsEase : avatarEyeEase;
      const inv = 1 / worldScale;
      for (let sy = 0; sy < bufH; sy++) {
        const cyRaw = ((sy - halfH) * inv) / breathe;
        const rowBase = sy * bufW;
        for (let sx = 0; sx < bufW; sx++) {
          let u = ((sx - halfW) * inv) / cellRatio / breathe;
          let v = cyRaw;
          if (pointer.active && pointer.strength > 0.01) {
            const dx = u - pointer.wx;
            const dy = v - pointer.wy;
            const d2 = dx * dx + dy * dy;
            if (d2 < 0.55) {
              const k = Math.exp(-d2 * 4.2) * pointer.strength;
              if (pointer.down) {
                u += -dy * k * 0.34 - dx * k * 0.08;
                v += dx * k * 0.34 - dy * k * 0.08;
              } else {
                u += dx * k * 0.14;
                v += dy * k * 0.14;
              }
            }
          }
          let totalD = 0;
          let totalR = 0;
          let totalG = 0;
          let totalB = 0;
          let glyphHint = 0;
          if (isHero) {
            const rx = u * rotC - v * rotS;
            const ry = u * rotS + v * rotC;
            const ax = rx / 1.24;
            const ay = ry / 0.9;
            const radius = Math.sqrt(ax * ax + ay * ay);
            const angle = Math.atan2(ay, ax);
            const swirlR = radius - burn * 0.34;
            const swirlA = angle + Math.sin(radius * 9 - burn * 1.4) * 0.08;
            const noise = flowNoise(Math.cos(swirlA) * 3.4 + swirlR * 2.2, Math.sin(swirlA) * 3.4 - swirlR * 2.2, burn * 1.35);
            const ripple =
              0.055 * Math.sin(angle * 9 + 1.4 - burn * 1.2) +
              0.036 * Math.cos(angle * 15 - 0.7 + burn * 1.65) +
              0.025 * Math.sin(angle * 27 - burn * 2.2) +
              (noise - 0.5) * (0.14 + mood.turbulence * 2.8);
            const wingBand = Math.exp(-(((radius - 1.15) / 0.62) ** 2)) * (0.45 + 0.55 * Math.abs(Math.cos(angle)));
            const rippleNoise = flowNoise(u * 1.55 - Math.sign(u) * burn * 0.14 + Math.sin(v * 2.2 - burn * 0.4) * 0.45, v * 2 + Math.cos(u * 1.7 - burn * 0.3) * 0.25, burn * 0.75);
            const flame = Math.max(0, Math.sin(radius * 9.5 - burn * 0.85 + rippleNoise * 4.5 + angle * 2)) ** 2.1;
            const wings = (wingBand * (0.28 + 0.72 * rippleNoise) * 0.64 + flame * wingBand * 0.46) * ease;
            if (wings > 0.04) {
              totalD += wings;
              const [cr, cg, cb] = shiftColour(18 + flame * 44, 58 + flame * 88, 166 + flame * 72, mood, 0);
              totalR += cr * wings;
              totalG += cg * wings;
              totalB += cb * wings;
              if (directional) glyphHint = directionGlyph(-ay + Math.sin(radius * 5) * 0.4, ax + Math.cos(angle * 3) * 0.3);
            }
            const bx = u + 1.55;
            const by = v - 0.52;
            const brow = Math.exp(-(bx * bx * 1.8 + by * by * 3.2)) * flowNoise(u * 2.5 - burn * 0.08, v * 2.5, burn * 0.25) * 0.36 * ease;
            if (brow > 0.04) {
              totalD += brow;
              const [cr, cg, cb] = shiftColour(112, 82, 66, mood, 0);
              totalR += cr * brow;
              totalG += cg * brow;
              totalB += cb * brow;
            }
            const torn = radius + ripple;
            const ringBand = Math.exp(-(((torn - 0.59) / 0.15) ** 2));
            const ringNoise = 0.34 + 0.66 * flowNoise(Math.cos(swirlA) * 5, Math.sin(swirlA) * 5 + swirlR * 7.2, burn * 1.9);
            const ringShimmer = 0.88 + 0.18 * Math.sin(angle * 19 - burn * 4.5 + radius * 12);
            let flare = 0;
            for (let f = 0; f < mood.flareCount; f++) {
              const da = ((angle - (flareAngle + (f * Math.PI * 2) / mood.flareCount) + Math.PI) % (Math.PI * 2)) - Math.PI;
              const k = Math.exp(-(da * da) / 0.3) * mood.flareGain;
              if (k > flare) flare = k;
            }
            const accentA = Math.exp(-((((angle - 0.8 + Math.PI) % (Math.PI * 2)) - Math.PI) ** 2) / 0.52);
            const accentB = Math.exp(-((((angle + 2.35 + Math.PI) % (Math.PI * 2)) - Math.PI) ** 2) / 0.72);
            const accent = Math.min(1.65, accentA * 0.78 + accentB * 0.48 + flare * 0.85);
            const ring = ringBand * ringNoise * ringShimmer * (1.16 + accent * 0.58) * ease;
            if (ring > 0.05) {
              totalD += ring;
              const heat = Math.min(1, accent * 0.65 + (1 - Math.abs(torn - 0.59) / 0.17) * 0.35);
              const [cr, cg, cb] = shiftColour(216 + heat * 39, 78 + heat * 146, 16 + heat * 102, mood, 1);
              totalR += cr * ring;
              totalG += cg * ring;
              totalB += cb * ring;
              if (directional) glyphHint = directionGlyph(u + Math.sin(radius * 16 - burn * 3) * 0.12, v);
            }
            if (radius < 0.52) {
              const rippleCore = (0.5 + 0.5 * Math.sin(angle * 44 - burn * 0.45 + Math.cos(angle * 19 + burn * 0.55) * 1.6)) ** 2.2;
              const rimCore = Math.exp(-(((radius - 0.34) / 0.13) ** 2));
              const glowCore = Math.exp(-((radius / 0.24) ** 2));
              const core = (rimCore * (0.45 + 0.9 * rippleCore) + glowCore * 0.46) * ease;
              if (core > 0.04) {
                totalD += core;
                const heat = Math.min(1, rippleCore * 0.82 + Math.max(0, radius - 0.2) * 1.6);
                const [cr, cg, cb] = shiftColour(24 + heat * 148, 78 + heat * 148, 182 + heat * 72, mood, 2);
                totalR += cr * core;
                totalG += cg * core;
                totalB += cb * core;
                if (directional && radius > 0.11) glyphHint = directionGlyph(u, v);
              }
            }
            const sr = Math.sqrt(u * u + v * v);
            const beam = mood.wave === "laser" ? 78 : 56;
            const verticalBeam = Math.exp(-Math.abs(v) * beam) * Math.exp(-Math.abs(u) * (mood.wave === "laser" ? 1.3 : 2.1));
            const horizontalBeam = Math.exp(-Math.abs(u) * (beam * 0.85)) * Math.exp(-Math.abs(v) * (mood.wave === "laser" ? 1.6 : 2.7));
            const starlight = Math.exp(-(sr * sr) / 88e-4) * 2 * corePulse;
            const beams = (starlight + (verticalBeam * 1.45 + horizontalBeam * 1.32) * corePulse) * ease;
            if (beams > 0.06) {
              totalD += beams;
              const [cr, cg, cb] = shiftColour(248, 248, 255, mood, 3);
              totalR += cr * beams;
              totalG += cg * beams;
              totalB += cb * beams;
              if (directional && starlight < 0.45) glyphHint = verticalBeam > horizontalBeam ? 1 : 2;
            }
            heroWaveOverlay(mood, clock, radius, angle, radarAngle, u, v, ease, (d, r, g, b, hintValue) => {
              totalD += d;
              totalR += r;
              totalG += g;
              totalB += b;
              if (hintValue) glyphHint = hintValue;
            });
          } else {
            const radius = Math.sqrt(u * u + v * v);
            if (radius < 1.28) {
              const angle = Math.atan2(v, u);
              let flare = 0;
              for (let f = 0; f < mood.flareCount; f++) {
                const da = ((angle - (flareAngle + (f * Math.PI * 2) / mood.flareCount) + Math.PI) % (Math.PI * 2)) - Math.PI;
                const k = Math.exp(-(da * da) / 0.28) * mood.flareGain;
                if (k > flare) flare = k;
              }
              const wobble = 0.025 * Math.sin(angle * 18 - burn * 3.1 + radius * 14) + 0.018 * Math.cos(angle * 31 + burn * 2.4 - radius * 18);
              if (radius > 0.62) {
                const rays = (0.5 + 0.5 * Math.sin(angle * 56 - burn * 0.4 + Math.sin(angle * 13 + burn * 0.9) * 1.45)) ** 2 * Math.exp(-(((radius - 0.68) / 0.24) ** 1.5)) * 1.18 * ease;
                if (rays > 0.04) {
                  totalD += rays;
                  const heat = Math.max(0, 1 - (radius - 0.67) * 5);
                  const [cr, cg, cb] = shiftColour(46 + heat * 138, 70 + heat * 26, 174 - heat * 68, mood, 0);
                  totalR += cr * rays;
                  totalG += cg * rays;
                  totalB += cb * rays;
                  if (directional && rays > 0.1) glyphHint = directionGlyph(u, v);
                }
              }
              const outerBand = Math.exp(-(((radius - 0.632 - flare * 0.026 - wobble) / 0.048) ** 2)) * (1.28 + flare * 1.18);
              const innerBand = Math.exp(-(((radius - 0.48 - wobble * 0.7) / 0.048) ** 2)) * 1.05;
              const streamer = 0.58 + 0.42 * Math.sin(angle * 29 + radius * 26 - burn * 3.2);
              const trail = (outerBand + innerBand) * streamer * ease;
              if (trail > 0.05) {
                totalD += trail;
                const outer = outerBand >= innerBand;
                const heat = outer ? Math.min(1, flare * 0.85) : 0;
                const [cr, cg, cb] = shiftColour((outer ? 248 : 196) + heat * 7, (outer ? 168 : 78) + heat * 78, (outer ? 58 : 36) + heat * 136, mood, 1);
                totalR += cr * trail;
                totalG += cg * trail;
                totalB += cb * trail;
                if (directional) glyphHint = directionGlyph(-v, u);
              }
              const ringBand = Math.exp(-(((radius - 0.362) / 0.042) ** 2)) * (0.95 + 0.35 * Math.sin(angle * 44 - burn * 0.9));
              const innerGlow = Math.exp(-((radius / 0.28) ** 2)) * 0.38;
              const iris = (ringBand + innerGlow) * ease;
              if (iris > 0.04) {
                totalD += iris;
                const heat = ringBand / Math.max(0.01, ringBand + innerGlow);
                const [cr, cg, cb] = shiftColour(16 + heat * 52, 64 + heat * 132, 120 + heat * 110, mood, 2);
                totalR += cr * iris;
                totalG += cg * iris;
                totalB += cb * iris;
                if (directional && radius > 0.16) glyphHint = directionGlyph(u, v);
              }
              const star = Math.exp(-(radius * radius) / 42e-4) * 2 * corePulse * ease;
              if (star > 0.05) {
                totalD += star;
                totalR += 224 * star;
                totalG += 248 * star;
                totalB += 255 * star;
              }
              avatarWaveOverlay(mood, clock, radius, angle, radarAngle, ease, (d, r, g, b) => {
                totalD += d;
                totalR += r;
                totalG += g;
                totalB += b;
              });
            }
          }
          if (totalD > 0.025) {
            const index = rowBase + sx;
            dens[index] += totalD * mood.brightness;
            rbuf[index] += totalR * mood.brightness;
            gbuf[index] += totalG * mood.brightness;
            bbuf[index] += totalB * mood.brightness;
            if (glyphHint > 0) hint[index] = glyphHint;
          }
        }
      }
    }

    // ---- particle cloud ----
    const dst = this.dstCloud;
    const count = dst.count;
    const delays = this.cloudSet.delays;
    const morphing = !settled;
    const densityBoost = braille ? 1.12 : Math.max(0.45, Math.min(1.4, (2800 / Math.max(1200, count)) * (cols < 120 ? 1.15 : 0.92)));
    const settledGain = heroWings && settled ? 0.56 : settled && this.activeForm === "nebula" ? 0.65 : 1;
    for (let i = 0; i < count; i++) {
      let k = (morph - delays[i]) * 1.3513513513513513;
      if (k < 0) k = 0;
      else if (k > 1) k = 1;
      const e = k * k * (3 - 2 * k);
      const swirl = k > 0 && k < 1 ? Math.sin(Math.PI * k) : 0;
      let px = this.srcX[i] + (dst.x[i] - this.srcX[i]) * e;
      let py = this.srcY[i] + (dst.y[i] - this.srcY[i]) * e;
      const band = dst.band[i];
      const feature = dst.feature[i];
      const isStar = dst.isStar[i] === 1;
      let turn = swirl * this.swirlRad + (band === 3 && feature === 4 ? spin * 0.2 : spin);
      const cs = Math.cos(turn);
      const sn = Math.sin(turn);
      const swell = (1 + swirl * 0.16) * breathe;
      let x = (px * cs - py * sn) * swell;
      let y = (px * sn + py * cs) * swell;
      let gain = 1;
      if (feature === 5 && this.activeForm === "nebula" && settled) {
        const t = (burn * 0.42 + i * 0.173) % 1;
        const len = Math.hypot(x, y) || 1;
        x += (x / len) * t * 0.22 + Math.sin(burn * 3.1 + i) * 0.025;
        y += (y / len) * t * 0.22 - t * 0.04;
        gain = Math.sin(t * Math.PI) * 1.15;
      }
      if (mood.turbulence > 0 && !isStar) {
        const amt = mood.turbulence * (morphing ? 0.35 : 1);
        x += Math.sin(clock * 2.4 + i * 0.91) * amt;
        y += Math.cos(clock * 2.1 + i * 1.13) * amt;
      }
      if (mood.jitterAmp > 0) {
        x += Math.sin(clock * 31 + i * 7.3) * mood.jitterAmp;
        y += Math.cos(clock * 29 + i * 5.7) * mood.jitterAmp;
      }
      // eye expression morph for Sparky and Vesper (feature 1 = eyes)
      let eyeGain = 1;
      if (feature === 1 && (this.activeForm === "sparky" || this.activeForm === "vesper") && settled) {
        const eyeY = this.activeForm === "sparky" ? -0.14 : -0.17;
        const blinkT = (clock + (this.activeForm === "sparky" ? 0.8 : 2.1)) % 4.6;
        const blink = mood.eyeMode === "open" && blinkT > 4.44;
        if (mood.eyeMode === "sleepy" || blink) {
          y = eyeY + (y - eyeY) * 0.16 + 0.012;
          eyeGain = blink ? 0.88 : 0.62;
        } else if (mood.eyeMode === "happy") {
          if (this.activeForm === "sparky") {
            const u = (x - (x < 0 ? -0.165 : 0.165)) / 0.062;
            y = eyeY - 0.025 + (y - eyeY) * 0.34 + u * u * 0.036;
          } else {
            y -= 0.018 * Math.abs(Math.sin(clock * 3.8));
          }
          eyeGain = 1.24;
        } else if (mood.eyeMode === "alert") {
          y = eyeY + (y - eyeY) * 0.58;
          eyeGain = 1.28;
        }
      }
      let dx = this.dispX[i];
      let dy = this.dispY[i];
      let vx = this.velX[i];
      let vy = this.velY[i];
      if (pointer.active && pointer.strength > 0.01) {
        const pdx = x + dx - pointer.wx;
        const pdy = y + dy - pointer.wy;
        const d2 = pdx * pdx + pdy * pdy + 0.015;
        if (d2 < 0.82) {
          const k = Math.exp(-d2 * 3.8) * pointer.strength;
          if (pointer.down) {
            vx += (-pdy * 0.095 - pdx * 0.032) * k;
            vy += (pdx * 0.095 - pdy * 0.032) * k;
          } else {
            const inv = 1 / Math.sqrt(d2);
            vx += (pdx * inv * 0.018 + pointer.vx * 0.14) * k;
            vy += (pdy * inv * 0.018 + pointer.vy * 0.14) * k;
          }
        }
      }
      vx = (vx - dx * 0.12) * 0.84;
      vy = (vy - dy * 0.12) * 0.84;
      dx += vx;
      dy += vy;
      this.dispX[i] = dx;
      this.dispY[i] = dy;
      this.velX[i] = vx;
      this.velY[i] = vy;
      x += dx;
      y += dy;
      const role = this.srcRole[i] + (dst.role[i] - this.srcRole[i]) * e;
      let energy = (this.srcEnergy[i] + (dst.energy[i] - this.srcEnergy[i]) * e) * (1 + swirl * 0.34) * gain * eyeGain;
      this.liveX[i] = x;
      this.liveY[i] = y;
      this.liveRole[i] = role;
      this.liveEnergy[i] = Math.max(0.2, energy);
      energy *= 1 + mood.twinkleAmp * Math.sin(clock * 3.6 + i * 1.37);
      if (feature === 2 && mood.speakPulse > 0) energy *= 1 + speakPulse * mood.speakPulse * 0.85;
      if (feature === 3) energy *= corePulse;
      let flareHit = 0;
      if (band === 1 && (this.activeForm === "nebula" || morphing)) {
        const angle = Math.atan2(y, x);
        for (let f = 0; f < mood.flareCount; f++) {
          const da = ((angle - (flareAngle + (f * Math.PI * 2) / mood.flareCount) + Math.PI) % (Math.PI * 2)) - Math.PI;
          const k = Math.exp(-(da * da) / 0.28) * mood.flareGain * (morphing ? 0.5 : 1);
          if (k > flareHit) flareHit = k;
        }
        energy *= 1 + flareHit * 0.9;
        const swellF = 1 + flareHit * 0.036;
        x *= swellF;
        y *= swellF;
      }
      energy *= densityBoost * mood.brightness * (morphing ? 1.18 : settledGain);
      const gx = Math.round(halfW + x * worldScale * cellRatio);
      const gy = Math.round(halfH + y * worldScale);
      if (gx < 0 || gx >= bufW || gy < 0 || gy >= bufH) continue;
      const roleIndex = Math.min(255, Math.max(0, Math.round(role * 255))) * 3;
      let cr = palette[roleIndex];
      let cg = palette[roleIndex + 1];
      let cb = palette[roleIndex + 2];
      [cr, cg, cb] = shiftColour(cr, cg, cb, mood, band);
      if (flareHit > 0.05) {
        const k = Math.min(0.88, flareHit * 0.72);
        cr += (255 - cr) * k;
        cg += (242 - cg) * k;
        cb += (196 - cb) * k;
      } else if (swirl > 0.28) {
        const k = (swirl - 0.28) * 0.34;
        cr += (255 - cr) * k;
        cg += (234 - cg) * k;
        cb += (208 - cb) * k;
      }
      if (braille) {
        const index = gy * bufW + gx;
        const w = energy * (isStar ? 1.48 : 0.98);
        dens[index] += w;
        rbuf[index] += cr * w;
        gbuf[index] += cg * w;
        bbuf[index] += cb * w;
      } else if (isStar) {
        const index = gy * bufW + gx;
        const w = energy * 1.42;
        dens[index] += w;
        rbuf[index] += cr * w;
        gbuf[index] += cg * w;
        bbuf[index] += cb * w;
        const side = energy * 0.25;
        if (gx > 0) {
          dens[index - 1] += side;
          rbuf[index - 1] += cr * side;
          gbuf[index - 1] += cg * side;
          bbuf[index - 1] += cb * side;
        }
        if (gx + 1 < bufW) {
          dens[index + 1] += side;
          rbuf[index + 1] += cr * side;
          gbuf[index + 1] += cg * side;
          bbuf[index + 1] += cb * side;
        }
      } else {
        const index = gy * bufW + gx;
        const w = energy * 0.78;
        dens[index] += w;
        rbuf[index] += cr * w;
        gbuf[index] += cg * w;
        bbuf[index] += cb * w;
        const side = energy * 0.24;
        if (gx > 0) {
          dens[index - 1] += side;
          rbuf[index - 1] += cr * side;
          gbuf[index - 1] += cg * side;
          bbuf[index - 1] += cb * side;
        }
        if (gx + 1 < bufW) {
          dens[index + 1] += side;
          rbuf[index + 1] += cr * side;
          gbuf[index + 1] += cg * side;
          bbuf[index + 1] += cb * side;
        }
        const vert = energy * 0.14;
        if (gy > 0) {
          dens[index - bufW] += vert;
          rbuf[index - bufW] += cr * vert;
          gbuf[index - bufW] += cg * vert;
          bbuf[index - bufW] += cb * vert;
        }
        if (gy + 1 < bufH) {
          dens[index + bufW] += vert;
          rbuf[index + bufW] += cr * vert;
          gbuf[index + bufW] += cg * vert;
          bbuf[index + bufW] += cb * vert;
        }
      }
      if (directional) {
        const index = gy * bufW + gx;
        hint[index] =
          swirl > 0.1
            ? directionGlyph(-y * this.morphSign, x * this.morphSign)
            : Math.hypot(vx, vy) > 0.012
              ? directionGlyph(vx, vy)
              : this.activeForm === "nebula"
                ? band === 0
                  ? directionGlyph(-y, x)
                  : directionGlyph(x, y)
                : directionGlyph(-y, x);
      }
    }

    // ---- background and glyph pass ----
    if (settings.transparentBg) {
      ctx.clearRect(0, 0, width, height);
    } else {
      ctx.fillStyle = "#04060c";
      ctx.fillRect(0, 0, width, height);
    }
    if (heroWings && !settings.transparentBg) {
      ctx.font = font;
      ctx.textBaseline = "top";
      for (let i = 0; i < this.bgStarCount; i++) {
        const sx = (this.bgStarX[i] * 0.5 + 0.5) * width;
        const sy = (this.bgStarY[i] * 0.5 + 0.5) * height;
        const twinkle = 0.55 + 0.45 * Math.sin(clock * 2.1 + this.bgStarPhase[i]);
        const bright = this.bgStarBright[i] * twinkle * mood.brightness;
        if (bright < 0.18) continue;
        const glyph = bright > 0.85 ? "*" : bright > 0.55 ? "+" : ".";
        ctx.fillStyle = this.bgStarWarm[i]
          ? `rgba(255,212,158,${Math.min(1, bright * 0.65).toFixed(2)})`
          : `rgba(186,224,255,${Math.min(1, bright * 0.68).toFixed(2)})`;
        ctx.fillText(glyph, sx, sy);
      }
    }
    ctx.font = font;
    ctx.textBaseline = "top";
    const glow = Math.max(0, Math.min(1.5, settings.glowIntensity));
    const cellW = this.cellW;
    const cellH = this.cellH;
    const originX = (width - cols * cellW) * 0.5;
    const originY = (height - rows * cellH) * 0.5;
    if (braille) {
      for (let cy = 0; cy < rows; cy++) {
        const subBase = cy * 4;
        const py = originY + cy * cellH;
        for (let cx = 0; cx < cols; cx++) {
          const subX = cx * 2;
          let dots = 0;
          let sumD = 0;
          let sumR = 0;
          let sumG = 0;
          let sumB = 0;
          for (let row = 0; row < 4; row++) {
            const rowBase = (subBase + row) * bufW;
            const bits = BRAILLE_BITS[row];
            for (let col = 0; col < 2; col++) {
              const idx = rowBase + subX + col;
              const d = dens[idx];
              if (d > 0.12) {
                dots |= bits[col];
                sumD += d;
                sumR += rbuf[idx];
                sumG += gbuf[idx];
                sumB += bbuf[idx];
              }
            }
          }
          if (dots === 0) continue;
          const inv = 1 / sumD;
          const sat = 1 - Math.exp(-sumD * 0.44);
          const gain = 0.58 + 0.54 * sat;
          const fr = Math.min(255, Math.round(sumR * inv * gain));
          const fg = Math.min(255, Math.round(sumG * inv * gain));
          const fb = Math.min(255, Math.round(sumB * inv * gain));
          const px = originX + cx * cellW;
          if (glow > 0.04 && sat > 0.24) {
            const a = Math.min(31, Math.round(sat * glow * 14));
            if (a > 0) {
              ctx.fillStyle = this.glowColor(fr, fg, fb, a);
              ctx.fillRect(px, py, cellW + 0.5, cellH + 0.5);
            }
          }
          ctx.fillStyle = this.fgColor(fr, fg, fb);
          ctx.fillText(String.fromCharCode(0x2800 | dots), px, py);
        }
      }
    } else {
      for (let cy = 0; cy < rows; cy++) {
        const rowBase = cy * bufW;
        const py = originY + cy * cellH;
        for (let cx = 0; cx < cols; cx++) {
          const idx = rowBase + cx;
          const d = dens[idx];
          if (d < 0.042) continue;
          const sat = 1 - Math.exp(-d * 0.96);
          let glyph: string;
          if (directional) {
            const h = hint[idx];
            if (h > 0) glyph = sat < 0.34 ? DIRECTIONAL_BASE[h] : sat < 0.66 ? DIRECTIONAL_MID[h] : DIRECTIONAL_HIGH[h];
            else {
              const idxDir = directionGlyph(cx - halfW, (cy - halfH) * cellRatio);
              glyph = sat < 0.32 ? DIRECTIONAL_BASE[idxDir] : sat < 0.64 ? DIRECTIONAL_MID[idxDir] : sat < 0.85 ? "+" : "*";
            }
          } else {
            glyph = LIVING_RAMP[Math.min(rampMax, Math.max(1, Math.floor(sat * rampMax)))];
          }
          const inv = 1 / d;
          const gain = 0.52 + 0.64 * sat;
          const fr = Math.min(255, Math.round(rbuf[idx] * inv * gain));
          const fg = Math.min(255, Math.round(gbuf[idx] * inv * gain));
          const fb = Math.min(255, Math.round(bbuf[idx] * inv * gain));
          const px = originX + cx * cellW;
          if (glow > 0.04 && sat > 0.15) {
            const a = Math.min(31, Math.round(sat * glow * 15));
            if (a > 0) {
              ctx.fillStyle = this.glowColor(fr, fg, fb, a);
              ctx.fillRect(px, py, cellW + 0.4, cellH + 0.4);
            }
          }
          ctx.fillStyle = this.fgColor(fr, fg, fb);
          ctx.fillText(glyph, px, py);
        }
      }
    }
    return { cols, rows, particles: count, morphProgress: morph, isMorphing: morphing };
  }

  /** Converts a pointer position (client coordinates relative to `rect`) into the world space used by the pointer field. */
  getWorldCoords(clientX: number, clientY: number, rect: LivingRect, settings: Pick<LivingSettings, "charset" | "compact" | "form" | "framing">): { wx: number; wy: number } {
    const braille = settings.charset === "braille";
    const cols = braille ? this.lastCols * 2 : this.lastCols;
    const rows = braille ? this.lastRows * 4 : this.lastRows;
    const halfW = Math.max(1, cols) * 0.5;
    const halfH = Math.max(1, rows) * 0.5;
    const cellRatio = braille ? this.cellH / 4 / (this.cellW / 2) : this.cellH / this.cellW;
    const heroWings = settings.form === "nebula" && settings.framing === "hero";
    const scale = Math.max(1, Math.min(halfW / cellRatio, halfH) * (settings.compact ? 0.84 : heroWings ? 0.88 : 0.82));
    const gx = ((clientX - rect.left) / Math.max(1, rect.width)) * Math.max(1, cols);
    const gy = ((clientY - rect.top) / Math.max(1, rect.height)) * Math.max(1, rows);
    return { wx: (gx - halfW) / (scale * cellRatio), wy: (gy - halfH) / scale };
  }
}

type WaveSink = (d: number, r: number, g: number, b: number, hint?: number) => void;

/** Mood-specific light overlays for the hero nebula framing. */
function heroWaveOverlay(
  mood: LivingMoodSpec,
  clock: number,
  radius: number,
  angle: number,
  radarAngle: number,
  u: number,
  v: number,
  ease: number,
  sink: WaveSink,
): void {
  const wave = mood.wave;
  if (wave === "sonar" || wave === "voice") {
    const age = (clock * (wave === "voice" ? 1.85 : 0.88)) % 1.65;
    const d = Math.exp(-(((radius - age) / 0.055) ** 2)) * (1 - age / 1.75) * 0.92 * ease;
    if (d > 0.05) {
      if (wave === "voice") sink(d, 255 * d, 210 * d, 88 * d);
      else sink(d, 48 * d, 238 * d, 255 * d);
    }
  } else if (wave === "radar") {
    const da = ((angle - radarAngle + Math.PI) % (Math.PI * 2)) - Math.PI;
    const d = (da > -0.45 && da < 0.08 ? Math.exp(-(da * da) / 0.055) : 0) * (radius < 1.35 ? 1 - radius * 0.35 : 0) * 0.95 * ease;
    if (d > 0.05) sink(d, 48 * d, 248 * d, 224 * d, directionGlyph(u, v));
  } else if (wave === "matrix") {
    const line = ((clock * 1.15) % 2.4) - 1.2;
    const d = Math.exp(-(((v - line) / 0.09) ** 2)) * 0.45 * ease;
    if (d > 0.04) sink(d, 52 * d, 255 * d, 168 * d);
  } else if (wave === "bloom") {
    const d = (Math.exp(-Math.abs(u - v) * 32) * Math.exp(-radius * 1.4) + Math.exp(-Math.abs(u + v) * 32) * Math.exp(-radius * 1.4)) * (0.65 + 0.35 * Math.sin(clock * 6)) * ease;
    if (d > 0.06) sink(d, 255 * d, 232 * d, 116 * d);
  } else if (wave === "alarm") {
    const d = Math.exp(-(((radius - 0.85) / 0.14) ** 2)) * (0.5 + 0.5 * Math.sin(clock * 12)) * 0.72 * ease;
    if (d > 0.05) sink(d, 255 * d, 56 * d, 28 * d);
  }
}

/** Mood-specific light overlays for the eye (avatar) nebula framing. */
function avatarWaveOverlay(
  mood: LivingMoodSpec,
  clock: number,
  radius: number,
  angle: number,
  radarAngle: number,
  ease: number,
  sink: WaveSink,
): void {
  const wave = mood.wave;
  if (wave === "radar") {
    const da = ((angle - radarAngle + Math.PI) % (Math.PI * 2)) - Math.PI;
    const d = (da > -0.45 && da < 0.08 ? Math.exp(-(da * da) / 0.055) : 0) * 0.95 * ease;
    if (d > 0.05) sink(d, 48 * d, 248 * d, 224 * d);
  } else if (wave === "sonar" || wave === "voice") {
    const age = (clock * (wave === "voice" ? 1.85 : 0.9)) % 1.15;
    const d = Math.exp(-(((radius - age) / 0.05) ** 2)) * (1 - age / 1.2) * 0.95 * ease;
    if (d > 0.05) {
      if (wave === "voice") sink(d, 255 * d, 212 * d, 88 * d);
      else sink(d, 52 * d, 242 * d, 255 * d);
    }
  }
}
