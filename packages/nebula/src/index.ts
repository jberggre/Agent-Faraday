// The God's Eye Nebula as ASCII code art. Pure TypeScript, no DOM or Node
// dependency. Ported from the old terminal HUD so the CLI and the web UI show
// the same blue/orange eye.

import type { NebulaMood } from "./mood.ts";
import { normalizeNebulaMood } from "./mood.ts";

export { NEBULA_MOODS, normalizeNebulaMood } from "./mood.ts";
export type { NebulaMood } from "./mood.ts";

export type NebulaColorDepth = "truecolor" | "256" | "16" | "plain";

export interface NebulaCell {
  glyph: string;
  rgb: [number, number, number];
}

export interface NebulaFrame {
  width: number;
  height: number;
  mood: NebulaMood;
  cells: NebulaCell[][];
}

export interface NebulaOptions {
  width?: number;
  height?: number;
  seed?: number;
  scale?: number;
  mood?: NebulaMood;
}

export interface NebulaRenderOptions {
  colorDepth?: NebulaColorDepth;
  reducedMotion?: boolean;
}

export const NEBULA_RAMP = " .`',:;-~=+<>*/{}%#@";
export const NEBULA_STAR_GLYPHS = [".", "+", "*"] as const;

export const NEBULA_STOPS: ReadonlyArray<readonly [number, readonly [number, number, number]]> = [
  [0.0, [60, 180, 196]],
  [0.38, [88, 196, 188]],
  [0.5, [255, 214, 150]],
  [0.62, [255, 125, 40]],
  [0.8, [214, 58, 40]],
  [1.05, [132, 30, 42]],
  [1.7, [60, 14, 30]],
];

const ALERT_RED: readonly [number, number, number] = [236, 48, 36];
const WHITE_HOT: readonly [number, number, number] = [255, 255, 236];
const STAR_BLUE: readonly [number, number, number] = [178, 214, 255];
const TEX_A = 256;
const TEX_R = 48;
const TEX_REACH = 1.7;
const TONE_K = 2.3;

interface MoodSpec {
  spin: number;
  chaos: number;
  gain: number;
  flare: number;
  horizon: number;
  tremble: number;
  lid: number;
}

const MOODS: Record<NebulaMood, MoodSpec> = {
  idle: { spin: 0.42, chaos: 0.34, gain: 0.92, flare: 0.36, horizon: 0.16, tremble: 0, lid: 0.04 },
  listening: { spin: 0.78, chaos: 0.38, gain: 0.98, flare: 0.32, horizon: 0.22, tremble: 0, lid: 0 },
  thinking: { spin: 1.7, chaos: 0.95, gain: 1.02, flare: 0.52, horizon: 0.18, tremble: 0, lid: 0.2 },
  coding: { spin: 1.25, chaos: 0.62, gain: 1.0, flare: 0.28, horizon: 0.15, tremble: 0, lid: 0.12 },
  speaking: { spin: 1.25, chaos: 0.55, gain: 1.06, flare: 0.72, horizon: 0.2, tremble: 0, lid: 0 },
  verifying: { spin: 2.2, chaos: 0.8, gain: 0.96, flare: 0.16, horizon: 0.15, tremble: 0, lid: 0.16 },
  sleeping: { spin: 0.12, chaos: 0.08, gain: 0.9, flare: 0.22, horizon: 0.12, tremble: 0, lid: 0.62 },
  alert: { spin: 2.6, chaos: 1.25, gain: 1.1, flare: 0.92, horizon: 0.24, tremble: 1, lid: 0.32 },
};

function clamp(value: number, low = 0, high = 1): number {
  return Math.max(low, Math.min(high, value));
}

function smooth(t: number): number {
  const x = clamp(t);
  return x * x * (3 - 2 * x);
}

function hash01(a: number, b: number, seed: number): number {
  let n = ((Math.imul(a, 73856093) ^ Math.imul(b, 19349663) ^ Math.imul(seed, 83492791)) >>> 0) & 0xffffffff;
  n = (Math.imul(n ^ (n >>> 13), 1274126177) >>> 0) & 0xffffffff;
  return ((n ^ (n >>> 16)) & 0xffff) / 65535;
}

