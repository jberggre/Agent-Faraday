import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { defaultAvatarCharset } from "./avatarDefaults.ts";
import {
  LivingNebula,
  MORPH_DURATION_MS,
  livingGlyphSize,
  livingMoodFor,
  measureLivingCell,
  normalizeNebulaMood,
  parseLivingPersona,
} from "@faraday/nebula";
import type {
  LivingCellMetrics,
  LivingCharset,
  LivingFraming,
  LivingPointer,
  LivingSettings,
  NebulaMood,
  NebulaPersona,
} from "@faraday/nebula";

// The living ASCII engine (ported from the Faraday Living ASCII Studio) draws
// every mark on a HiDPI canvas: particles of gas rendered as directional ASCII
// glyphs or braille sub-cells, with per-mood colour, waves, flares and morphs.
const FRAME_MS = 1000 / 30;
const INACTIVE_POINTER: LivingPointer = { active: false, wx: 0, wy: 0, vx: 0, vy: 0, down: false, strength: 0 };

const PERSONA_NAME: Record<NebulaPersona, string> = {
  nebula: "Faraday nebula",
  sparky: "Sparky",
  vesper: "Vesper",
};

export type NebulaMarkView = "stage" | "companion";

export function usePageVisible(): boolean {
  const [visible, setVisible] = useState(() => typeof document === "undefined" || document.visibilityState !== "hidden");
  useEffect(() => {
    const onChange = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  return visible;
}

function usePrefersReducedMotion(): boolean {
  const query = "(prefers-reduced-motion: reduce)";
  const [reduced, setReduced] = useState(() => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const media = window.matchMedia(query);
    const onChange = () => setReduced(media.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

let measureContext: CanvasRenderingContext2D | null | undefined;

function cellMetrics(glyphSize: number, charset: LivingCharset): LivingCellMetrics {
  if (measureContext === undefined) {
    measureContext = null;
    if (typeof document !== "undefined") {
      measureContext = document.createElement("canvas").getContext("2d");
    }
  }
  if (measureContext) {
    const measured = measureLivingCell(measureContext, glyphSize, charset);
    if (measured.cellW > 0 && measured.cellH > 0) return measured;
  }
  // Headless fallback: JetBrains Mono advances 0.6em per glyph.
  const glyphPx = livingGlyphSize(glyphSize);
  const advance = glyphPx * 0.6;
  const braille = charset === "braille";
  return {
    glyphPx,
    cellW: braille ? Math.max(4.5, advance * 0.92) : Math.max(3.6, advance * 0.98),
    cellH: braille ? Math.max(8, glyphPx * 1.15) : Math.max(5.5, glyphPx * 1.12),
  };
}

function defaultParticles(compact: boolean, cells: number): number {
  if (compact) return Math.min(2400, Math.max(1200, Math.round(cells * 1.1)));
  return Math.min(3200, Math.max(1200, Math.round(cells * 1.05)));
}

function currentDpr(): number {
  return typeof window === "undefined" ? 1 : Math.min(2, window.devicePixelRatio || 1);
}

export interface NebulaMarkProps {
  /** Grid width in glyph cells. */
  width?: number;
  /** Grid height in glyph cells. */
  height?: number;
  mood?: string;
  persona?: string;
  reducedMotion?: boolean;
  fontPx?: number;
  transparent?: boolean;
  label?: string;
  className?: string;
  /** Nebula framing. "auto" picks hero on stage and the eye avatar in companion view. */
  framing?: LivingFraming | "auto";
  /** Glyph engine. "auto" uses the per-persona default in avatarDefaults.ts. */
  charset?: LivingCharset | "auto";
  view?: NebulaMarkView;
  particles?: number;
  /** Plasma glow behind the glyphs, 0..1.2. */
  glow?: number;
  /** React to the pointer with a particle field and click swirls. */
  interactive?: boolean;
  seed?: number;
}

/**
 * The living ASCII avatar. Sizes are in glyph cells at `fontPx`; the canvas is
 * sized from the engine's own cell metrics so the art is pixel-crisp on HiDPI
 * displays. Persona changes run a counterclockwise swirl morph (2.3 s) exactly
 * like the studio; reduced motion snaps instead and holds a still frame.
 */
export function NebulaMark({
  width = 12,
  height = 4,
  mood,
  persona = "nebula",
  reducedMotion = false,
  fontPx,
  transparent = false,
  label,
  className = "",
  framing = "auto",
  charset = "auto",
  view = "stage",
  particles,
  glow,
  interactive = false,
  seed = 42,
}: NebulaMarkProps) {
  const resolvedMood: NebulaMood = normalizeNebulaMood(mood);
  const livingMood = livingMoodFor(resolvedMood);
  const target = parseLivingPersona(persona);
  const systemReduced = usePrefersReducedMotion();
  const reduced = reducedMotion || systemReduced;
  const visible = usePageVisible();
  const [fontEpoch, setFontEpoch] = useState(0);
  const [morphing, setMorphing] = useState(false);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const engineRef = useRef<LivingNebula | null>(null);
  const sizeRef = useRef({ cssW: 0, cssH: 0, dpr: 0 });
  const pointerRef = useRef<LivingPointer>({ active: false, wx: 0, wy: 0, vx: 0, vy: 0, down: false, strength: 0 });

  const w = Math.max(4, Math.floor(width));
  const h = Math.max(2, Math.floor(height));
  const resolvedFontPx = fontPx ?? (w >= 110 ? 7 : w >= 60 ? 6.5 : 6);
  const compact = view === "companion";
  const resolvedCharset: LivingCharset = charset !== "auto" ? charset : defaultAvatarCharset(target);
  const resolvedFraming: LivingFraming = target !== "nebula" ? "hero" : framing !== "auto" ? framing : compact ? "avatar" : "hero";
  const resolvedParticles = particles ?? defaultParticles(compact, w * h);
  const resolvedGlow = glow ?? (compact ? 0.42 : 0.45);

  const metrics = useMemo(() => cellMetrics(resolvedFontPx, resolvedCharset), [resolvedFontPx, resolvedCharset, fontEpoch]);

  const config = useMemo<LivingSettings>(
    () => ({
      form: target,
      framing: resolvedFraming,
      charset: resolvedCharset,
      mood: livingMood,
      particles: resolvedParticles,
      glyphSize: resolvedFontPx,
      glowIntensity: resolvedGlow,
      morphDuration: MORPH_DURATION_MS / 1000,
      paused: reduced,
      compact,
      transparentBg: transparent,
      reducedMotion: reduced,
    }),
    [target, resolvedFraming, resolvedCharset, livingMood, resolvedParticles, resolvedFontPx, resolvedGlow, reduced, compact, transparent],
  );
  const configRef = useRef(config);
  configRef.current = config;

  // Web fonts can arrive after the first paint; re-measure once they are ready.
  useEffect(() => {
    if (typeof document === "undefined") return;
    const fonts = (document as Document & { fonts?: FontFaceSet }).fonts;
    if (!fonts) return;
    let alive = true;
    const bump = () => {
      if (alive) setFontEpoch((n) => n + 1);
    };
    if (fonts.status === "loading") void fonts.ready.then(bump).catch(() => {});
    fonts.addEventListener("loadingdone", bump);
    return () => {
      alive = false;
      fonts.removeEventListener("loadingdone", bump);
    };
  }, []);

  // Keep the backing store in step with the cell grid, DPR and window resizes.
  const resizeCanvas = () => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const cssW = w * metrics.cellW;
    const cssH = h * metrics.cellH;
    const dpr = currentDpr();
    const pixelW = Math.max(1, Math.round(cssW * dpr));
    const pixelH = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== pixelW || canvas.height !== pixelH) {
      canvas.width = pixelW;
      canvas.height = pixelH;
    }
    canvas.style.width = `${cssW}px`;
    sizeRef.current = { cssW, cssH, dpr };
    engineRef.current?.resetMetrics();
  };

  useLayoutEffect(() => {
    resizeCanvas();
  }, [w, h, metrics.cellW, metrics.cellH, fontEpoch]);

  useEffect(() => {
    if (seed === 42) return;
    engineRef.current = null;
  }, [seed]);

  useEffect(() => {
    const onResize = () => {
      if (sizeRef.current.dpr !== currentDpr()) {
        resizeCanvas();
        drawRef.current(0.016, true);
      }
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  // Pointer field: the gas is pushed aside by the cursor, and a held button swirls it.
  useEffect(() => {
    const p = pointerRef.current;
    if (!interactive || reduced) {
      p.active = false;
      p.down = false;
      p.strength = 0;
      return;
    }
    const onMove = (event: PointerEvent) => {
      const engine = engineRef.current;
      const canvas = canvasRef.current;
      if (!engine || !canvas) return;
      const cfg = configRef.current;
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const { wx, wy } = engine.getWorldCoords(event.clientX, event.clientY, rect, {
        charset: cfg.charset,
        compact: cfg.compact ?? false,
        form: cfg.form,
        framing: cfg.framing,
      });
      if (!p.active) {
        p.wx = wx;
        p.wy = wy;
        p.vx = 0;
        p.vy = 0;
        p.active = true;
      } else {
        p.vx = (wx - p.wx) * 0.5;
        p.vy = (wy - p.wy) * 0.5;
        p.wx = wx;
        p.wy = wy;
      }
      p.down = event.buttons !== 0;
    };
    const onUp = () => {
      p.down = false;
    };
    const onLeave = () => {
      p.active = false;
      p.down = false;
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerdown", onMove, { passive: true });
    window.addEventListener("pointerup", onUp, { passive: true });
    window.addEventListener("pointercancel", onUp, { passive: true });
    document.documentElement.addEventListener("pointerleave", onLeave);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerdown", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      document.documentElement.removeEventListener("pointerleave", onLeave);
      p.active = false;
      p.down = false;
    };
  }, [interactive, reduced]);

  const draw = (dt: number, snap = false) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const cfg = configRef.current;
    let engine = engineRef.current;
    if (!engine) {
      engine = new LivingNebula(cfg.form, cfg.framing, cfg.particles, seed);
      engineRef.current = engine;
    } else if (snap) {
      engine.jumpTo(cfg.form, cfg.framing);
    } else if (cfg.form !== engine.form || cfg.framing !== engine.framing) {
      engine.morphTo(cfg.form, cfg.framing);
    }
    let { cssW, cssH } = sizeRef.current;
    if (cssW <= 0 || cssH <= 0) {
      resizeCanvas();
      ({ cssW, cssH } = sizeRef.current);
      if (cssW <= 0 || cssH <= 0) return;
    }
    ctx.setTransform(canvas.width / cssW, 0, 0, canvas.height / cssH, 0, 0);
    let pointer: LivingPointer;
    if (interactive && !reduced) {
      const p = pointerRef.current;
      const want = p.active ? (p.down ? 1.45 : 0.85) : 0;
      p.strength += (want - p.strength) * 0.16;
      p.vx *= 0.82;
      p.vy *= 0.82;
      if (!p.active && p.strength < 0.001) {
        p.strength = 0;
        p.vx = 0;
        p.vy = 0;
      }
      pointer = p;
    } else {
      pointer = INACTIVE_POINTER;
    }
    // Trim a hair off the CSS box so cell counts are exact despite float rounding.
    const stats = engine.stepAndRender(ctx, Math.max(0.5, cssW - 0.02), Math.max(0.5, cssH - 0.02), dt, cfg, pointer);
    if (stats.isMorphing !== morphingRef.current) {
      morphingRef.current = stats.isMorphing;
      setMorphing(stats.isMorphing);
    }
  };
  const drawRef = useRef(draw);
  drawRef.current = draw;
  const morphingRef = useRef(false);

  // Animation loop (30 fps cap). Reduced motion renders one still frame per change.
  const configKey = `${resolvedMood}|${target}|${resolvedFraming}|${resolvedCharset}|${resolvedFontPx}|${resolvedParticles}|${resolvedGlow}|${compact}|${transparent}|${w}x${h}|${metrics.cellW}|${metrics.cellH}|${fontEpoch}|${seed}`;
  useLayoutEffect(() => {
    if (reduced) {
      drawRef.current(0, true);
      return;
    }
    if (!visible) return;
    let raf = 0;
    let lastTs = performance.now();
    let lastPaint = 0;
    const tick = (ts: number) => {
      raf = window.requestAnimationFrame(tick);
      if (ts - lastPaint < FRAME_MS) return;
      const dt = Math.min(0.05, Math.max(0.001, (ts - lastTs) / 1000));
      lastTs = ts;
      lastPaint = ts;
      drawRef.current(dt);
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [visible, reduced, configKey]);

  const accessible = label ?? `${PERSONA_NAME[target]}, ${resolvedMood}`;
  return (
    <span
      className={`fa-nebula is-canvas ${className}`}
      role="img"
      aria-label={accessible}
      title={accessible}
      data-mood={resolvedMood}
      data-persona={target}
      data-charset={resolvedCharset}
      data-framing={resolvedFraming}
      data-morphing={morphing ? "true" : "false"}
      data-reduced-motion={reduced ? "true" : "false"}
    >
      <canvas ref={canvasRef} className="fa-nebula-canvas" aria-hidden="true" />
    </span>
  );
}

