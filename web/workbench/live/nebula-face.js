import { computeCommuningState, getCommuneCamera } from "./nebula/communing.js";
import { evaluateNebulaCell } from "./nebula/field.js";
import {
  CLASSIC_CUSTOM_HEX, PALETTE_PRESETS, applyPaletteToPhaseParams, lerpAvatarTheme, resolveAvatarTheme,
} from "./nebula/palettes.js";
import {
  PERSONA_ORDER, PHASE_META, PHASE_PARAMS, clamp, clonePhaseParams, computeAutonomousGaze,
  computeBlinkFactor, computeSpeechEnvelope, lerp, lerpPhaseParams,
} from "./nebula/phases.js";
import { DEFAULT_SATELLITE_COUNT, computeSatelliteInteraction, computeSatellites } from "./nebula/satellites.js";

/** Faraday's moods, as the art's phases. Talking is shown on top of any of them. */
export const PHASE_FOR_MOOD = Object.freeze({
  alert: "overheating",
  concerned: "melancholy",
  speaking: "idle",
  working: "thinking",
  thinking: "thinking",
  listening: "wonder",
  pleased: "excited",
  idle: "idle",
  sleeping: "sleeping",
});

const STORAGE_KEY = "faraday.live.face";
const PALETTE_KEY = "faraday.live.palette";
const EXPRESSION_MS = 6_000;
const FRAME_MS = 1000 / 30;
const TARGET_MS = 24;
const MAX_CELLS = 16_000;
const FONT_PX = 14;

/** Larger cells when frames are slow, smaller again when there is room. */
export function adaptScale(scale, frameMs) {
  if (frameMs > TARGET_MS * 1.3) return Math.min(4, scale * Math.min(1.25, Math.sqrt(frameMs / TARGET_MS)));
  if (frameMs < TARGET_MS * 0.5) return Math.max(1, scale * 0.97);
  return scale;
}

export function gridFor(
  width,
  height,
  scale,
  { fontPx = FONT_PX, minCellW = 5.5, minCellH = 9.5 } = {},
) {
  let font = Math.max(2.5, Number(fontPx) || FONT_PX) * scale;
  const floorW = Math.max(1.5, Number(minCellW) || 5.5);
  const floorH = Math.max(2.5, Number(minCellH) || 9.5);
  const cellOf = (size) => ({ cellW: Math.max(floorW, size * 0.62), cellH: Math.max(floorH, size * 1.06) });
  let cell = cellOf(font);
  let cols = Math.ceil(width / cell.cellW);
  let rows = Math.ceil(height / cell.cellH);
  while (cols * rows > MAX_CELLS) {
    font *= 1.08;
    cell = cellOf(font);
    cols = Math.ceil(width / cell.cellW);
    rows = Math.ceil(height / cell.cellH);
  }
  return { font, cols, rows, ...cell };
}

function attempt(action, fallback = null) {
  try {
    return action();
  } catch {
    return fallback;
  }
}