function valueNoisePeriodic(u: number, v: number, period: number, seed: number): number {
  const iu = Math.floor(u);
  const iv = Math.floor(v);
  let fu = u - iu;
  let fv = v - iv;
  fu = fu * fu * (3 - 2 * fu);
  fv = fv * fv * (3 - 2 * fv);
  const a0 = ((iu % period) + period) % period;
  const a1 = (a0 + 1) % period;
  const n00 = hash01(a0, iv, seed);
  const n10 = hash01(a1, iv, seed);
  const n01 = hash01(a0, iv + 1, seed);
  const n11 = hash01(a1, iv + 1, seed);
  const top = n00 + (n10 - n00) * fu;
  const bottom = n01 + (n11 - n01) * fu;
  return top + (bottom - top) * fv;
}

const TEXTURE_CACHE = new Map<number, { fil: Uint8Array; knots: Uint8Array }>();

function filamentTexture(seed: number): { fil: Uint8Array; knots: Uint8Array } {
  const cached = TEXTURE_CACHE.get(seed);
  if (cached) return cached;
  const fil = new Uint8Array(TEX_A * TEX_R);
  for (let ri = 0; ri < TEX_R; ri++) {
    const rv = (ri / TEX_R) * 7;
    for (let ai = 0; ai < TEX_A; ai++) {
      const au = ai / TEX_A;
      const warp = valueNoisePeriodic(au * 5, rv * 0.6, 5, seed + 101) - 0.5;
      const u = au + 0.07 * warp;
      let total = 0;
      let amp = 1;
      let norm = 0;
      for (let octave = 0; octave < 4; octave++) {
        const period = 14 * 2 ** octave;
        total += amp * valueNoisePeriodic(u * period, rv * (1.6 * 2 ** octave), period, seed + octave * 17);
        norm += amp;
        amp *= 0.55;
      }
      const value = smooth((total / norm - 0.3) / 0.45);
      fil[ri * TEX_A + ai] = Math.floor(value * 63);
    }
  }
  const knots = new Uint8Array(TEX_A);
  for (let ai = 0; ai < TEX_A; ai++) {
    const roll = hash01(ai, 7, seed + 55);
    if (roll > 0.8) knots[ai] = Math.floor(Math.min(1, (roll - 0.8) / 0.2) * 63);
  }
  const result = { fil, knots };
  TEXTURE_CACHE.set(seed, result);
  return result;
}

function stopColour(rho: number): [number, number, number] {
  const stops = NEBULA_STOPS;
  if (rho <= stops[0][0]) return [...stops[0][1]] as [number, number, number];
  for (let i = 0; i < stops.length - 1; i++) {
    const [r0, c0] = stops[i];
    const [r1, c1] = stops[i + 1];
    if (rho <= r1) {
      const t = (rho - r0) / (r1 - r0);
      return [
        c0[0] + (c1[0] - c0[0]) * t,
        c0[1] + (c1[1] - c0[1]) * t,
        c0[2] + (c1[2] - c0[2]) * t,
      ];
    }
  }
  return [...stops[stops.length - 1][1]] as [number, number, number];
}

function scaleRgb(rgb: readonly [number, number, number], k: number): [number, number, number] {
  return [Math.min(255, Math.floor(rgb[0] * k)), Math.min(255, Math.floor(rgb[1] * k)), Math.min(255, Math.floor(rgb[2] * k))];
}

function lerpRgb(a: readonly [number, number, number], b: readonly [number, number, number], t: number): [number, number, number] {
  const x = clamp(t);
  return [
    Math.floor(a[0] + (b[0] - a[0]) * x),
    Math.floor(a[1] + (b[1] - a[1]) * x),
    Math.floor(a[2] + (b[2] - a[2]) * x),
  ];
}

interface Lattice {
  sx: number;
  sy: number;
  radius: number;
  active: number[];
  a0: number[];
  a2: number[];
  rrow: number[];
  wrot: number[];
  rho: number[];
  ring1: number[];
  ring2: number[];
  cavity: number[];
  halo: number[];
  knotW: number[];
  base: Array<[number, number, number]>;
  stars: number[];
  heroes: Array<[number, number, number]>;
  tone: number[];
}

