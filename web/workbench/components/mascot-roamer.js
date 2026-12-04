/* The roaming mascot: one full-window canvas that never takes a click.
 *
 * It forms from particles, drifts and bobs, dissolves and forms again somewhere
 * else, sometimes follows the pointer at a distance and sometimes gets startled
 * and tucks in behind a card. Every few hundred milliseconds it measures the
 * page's buttons and links. It only stands in free space and it erases itself
 * over any control, so it can never hide one.
 *
 * Cost: one canvas, requestAnimationFrame capped near 30 frames a second, and no
 * frames at all while the tab is hidden or the mascot is not shown. With reduced
 * motion there is no loop: a single still emblem is drawn.
 */
import { spriteCells, spriteSize } from "./mascot-art.js";
import {
  createParticles, findFreeBox, nextPhase, phaseDuration, pickBehaviour, prefersReducedMotion, settleParticles, stepParticles,
} from "./mascot-motion.js";

const FONT_PX = 9;
const CELL = { w: 5.6, h: 9.6 };
const FRAME_MS = 33;
const SCAN_MS = 250;
const INTERACTIVE = 'button, a[href], input, select, textarea, summary, [role="button"], [role="tab"], [role="menuitem"], [role="slider"], [tabindex]:not([tabindex="-1"])';
const CARDS = "section, article, aside, .fa-dash-kpi, [class*='card'], [class*='panel']";

function rectOf(element) {
  const r = element.getBoundingClientRect();
  return { x: r.left, y: r.top, width: r.width, height: r.height };
}

function visible(rect, viewport) {
  return rect.width > 2 && rect.height > 2 && rect.x < viewport.width && rect.y < viewport.height && rect.x + rect.width > 0 && rect.y + rect.height > 0;
}

export class MascotRoamer {
  constructor({ document = globalThis.document, window = globalThis, rng = Math.random } = {}) {
    this.doc = document;
    this.win = window;
    this.rng = rng;
    this.canvas = null;
    this.context = null;
    this.mascot = "nebula";
    this.appReducedMotion = false;
    this.shown = false;
    this.pinned = false;
    this.particles = [];
    this.phase = "gone";
    this.phaseUntil = 0;
    this.phaseStart = 0;
    this.origin = { x: 0, y: 0 };
    this.home = null;
    this.hideCard = null;
    this.behaviourUntil = 0;
    this.cursor = null;
    this.previousCursor = null;
    this.lastCursorAt = 0;
    this.obstacles = [];
    this.cards = [];
    this.lastScan = -Infinity;
    this.lastBehaviour = 0;
    this.frameId = 0;
    this.lastFrame = 0;
    this.destroyed = false;
    this.ignore = null;
    this.onVisibility = () => this.#syncLoop();
    this.onResize = () => this.#resize();
    this.onPointer = (event) => {
      const now = event.timeStamp || Date.now();
      this.previousCursor = this.cursor;
      this.cursor = { x: event.clientX, y: event.clientY };
      this.lastCursorAt = now;
      this.cursorDt = Math.max(0.016, (now - (this.prevAt || now - 16)) / 1000);
      this.prevAt = now;
    };
  }

  get supported() {
    return Boolean(this.doc?.body && this.doc.createElement);
  }

  get reducedMotion() {
    return prefersReducedMotion(this.win, this.appReducedMotion);
  }