/** Draws the owner's ASCII art, driven by what Faraday is really doing. */
export class NebulaFace {
  constructor(canvas, {
    reducedMotion = globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches,
    autostart = true,
    storage = attempt(() => globalThis.localStorage),
    persist = true,
    persona = null,
    fontPx = FONT_PX,
    minCellW = 5.5,
    minCellH = 9.5,
  } = {}) {
    this.canvas = canvas;
    this.context = canvas?.getContext?.("2d", { alpha: false }) || null;
    this.persist = Boolean(persist);
    this.storage = this.persist ? storage : null;
    this.gridOpts = { fontPx, minCellW, minCellH };
    this.reducedMotion = Boolean(reducedMotion);
    const kept = this.persist ? attempt(() => this.storage?.getItem(STORAGE_KEY)) : null;
    const chosen = PERSONA_ORDER.includes(persona) ? persona : PERSONA_ORDER.includes(kept) ? kept : "nebula";
    this.persona = chosen;
    this.fromPersona = chosen;
    this.morph = 1;
    this.mood = "idle";
    this.level = 0;
    this.talkBlend = 0;
    this.communing = false;
    this.communeBlend = 0;
    this.time = 0;
    this.last = 0;
    this.lastDraw = 0;
    this.dirty = false;
    this.frameMs = FRAME_MS;
    this.scale = 1;
    this.frame = 0;
    this.gaze = { x: 0, y: 0 };
    this.pointer = { x: 0, y: 0, until: 0 };
    this.ripples = [];
    this.expression = { phase: "", until: 0 };
    this.palette = "classic";
    this.custom = { ...CLASSIC_CUSTOM_HEX };
    const saved = attempt(() => JSON.parse(this.storage?.getItem(PALETTE_KEY)));
    this.setPalette(saved?.id, saved?.custom);
    this.params = clonePhaseParams(this.phaseParams("idle"));
    this.theme = resolveAvatarTheme(this.palette, this.custom);
    this.state = null;
    this.onMove = (event) => this.look(event);
    this.onDown = (event) => this.touch(event);
    this.onVisibility = () => (globalThis.document?.hidden ? this.pause() : this.resume());
    this.resize = this.resize.bind(this);
    this.tick = this.tick.bind(this);
    this.resize();
    canvas?.addEventListener?.("pointermove", this.onMove);
    canvas?.addEventListener?.("pointerdown", this.onDown);
    if (autostart) {
      globalThis.addEventListener?.("resize", this.resize);
      if (globalThis.ResizeObserver) {
        this.sizes = new globalThis.ResizeObserver(this.resize);
        this.sizes.observe(canvas);
      }
      globalThis.document?.addEventListener?.("visibilitychange", this.onVisibility);
      this.resume();
    }
  }

  phaseParams(phase) {
    return applyPaletteToPhaseParams(phase, PHASE_PARAMS[phase], this.palette, this.custom);
  }

  _wakeForChange() {
    this.dirty = true;
    this.lastDraw = 0;
    if (!this.frame && this.context && this.state) {
      this.step(globalThis.performance?.now?.() || 0);
    }
  }

  setMood(mood) {
    if (!PHASE_FOR_MOOD[mood]) return;
    this.mood = mood;
    this._wakeForChange();
  }

  /** 0 to 1 from the sound being played. Zero is silence. */
  setSpeechLevel(level) {
    const value = Number(level);
    this.level = Number.isFinite(value) ? clamp(value, 0, 1) : 0;
  }

  setPersona(persona) {
    if (!PERSONA_ORDER.includes(persona) || persona === this.persona) return;
    this.fromPersona = this.persona;
    this.persona = persona;
    this.morph = Number.isFinite(this.frameMs) ? 0 : 1;
    attempt(() => this.storage?.setItem(STORAGE_KEY, persona));
    this._wakeForChange();
  }