export class Nebula {
  readonly width: number;
  readonly height: number;
  readonly seed: number;
  readonly scale: number;
  mood: NebulaMood;
  clock = 0;
  phase = 0;
  energy = 0.15;
  kick = 0;
  attention = 0;
  ripples: number[] = [];
  private readonly lattice: Lattice;
  private readonly fil: Uint8Array;
  private readonly knots: Uint8Array;

  constructor(options: NebulaOptions = {}) {
    this.width = Math.max(8, Math.floor(options.width ?? 88));
    this.height = Math.max(4, Math.floor(options.height ?? 28));
    this.seed = options.seed ?? 7;
    this.scale = options.scale ?? 0.5;
    this.mood = options.mood ?? "idle";
    const texture = filamentTexture(this.seed);
    this.fil = texture.fil;
    this.knots = texture.knots;
    this.lattice = this.buildLattice();
  }

  private buildLattice(): Lattice {
    const width = this.width;
    const pixelsH = this.height * 2;
    const sx = Math.floor(width / 2);
    const sy = 2 * Math.floor(this.height / 2);
    const radius = Math.max(4, (this.scale * Math.min(width, pixelsH)) / 2);
    const c1 = Math.cos(-0.35);
    const s1 = Math.sin(-0.35);
    const c2 = Math.cos(0.6);
    const s2 = Math.sin(0.6);
    const edgeX = Math.max(3, width * 0.1);
    const edgeY = Math.max(3, pixelsH * 0.1);
    const lattice: Lattice = {
      sx,
      sy,
      radius,
      active: [],
      a0: [],
      a2: [],
      rrow: [],
      wrot: [],
      rho: [],
      ring1: [],
      ring2: [],
      cavity: [],
      halo: [],
      knotW: [],
      base: [],
      stars: [],
      heroes: [],
      tone: [],
    };
    const twoPi = Math.PI * 2;
    for (let py = 0; py < pixelsH; py++) {
      for (let px = 0; px < width; px++) {
        const dx = (px - sx) / radius;
        const dy = (py - sy) / radius;
        const u1 = dx * c1 + dy * s1;
        const v1 = (-dx * s1 + dy * c1) / 0.92;
        const rho = Math.hypot(u1, v1);
        const ox = dx - 0.05;
        const oy = dy + 0.04;
        const u2 = ox * c2 + oy * s2;
        const v2 = (-ox * s2 + oy * c2) / 0.8;
        const rho2 = Math.hypot(u2, v2);
        const fade = Math.min(smooth(Math.min(px, width - 1 - px) / edgeX), smooth(Math.min(py, pixelsH - 1 - py) / edgeY));
        const ring1 = Math.exp(-(((rho - 0.68) / 0.13) ** 2)) * fade;
        const ring2 = 0.4 * Math.exp(-(((rho2 - 0.92) / 0.11) ** 2)) * fade;
        const cavity = 0.1 * Math.exp(-((rho / 0.5) ** 4)) * fade;
        const halo = 0.085 * Math.exp(-(((rho - 1.18) / 0.3) ** 2)) * fade;
        const knot = 0.55 * Math.exp(-(((rho - 0.53) / 0.06) ** 2)) * fade;
        if (ring1 + ring2 + cavity + halo + knot < 0.004) continue;
        const idx = py * width + px;
        const angle = ((Math.atan2(v1, u1) % twoPi) + twoPi) % twoPi;
        const angle2 = ((Math.atan2(v2, u2) % twoPi) + twoPi) % twoPi;
        lattice.active.push(idx);
        lattice.a0.push(Math.floor((angle / twoPi) * TEX_A) % TEX_A);
        lattice.a2.push((Math.floor((angle2 / twoPi) * TEX_A) + Math.floor(TEX_A / 3)) % TEX_A);
        lattice.rrow.push(Math.min(TEX_R - 1, Math.floor((rho / TEX_REACH) * TEX_R)) * TEX_A);
        lattice.wrot.push(((0.1 + 0.14 / (rho + 0.35)) * TEX_A) / twoPi);
        lattice.rho.push(rho);
        lattice.ring1.push(ring1);
        lattice.ring2.push(ring2);
        lattice.cavity.push(cavity);
        lattice.halo.push(halo);
        lattice.knotW.push(knot);
        lattice.base.push(stopColour(rho));
      }
    }
    for (let row = 0; row < this.height; row++) {
      for (let col = 0; col < width; col++) {
        const roll = hash01(col, row, this.seed);
        lattice.stars.push(roll < 0.03 ? roll : 0);
        if (hash01(col, row, this.seed + 9) < 0.0015 && lattice.heroes.length < 6) {
          lattice.heroes.push([col, row, 0.55 + 0.45 * hash01(col, row, this.seed + 3)]);
        }
      }
    }
    for (let i = 0; i < 256; i++) lattice.tone.push(1 - Math.exp(-TONE_K * (i / 255) * 3));
    return lattice;
  }