  #ensureCanvas() {
    if (this.canvas || !this.supported) return Boolean(this.canvas);
    const canvas = this.doc.createElement("canvas");
    if (typeof canvas.getContext !== "function") return false;
    const context = canvas.getContext("2d");
    if (!context) return false;
    canvas.className = "fa-mascot-roamer";
    canvas.setAttribute("aria-hidden", "true");
    canvas.setAttribute("data-mascot-roamer", "");
    this.doc.body.appendChild(canvas);
    this.canvas = canvas;
    this.context = context;
    this.win.addEventListener?.("resize", this.onResize);
    this.doc.addEventListener?.("visibilitychange", this.onVisibility);
    this.win.addEventListener?.("pointermove", this.onPointer, { passive: true });
    this.#resize();
    return true;
  }

  #resize() {
    if (!this.canvas) return;
    this.viewport = { width: this.win.innerWidth || 1280, height: this.win.innerHeight || 800 };
    this.canvas.width = this.viewport.width;
    this.canvas.height = this.viewport.height;
    this.lastScan = -Infinity;
    if (this.reducedMotion || this.phase === "idle") this.#drawStillIfNeeded();
  }

  /**
   * @param {{ mascot?: string, reducedMotion?: boolean, shown?: boolean, pinned?: boolean, ignore?: Element | null }} next
   */
  update({ mascot = "nebula", reducedMotion = false, shown = true, pinned = false, ignore = null } = {}) {
    if (this.destroyed) return;
    this.mascot = ["nebula", "buddy", "vesper"].includes(mascot) ? mascot : "nebula";
    this.appReducedMotion = Boolean(reducedMotion);
    this.shown = Boolean(shown);
    this.pinned = Boolean(pinned);
    this.ignore = ignore;
    if (!this.shown) {
      this.#stopLoop();
      this.#clear();
      if (this.canvas) this.canvas.style.display = "none";
      return;
    }
    if (!this.#ensureCanvas()) return;
    this.canvas.style.display = "";
    // Rebuild whenever the drawn persona is not the chosen one, even if it was chosen while hidden.
    if (this.builtFor !== this.mascot || !this.particles.length) this.#rebuild();
    this.lastScan = -Infinity;
    if (this.reducedMotion) {
      this.#stopLoop();
      this.#drawStillIfNeeded(true);
    } else {
      if (this.phase === "idle" && this.stillDrawn) {
        this.stillDrawn = false;
      }
      this.#syncLoop();
    }
  }

  #size() {
    const { cols, rows } = spriteSize(this.mascot);
    return { width: Math.ceil(cols * CELL.w) + 8, height: Math.ceil(rows * CELL.h) + 8 };
  }

  #rebuild() {
    this.builtFor = this.mascot;
    this.particles = createParticles(spriteCells(this.mascot), { x: 0, y: 0, width: this.viewport.width, height: this.viewport.height }, this.rng);
    this.phase = "gone";
    this.phaseStart = 0;
    this.phaseUntil = 0;
    this.home = null;
  }

  #scan(now) {
    if (now - this.lastScan < SCAN_MS) return;
    this.lastScan = now;
    const viewport = this.viewport;
    const obstacles = [];
    const cards = [];
    const skip = (el) => el === this.canvas || (this.ignore && this.ignore.contains?.(el) && this.ignore !== el);
    for (const el of this.doc.querySelectorAll(INTERACTIVE)) {
      if (obstacles.length > 240) break;
      if (skip(el)) continue;
      const rect = rectOf(el);
      if (visible(rect, viewport)) obstacles.push(rect);
    }
    for (const el of this.doc.querySelectorAll(CARDS)) {
      if (cards.length > 40) break;
      if (skip(el)) continue;
      const rect = rectOf(el);
      if (visible(rect, viewport) && rect.width > 140 && rect.height > 90 && rect.width < viewport.width * 0.8) cards.push(rect);
    }
    this.obstacles = obstacles;
    this.cards = cards;
  }

  /** The box the mascot occupies now, for placing a tip beside it. */
  get box() {
    const size = this.#size();
    return { x: this.origin.x - 4, y: this.origin.y - 4, ...size };
  }

  /** Find a free place for something else (the tip) next to the mascot. */
  freeBoxFor(size, prefer = null) {
    this.#scan(this.win.performance?.now?.() ?? Date.now());
    const mascotBox = this.box;
    const blockers = [...this.obstacles, mascotBox];
    return findFreeBox(size, blockers, this.viewport, prefer || { x: mascotBox.x + mascotBox.width + size.width / 2, y: mascotBox.y }, { step: 16 });
  }

  #choosePlace(prefer = null) {
    const size = this.#size();
    const anywhere = prefer || { x: this.viewport.width * (0.2 + this.rng() * 0.7), y: this.viewport.height * (0.15 + this.rng() * 0.7) };
    return findFreeBox(size, this.obstacles, this.viewport, anywhere, { step: 20 });
  }

  #enter(phase, now) {
    this.phase = phase;
    this.phaseStart = now;
    this.phaseUntil = now + phaseDuration(phase, this.rng) * 1000;
    if (phase === "forming") {
      const spot = this.#choosePlace();
      if (!spot) {
        this.phase = "gone";
        this.phaseUntil = now + 1500;
        return;
      }
      this.home = { x: spot.x + 4, y: spot.y + 4 };
      this.origin = { ...this.home };
      this.hideCard = null;
      // Re-scatter so the form-up is visible.
      for (const p of this.particles) {
        p.x = this.origin.x + (this.rng() - 0.5) * 320;
        p.y = this.origin.y + (this.rng() - 0.5) * 240;
        p.vx = 0;
        p.vy = 0;
        p.alpha = 0;
      }
    }
  }

  #behave(now) {
    if (this.pinned || this.phase !== "idle" || now - this.lastBehaviour < 100) return;
    this.lastBehaviour = now;
    if (this.behaviourUntil && now < this.behaviourUntil) return;
    if (this.behaviourUntil) {
      this.behaviourUntil = 0;
      this.hideCard = null;
      const spot = this.#choosePlace();
      if (spot) this.home = { x: spot.x + 4, y: spot.y + 4 };
    }
    if (!this.cursor || now - this.lastCursorAt > 1200) return;
    const result = pickBehaviour({
      cursor: this.cursor, previous: this.previousCursor, dt: this.cursorDt || 0.05, mascot: this.box,
      cards: this.cards, obstacles: this.obstacles, viewport: this.viewport, rng: this.rng,
    });
    if (!result.kind) return;
    this.home = { x: result.box.x + 4, y: result.box.y + 4 };
    this.behaviourUntil = now + (result.kind === "hide" ? 2600 : 4500 + this.rng() * 2000);
    this.hideCard = result.kind === "hide" ? this.cards.find((card) => card.x < result.box.x + result.box.width && card.x + card.width > result.box.x && card.y < result.box.y + result.box.height && card.y + card.height > result.box.y) || null : null;
  }

  #frame(now) {
    this.frameId = 0;
    if (this.destroyed || !this.shown || this.doc.hidden) return;
    this.frameId = this.win.requestAnimationFrame((t) => this.#frame(t));
    if (now - this.lastFrame < FRAME_MS) return;
    const dt = this.lastFrame ? (now - this.lastFrame) / 1000 : FRAME_MS / 1000;
    this.lastFrame = now;
    this.#scan(now);
    if (this.phase === "gone" && now >= this.phaseUntil) this.#enter("forming", now);
    else if (this.phase !== "gone" && now >= this.phaseUntil && !(this.pinned && this.phase === "idle")) this.#enter(nextPhase(this.phase), now);
    if (this.phase === "idle" || this.phase === "forming") {
      this.#behave(now);
      if (this.home) {
        const ease = 1 - Math.exp(-dt * (this.behaviourUntil ? 2.6 : 1.2));
        this.origin.x += (this.home.x - this.origin.x) * ease;
        this.origin.y += (this.home.y - this.origin.y) * ease;
      }
      // A page change that put a control under the mascot: leave, then return elsewhere.
      const box = this.box;
      if (this.phase === "idle" && !this.pinned && this.obstacles.some((o) => o.x < box.x + box.width && o.x + o.width > box.x && o.y < box.y + box.height && o.y + o.height > box.y && !this.hideCard)) {
        this.#enter("dissolving", now);
      }
    }
    stepParticles(this.particles, { phase: this.phase, dt, origin: this.origin, cell: CELL, time: now / 1000 });
    this.#draw();
  }

  #clear() {
    this.context?.clearRect(0, 0, this.canvas?.width || 0, this.canvas?.height || 0);
  }

  #draw() {
    const ctx = this.context;
    if (!ctx) return;
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    ctx.font = `${FONT_PX}px "JetBrains Mono", ui-monospace, monospace`;
    ctx.textBaseline = "top";
    for (const p of this.particles) {
      if (p.alpha < 0.03) continue;
      ctx.globalAlpha = p.alpha * 0.92;
      ctx.fillStyle = p.colour;
      ctx.fillText(p.ch, p.x, p.y);
    }
    ctx.globalAlpha = 1;
    // Never over a control, and behind a card when hiding.
    for (const o of this.obstacles) ctx.clearRect(o.x - 3, o.y - 3, o.width + 6, o.height + 6);
    if (this.hideCard) ctx.clearRect(this.hideCard.x, this.hideCard.y, this.hideCard.width, this.hideCard.height);
  }

  #drawStillIfNeeded(force = false) {
    if (!this.canvas || !this.shown) return;
    this.#scan(this.win.performance?.now?.() ?? Date.now());
    if (this.stillDrawn && !force) {
      this.#draw();
      return;
    }
    const spot = this.#choosePlace({ x: 90, y: this.viewport.height - 120 });
    if (!spot) {
      this.#clear();
      return;
    }
    this.origin = { x: spot.x + 4, y: spot.y + 4 };
    this.phase = "idle";
    settleParticles(this.particles, this.origin, CELL);
    this.stillDrawn = true;
    this.#draw();
  }

  #stopLoop() {
    if (this.frameId) this.win.cancelAnimationFrame?.(this.frameId);
    this.frameId = 0;
    this.lastFrame = 0;
  }

  #syncLoop() {
    if (this.destroyed || !this.shown || this.reducedMotion) {
      this.#stopLoop();
      return;
    }
    if (this.doc.hidden) {
      this.#stopLoop();
      return;
    }
    if (!this.frameId) this.frameId = this.win.requestAnimationFrame((t) => this.#frame(t));
  }

  destroy() {
    this.destroyed = true;
    this.#stopLoop();
    this.win.removeEventListener?.("resize", this.onResize);
    this.win.removeEventListener?.("pointermove", this.onPointer);
    this.doc.removeEventListener?.("visibilitychange", this.onVisibility);
    this.canvas?.remove?.();
    this.canvas = null;
  }
}