  /** One of the art's palettes, or "custom" with three hex colours. Anything else is ignored. */
  setPalette(id, custom = {}) {
    if (id !== "custom" && !Object.hasOwn(PALETTE_PRESETS, String(id))) return;
    if (id === "custom") {
      for (const name of Object.keys(CLASSIC_CUSTOM_HEX)) {
        if (/^#[0-9a-f]{6}$/i.test(String(custom?.[name]))) this.custom[name] = custom[name];
      }
    }
    this.palette = id;
    if (!Number.isFinite(this.frameMs)) {
      this.theme = resolveAvatarTheme(this.palette, this.custom);
    }
    attempt(() => this.storage?.setItem(PALETTE_KEY, JSON.stringify({ id, custom: this.custom })));
    this._wakeForChange();
  }

  /** Show a feeling for a few seconds, then go back to what Faraday is doing. */
  express(phase) {
    if (!Object.hasOwn(PHASE_PARAMS, String(phase))) return;
    this.expression = { phase, until: this.time + EXPRESSION_MS / 1000 };
    this._wakeForChange();
  }

  /** Faraday is working with another tool. */
  setCommuning(on) {
    this.communing = Boolean(on);
    this._wakeForChange();
  }

  toEye(event) {
    const box = this.canvas.getBoundingClientRect();
    const scale = Math.max(1, Math.min(this.width * 0.41, this.height * 0.385));
    return {
      x: (event.clientX - box.left - this.width * 0.5) / scale,
      y: (event.clientY - box.top - this.height * 0.47) / scale,
    };
  }

  look(event) {
    const { x, y } = this.toEye(event);
    this.pointer = { x: clamp(x * 0.14, -0.18, 0.18), y: clamp(y * 0.11, -0.11, 0.11), until: this.time + 2.6 };
  }

  touch(event) {
    const { x, y } = this.toEye(event);
    const camera = getCommuneCamera(this.communeBlend);
    this.ripples.push({
      x: (x - camera.avatarOffsetX) * camera.zoom,
      y: (y - camera.avatarOffsetY) * camera.zoom,
      startTime: this.time,
      strength: 1,
    });
    this.ripples = this.ripples.slice(-6);
    this.look(event);
  }

  resize() {
    if (!this.canvas) return;
    const box = this.canvas.getBoundingClientRect();
    this.width = Math.max(1, box.width);
    this.height = Math.max(1, box.height);
    this.ratio = Math.min(globalThis.devicePixelRatio || 1, 2);
    this.canvas.width = Math.floor(this.width * this.ratio);
    this.canvas.height = Math.floor(this.height * this.ratio);
    this.dirty = true;
    this.lastDraw = 0; // resizing clears the picture, so draw once even when standing still
    if (this.context) {
      if (this.state) this.paint();
      else if (!this.frame) this.step(globalThis.performance?.now?.() || 0);
    }
  }

  resume() {
    if (this.frame || globalThis.document?.hidden) return;
    this.last = 0;
    this.frame = globalThis.requestAnimationFrame?.(this.tick) || 0;
  }

  pause() {
    if (this.frame) globalThis.cancelAnimationFrame?.(this.frame);
    this.frame = 0;
  }

  destroy() {
    this.pause();
    this.sizes?.disconnect();
    globalThis.removeEventListener?.("resize", this.resize);
    globalThis.document?.removeEventListener?.("visibilitychange", this.onVisibility);
    this.canvas?.removeEventListener?.("pointermove", this.onMove);
    this.canvas?.removeEventListener?.("pointerdown", this.onDown);
  }

  setRate(fps) {
    const rate = Number(fps);
    if (!Number.isFinite(rate) || rate < 0) this.frameMs = FRAME_MS;
    else if (rate === 0) this.frameMs = Infinity;
    else this.frameMs = 1000 / Math.min(60, rate);
  }

  tick(now) {
    this.frame = globalThis.requestAnimationFrame?.(this.tick) || 0;
    if (!this.dirty && this.lastDraw && now - this.lastDraw < this.frameMs - 2) return;
    this.dirty = false;
    this.lastDraw = now;
    const started = performance.now();
    this.step(now);
    this.scale = adaptScale(this.scale, performance.now() - started);
  }

  /** Advance to `now` (milliseconds) and draw one frame. */
  step(now) {
    const dt = clamp(this.last ? (now - this.last) / 1000 : 0.016, 0.001, 0.25);
    this.last = now;
    this.time += dt;
    // A fault or a question is never hidden by a feeling.
    const plain = !["alert", "concerned", "listening"].includes(this.mood);
    const phase = plain && this.time < this.expression.until ? this.expression.phase : PHASE_FOR_MOOD[this.mood];
    const ease = (rate) => 1 - Math.exp(-dt * rate);
    this.params = lerpPhaseParams(this.params, this.phaseParams(phase), ease(2.55));
    this.theme = lerpAvatarTheme(this.theme, resolveAvatarTheme(this.palette, this.custom), ease(4.5));
    if (this.morph < 1) {
      this.morph = Math.min(1, this.morph + dt * (this.reducedMotion ? 1.8 : 0.68));
      if (this.morph >= 1) this.fromPersona = this.persona;
    }
    const settle = (value, target, rate) => {
      const next = lerp(value, target, ease(rate));
      return Math.abs(next - target) < 0.002 ? target : next;
    };
    const talking = this.level > 0;
    this.talkBlend = settle(this.talkBlend, talking ? 1 : 0, 7.5);
    this.communeBlend = settle(this.communeBlend, this.communing ? 1 : 0, 4.2);
    const speech = { ...computeSpeechEnvelope(this.time, phase, this.talkBlend), level: this.level };
    const communing = computeCommuningState(this.time, this.communeBlend, phase, this.reducedMotion);
    const satellites = computeSatellites(this.time, DEFAULT_SATELLITE_COUNT, phase, this.reducedMotion);
    const interaction = computeSatelliteInteraction(this.time, satellites, phase, null);
    this.moveGaze(phase, communing, interaction, ease);
    this.ripples = this.ripples.filter((ripple) => this.time - ripple.startTime <= 3.2);
    const sparky = this.persona === "sparky" ? this.morph : this.fromPersona === "sparky" ? 1 - this.morph : 0;
    this.state = {
      time: this.time, phase, persona: this.persona, fromPersona: this.fromPersona,
      morphProgress: this.morph, personaMorph: sparky, isTalking: talking, talkBlend: this.talkBlend,
      isCommuning: this.communing, communeBlend: this.communeBlend, communing, speech,
      params: this.params, glyphRamp: PHASE_META[phase].glyphRamp, gazeX: this.gaze.x, gazeY: this.gaze.y,
      blinkFactor: computeBlinkFactor(this.time, phase), ripples: this.ripples, satellites,
      satelliteInteraction: interaction, themeColors: this.theme, reducedMotion: this.reducedMotion,
    };
    this.paint();
  }

  moveGaze(phase, communing, interaction, ease) {
    let target = computeAutonomousGaze(this.time, this.params, phase);
    if (communing) {
      target = {
        x: lerp(target.x, communing.targetGazeX, communing.blend * 0.88),
        y: lerp(target.y, communing.targetGazeY, communing.blend * 0.88),
      };
    }
    if (interaction) {
      target = {
        x: lerp(target.x, interaction.targetGazeX, interaction.focusStrength),
        y: lerp(target.y, interaction.targetGazeY, interaction.focusStrength),
      };
    }
    const following = this.time < this.pointer.until;
    if (following) target = this.pointer;
    const amount = ease(following ? 5.5 : interaction ? 4.4 : communing ? 3.2 : 2);
    this.gaze = { x: lerp(this.gaze.x, target.x, amount), y: lerp(this.gaze.y, target.y, amount) };
  }

  paint() {
    const ctx = this.context;
    if (!ctx) return;
    const { width, height } = this;
    const colour = ({ r, g, b }, alpha = 1) => `rgba(${Math.round(r)}, ${Math.round(g)}, ${Math.round(b)}, ${alpha})`;
    ctx.setTransform(this.ratio, 0, 0, this.ratio, 0, 0);
    ctx.fillStyle = colour(this.params.palette.bg);
    ctx.fillRect(0, 0, width, height);
    const centreX = width * 0.5;
    const centreY = height * 0.47;
    const radius = Math.max(1, Math.min(width * 0.41, height * 0.385));
    const camera = getCommuneCamera(this.communeBlend);
    const x = centreX + camera.avatarOffsetX * radius;
    const y = centreY + camera.avatarOffsetY * radius;
    const glow = ctx.createRadialGradient(x, y, (radius * 0.08) / camera.zoom, x, y, (radius * 1.5) / camera.zoom);
    glow.addColorStop(0, colour(this.params.palette.iris, 0.12));
    glow.addColorStop(0.42, colour(this.params.palette.midSwirl, 0.085));
    glow.addColorStop(0.74, colour(this.params.palette.outerNebula, 0.055));
    glow.addColorStop(1, "rgba(5, 7, 12, 0)");
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, width, height);
    const { font, cols, rows, cellW, cellH } = gridFor(width, height, this.scale, this.gridOpts);
    ctx.font = `500 ${font.toFixed(2)}px "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    let last = "";
    for (let row = 0; row < rows; row += 1) {
      const py = (row + 0.5) * cellH;
      const ny = (py - centreY) / radius;
      for (let col = 0; col < cols; col += 1) {
        const px = (col + 0.5) * cellW;
        const cell = evaluateNebulaCell((px - centreX) / radius, ny, col, row, this.state);
        if (!cell) continue;
        const fill = `rgba(${(cell.r >> 2) << 2},${(cell.g >> 2) << 2},${(cell.b >> 2) << 2},${Math.round(cell.alpha * 20) / 20})`;
        if (fill !== last) {
          ctx.fillStyle = fill;
          last = fill;
        }
        ctx.fillText(cell.char, px, py);
      }
    }
  }
}