  setMood(mood: string): void {
    const next = normalizeNebulaMood(mood);
    if (next !== this.mood) {
      this.mood = next;
      this.attention = Math.min(1, this.attention + 0.12);
    }
  }

  update(dt: number): void {
    const step = Math.min(Math.max(dt, 0), 0.25);
    this.clock += step;
    const spec = MOODS[this.mood];
    const hot = this.mood === "thinking" || this.mood === "speaking" || this.mood === "alert" || this.mood === "verifying";
    const target = hot ? 0.95 : 0.15;
    this.energy += (target - this.energy) * Math.min(1, step * 3);
    this.kick *= Math.exp(-step * 2.4);
    this.attention *= Math.exp(-step * 0.8);
    this.phase += spec.spin * (0.7 + 0.55 * this.energy + 1.2 * this.kick + 0.16 * this.attention) * step;
    const cutoff = this.clock - 2.6;
    if (this.ripples.length > 0 && this.ripples[0] < cutoff) {
      this.ripples = this.ripples.filter((at) => at >= cutoff);
    }
  }

  private renderImage(): { rgb: Array<[number, number, number]>; bright: number[] } {
    const t = this.clock;
    const spec = MOODS[this.mood];
    const n = this.width * this.height * 2;
    const rgb: Array<[number, number, number]> = new Array(n).fill(null).map(() => [0, 0, 0] as [number, number, number]);
    const bright: number[] = new Array(n).fill(0);
    const breath = 1 + 0.06 * Math.sin((t * 2 * Math.PI) / 9);
    let gain = spec.gain * breath * (1 - 0.8 * spec.lid) * (1 + 0.15 * this.kick + 0.1 * this.attention);
    if (spec.tremble) gain *= 1 + 0.1 * spec.tremble * Math.sin(t * 23) * Math.sin(t * 7);
    const ringW = gain * (0.8 + 0.4 * spec.flare);
    const cavW = gain * (1.2 - 0.4 * spec.flare);
    const knotW = gain * (0.7 + 0.6 * spec.chaos);
    const contrast = 1.1 + 0.6 * spec.chaos;
    const flut = Array.from({ length: 64 }, (_, i) => clamp(0.5 + (i / 63 - 0.5) * contrast));
    const heat = 0.55 * spec.tremble;
    const ripples = this.ripples.filter((at) => t - at >= 0 && t - at <= 2.6).map((at) => t - at);
    const sweep = this.mood === "verifying" ? Math.floor(((t * 0.45) % 1) * TEX_A) : null;
    const l = this.lattice;
    for (let k = 0; k < l.active.length; k++) {
      const shift = Math.floor(l.wrot[k] * this.phase);
      const ai = (((l.a0[k] - shift) % TEX_A) + TEX_A) % TEX_A;
      const row = l.rrow[k];
      const f = flut[this.fil[row + ai]];
      const f2 = flut[this.fil[row + ((((l.a2[k] - shift) % TEX_A) + TEX_A) % TEX_A)]];
      let d =
        l.cavity[k] * cavW * (0.65 + 0.35 * f) +
        l.ring1[k] * ringW * (0.22 + 0.95 * f) +
        l.ring2[k] * ringW * (0.1 + 0.9 * f2) +
        l.halo[k] * gain * (0.55 + 0.45 * f2) +
        l.knotW[k] * knotW * (this.knots[ai] / 63);
      if (ripples.length > 0) {
        const rho = l.rho[k];
        for (const age of ripples) {
          const wave = 0.15 + age * 0.55;
          d += 0.45 * gain * Math.exp(-(((rho - wave) / 0.07) ** 2)) * Math.exp(-age * 1.15);
        }
      }
      if (sweep !== null) {
        let gap = Math.abs(ai - sweep);
        gap = Math.min(gap, TEX_A - gap);
        if (gap < 24) d += 0.45 * l.ring1[k] * (1 - gap / 24);
      }
      if (d <= 0.002) continue;
      const level = l.tone[Math.min(255, Math.floor(d * 85))];
      let base = l.base[k];
      if (heat) base = lerpRgb(base, ALERT_RED, heat);
      const idx = l.active[k];
      rgb[idx] = [Math.floor(base[0] * level), Math.floor(base[1] * level), Math.floor(base[2] * level)];
      bright[idx] = level;
    }
    // White dwarf and its small glow.
    const pulse = 0.88 + 0.12 * Math.sin(t * 1.7) * (0.6 + spec.horizon);
    const dim = 1 - 0.6 * spec.lid;
    const pixelsH = this.height * 2;
    for (const oy of [-1, 0, 1]) {
      for (const ox of [-1, 0, 1]) {
        const x = l.sx + ox;
        const y = l.sy + oy;
        if (x < 0 || x >= this.width || y < 0 || y >= pixelsH) continue;
        const share = ox === 0 && oy === 0 ? 1 : ox === 0 || oy === 0 ? 0.3 : 0.12;
        const k = share * pulse * dim;
        const idx = y * this.width + x;
        rgb[idx] = lerpRgb(rgb[idx], WHITE_HOT, k);
        bright[idx] = Math.max(bright[idx], k);
      }
    }
    return { rgb, bright };
  }

  frame(): NebulaFrame {
    const { rgb, bright } = this.renderImage();
    const w = this.width;
    const topGlyph = NEBULA_RAMP.length - 1;
    const cells: NebulaCell[][] = [];
    for (let row = 0; row < this.height; row++) {
      const line: NebulaCell[] = [];
      const upper = 2 * row * w;
      const lower = upper + w;
      for (let col = 0; col < w; col++) {
        const la = bright[upper + col];
        const lb = bright[lower + col];
        const level = 0.6 * Math.max(la, lb) + 0.4 * Math.min(la, lb);
        const index = Math.min(topGlyph, Math.floor(level * topGlyph + 0.35));
        if (index <= 0) {
          line.push({ glyph: " ", rgb: [0, 0, 0] });
          continue;
        }
        const source = la >= lb ? rgb[upper + col] : rgb[lower + col];
        const peak = Math.max(la, lb, 1e-6);
        const lift = (0.4 + 0.6 * level) / peak;
        line.push({
          glyph: NEBULA_RAMP[index],
          rgb: [Math.min(255, Math.floor(source[0] * lift)), Math.min(255, Math.floor(source[1] * lift)), Math.min(255, Math.floor(source[2] * lift))],
        });
      }
      cells.push(line);
    }
    // Stars behind the gas.
    const t = this.clock;
    const sky = 0.06;
    const starDim = 1 - 0.5 * MOODS[this.mood].lid;
    for (let idx = 0; idx < this.lattice.stars.length; idx++) {
      const star = this.lattice.stars[idx];
      if (!star) continue;
      const row = Math.floor(idx / w);
      const col = idx % w;
      const gas = Math.max(bright[2 * row * w + col], bright[(2 * row + 1) * w + col]);
      if (gas > sky) continue;
      const phase = star * 997;
      const speed = 0.5 + star * 60;
      const pulse = 0.5 + 0.5 * Math.sin(t * speed + phase);
      const glint = 0.5 + 0.5 * Math.sin(t * speed * 2.3 + phase * 1.7);
      const twinkle = 0.3 + 0.7 * pulse * (0.55 + 0.45 * glint);
      const glyph = star < 0.006 ? (twinkle > 0.5 ? "+" : ".") : ".";
      const k = star < 0.006 ? 0.95 : 0.55;
      cells[row][col] = { glyph, rgb: scaleRgb(lerpRgb(STAR_BLUE, WHITE_HOT, star < 0.006 ? 0.3 : 0.1), k * twinkle * starDim) };
    }
    for (const [col, row, strength] of this.lattice.heroes) {
      const gas = Math.max(bright[2 * row * w + col], bright[(2 * row + 1) * w + col]);
      if (gas > sky) continue;
      const twinkle = 0.55 + 0.45 * Math.sin(t * (1.1 + strength) + col * 0.7 + row * 1.3);
      cells[row][col] = { glyph: "*", rgb: scaleRgb(WHITE_HOT, (0.55 + 0.45 * strength) * twinkle * starDim) };
      for (const dc of [-1, 1]) {
        const x = col + dc;
        if (x >= 0 && x < w && cells[row][x].glyph === " ") {
          cells[row][x] = { glyph: ".", rgb: scaleRgb(WHITE_HOT, 0.35 * strength * twinkle * starDim) };
        }
      }
    }
    // The white dwarf is a star mark, not a gas glyph.
    const dwarf = bright[this.lattice.sy * w + this.lattice.sx];
    cells[Math.floor(this.lattice.sy / 2)][this.lattice.sx] = { glyph: "*", rgb: scaleRgb(WHITE_HOT, Math.max(0.45, dwarf)) };
    return { width: this.width, height: this.height, mood: this.mood, cells };
  }
}

function ansi256(rgb: readonly [number, number, number]): string {
  const r = Math.round((rgb[0] / 255) * 5);
  const g = Math.round((rgb[1] / 255) * 5);
  const b = Math.round((rgb[2] / 255) * 5);
  return `\x1b[38;5;${16 + 36 * r + 6 * g + b}m`;
}

function ansi16(rgb: readonly [number, number, number]): string {
  const bright = Math.max(rgb[0], rgb[1], rgb[2]) > 150;
  const r = rgb[0] > 110 ? 1 : 0;
  const g = rgb[1] > 110 ? 1 : 0;
  const b = rgb[2] > 110 ? 1 : 0;
  const code = (bright ? 90 : 30) + (r ? 1 : 0) + (g ? 2 : 0) + (b ? 4 : 0);
  return `\x1b[${code}m`;
}

function colourCode(rgb: readonly [number, number, number], depth: NebulaColorDepth): string {
  if (depth === "plain") return "";
  if (depth === "16") return ansi16(rgb);
  if (depth === "256") return ansi256(rgb);
  return `\x1b[38;2;${rgb[0]};${rgb[1]};${rgb[2]}m`;
}

export function renderNebulaLines(frame: NebulaFrame, options: NebulaRenderOptions = {}): string[] {
  const depth = options.colorDepth ?? "truecolor";
  if (depth === "plain") return frame.cells.map((row) => row.map((cell) => cell.glyph).join(""));
  return frame.cells.map((row) => {
    let out = "";
    let last = "";
    for (const cell of row) {
      if (cell.glyph === " ") {
        out += " ";
        continue;
      }
      const code = colourCode(cell.rgb, depth);
      if (code !== last) {
        out += code;
        last = code;
      }
      out += cell.glyph;
    }
    return `${out}\x1b[0m`;
  });
}

export function renderNebulaText(frame: NebulaFrame, options: NebulaRenderOptions = {}): string {
  return renderNebulaLines(frame, options).join("\n");
}

export function nebulaFrame(options: NebulaOptions & { time?: number; reducedMotion?: boolean } = {}): NebulaFrame {
  const nebula = new Nebula(options);
  if (options.reducedMotion) {
    nebula.clock = 0;
    nebula.phase = 0;
  } else if (options.time !== undefined) {
    nebula.clock = Math.max(0, options.time);
    nebula.phase = nebula.clock * MOODS[nebula.mood].spin;
  }
  return nebula.frame();
}

export function renderNebula(options: NebulaOptions & { time?: number } & NebulaRenderOptions = {}): string {
  return renderNebulaText(nebulaFrame(options), options);
}

export function nebulaMoodForStatus(status: string): NebulaMood {
  return normalizeNebulaMood(status);
}

export * from "./living.ts";
