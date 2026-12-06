/* The roaming mascot: one full-window canvas behind the app shell that never
 * takes a click.
 *
 * Mascots perch in the open left/right wings beside the centered active view,
 * never popping up over center text or controls. Their eyes follow the cursor,
 * they shyly duck behind the edge of the center stage when approached, and
 * periodically flow as a continuous ribbon of particles behind the screen to
 * another wing perch.
 *
 * Cost: one canvas, requestAnimationFrame capped near 30 frames a second, and no
 * frames at all while the tab is hidden or the mascot is turned off. With
 * reduced motion there is no loop: a single still emblem is drawn in a wing.
 */
import { spriteCells, spriteSize } from "./mascot-art.js";
import {
  boxesOverlap,
  computeGaze,
  computeWings,
  createParticles,
  findFreeBox,
  findWingSpot,
  phaseDuration,
  pickBehaviour,
  prefersReducedMotion,
  settleParticles,
  stepParticles,
} from "./mascot-motion.js";

const FONT_PX = 9;
const CELL = { w: 5.6, h: 9.6 };
const FRAME_MS = 33;
const SCAN_MS = 250;
const MIN_WING_WIDTH = 104;
const INTERACTIVE =
  'button, a[href], input, select, textarea, summary, [role="button"], [role="tab"], [role="menuitem"], [role="slider"], [tabindex]:not([tabindex="-1"])';
const STAGE_SELECTORS =
  ".fa-hero-wrap, .fa-app-conversation, .fa-app-composer-wrap, .fa-connections-hub, .fa-auto-page, .fa-dash-page, .fa-app-trust-card";

function rectOf(element) {
  const r = element.getBoundingClientRect();
  return { x: r.left, y: r.top, width: r.width, height: r.height };
}

function visible(rect, viewport) {
  return (
    rect.width > 2 &&
    rect.height > 2 &&
    rect.x < viewport.width &&
    rect.y < viewport.height &&
    rect.x + rect.width > 0 &&
    rect.y + rect.height > 0
  );
}

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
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
    this.phase = "perched";
    this.phaseUntil = 0;
    this.phaseStart = 0;
    this.origin = { x: 0, y: 0 };
    this.fromOrigin = null;
    this.home = null;
    this.side = "right";
    this.scale = 1;
    this.gaze = { x: 0, y: 0 };
    this.peeking = false;
    this.peekUntil = 0;
    this.peekReturnHome = null;
    this.shyCooldownUntil = 0;
    this.viewport = {
      width: window?.innerWidth || 1280,
      height: window?.innerHeight || 800,
    };
    this.wings = null;
    this.stage = null;
    this.chromeRects = [];
    this.cursor = null;
    this.previousCursor = null;
    this.lastCursorAt = 0;
    this.obstacles = [];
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
    this.onPointerDown = (event) => {
      if (this.destroyed || !this.shown || this.reducedMotion || this.pinned || !this.home || this.phase !== "perched") {
        return;
      }
      if (event.target?.closest?.(INTERACTIVE)) return;
      const x = Number(event.clientX);
      const y = Number(event.clientY);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const box = this.box;
      if (x >= box.x && x <= box.x + box.width && y >= box.y && y <= box.y + box.height) {
        this.#disperseFrom(x, y, event.timeStamp || (this.win.performance?.now?.() ?? Date.now()));
      }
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
    this.win.addEventListener?.("pointerdown", this.onPointerDown, { passive: true });
    this.#resize();
    return true;
  }

  #resize() {
    if (!this.canvas) return;
    this.viewport = { width: this.win.innerWidth || 1280, height: this.win.innerHeight || 800 };
    this.canvas.width = this.viewport.width;
    this.canvas.height = this.viewport.height;
    this.lastScan = -Infinity;
    if (this.reducedMotion || this.phase === "perched") this.#drawStillIfNeeded();
  }

  /**
   * @param {{ mascot?: string, reducedMotion?: boolean, shown?: boolean, pinned?: boolean, ignore?: Element | null }} next
   */
  update({ mascot = "nebula", reducedMotion = false, shown = true, pinned = false, ignore = null } = {}) {
    if (this.destroyed) return;
    this.mascot = ["nebula", "sparky", "vesper"].includes(mascot) ? mascot : "nebula";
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
      if (this.stillDrawn) {
        this.stillDrawn = false;
      }
      this.#syncLoop();
    }
  }

  #cell() {
    return { w: CELL.w * this.scale, h: CELL.h * this.scale };
  }

  #size() {
    const { cols, rows } = spriteSize(this.mascot);
    const cell = this.#cell();
    return { width: Math.ceil(cols * cell.w) + 8, height: Math.ceil(rows * cell.h) + 8 };
  }

  #rebuild() {
    const prev = this.particles;
    this.builtFor = this.mascot;
    const cells = spriteCells(this.mascot);
    const area = this.home
      ? { x: this.home.x - 40, y: this.home.y - 40, width: 180, height: 140 }
      : { x: 0, y: 0, width: this.viewport.width, height: this.viewport.height };
    this.particles = createParticles(cells, area, this.rng);
    if (prev.length) {
      const size = this.#size();
      const cx = (this.home ? this.home.x : this.origin.x) + size.width / 2;
      const cy = (this.home ? this.home.y : this.origin.y) + size.height / 2;
      this.particles.forEach((p, idx) => {
        const src = prev[idx % prev.length];
        p.x = src.x;
        p.y = src.y;
        p.alpha = Math.max(0.65, src.alpha || 0.78);
        const dx = p.x - cx;
        const dy = p.y - cy;
        const dist = Math.hypot(dx, dy) || 1;
        const swirl = 220 + 140 * this.rng();
        p.vx = (src.vx || 0) + (-dy / dist) * swirl;
        p.vy = (src.vy || 0) + (dx / dist) * swirl;
      });
    }
    const now = this.win.performance?.now?.() ?? Date.now();
    this.#scan(now);
    this.phase = "perched";
    this.fromOrigin = null;
    this.peeking = false;
    this.peekReturnHome = null;
    this.phaseStart = now;
    this.phaseUntil = now + phaseDuration("perched", this.rng) * 1000;
    if (!this.home) {
      const spot = this.#choosePlace();
      if (spot) {
        this.home = { x: spot.x + 4, y: spot.y + 4 };
        this.origin = { ...this.home };
        this.side = spot.side;
      }
    }
  }

  #scan(now) {
    if (now - this.lastScan < SCAN_MS && this.wings) return;
    this.lastScan = now;
    const viewport = this.viewport;
    const obstacles = [];
    const chromeRects = [];
    const skip = (el) => el === this.canvas || (this.ignore && this.ignore.contains?.(el) && this.ignore !== el);

    let leftEdge = 0;
    let rightEdge = viewport.width;
    let topEdge = 0;

    const sidebar = this.doc.querySelector?.(".fa-sidebar");
    if (sidebar && !skip(sidebar)) {
      const r = rectOf(sidebar);
      if (visible(r, viewport) && r.width > 12) {
        leftEdge = Math.max(leftEdge, r.x + r.width);
        chromeRects.push(r);
      }
    }
    const topbar = this.doc.querySelector?.(".fa-app-topbar");
    if (topbar && !skip(topbar)) {
      const r = rectOf(topbar);
      if (visible(r, viewport)) {
        topEdge = Math.max(topEdge, r.y + r.height);
        chromeRects.push(r);
      }
    }
    const drawer = this.doc.querySelector?.(".fa-app-changes");
    if (drawer && !skip(drawer)) {
      const r = rectOf(drawer);
      if (visible(r, viewport) && r.width > 12) {
        rightEdge = Math.min(rightEdge, r.x);
        chromeRects.push(r);
      }
    }

    const bounds = { left: leftEdge, right: rightEdge, top: topEdge, bottom: viewport.height };
    let minStageX = Infinity;
    let maxStageX = -Infinity;
    for (const el of this.doc.querySelectorAll?.(STAGE_SELECTORS) || []) {
      if (skip(el)) continue;
      const r = rectOf(el);
      if (!visible(r, viewport)) continue;
      minStageX = Math.min(minStageX, r.x);
      maxStageX = Math.max(maxStageX, r.x + r.width);
    }

    let stage;
    if (Number.isFinite(minStageX) && Number.isFinite(maxStageX) && maxStageX > minStageX) {
      const sx = Math.max(bounds.left, minStageX);
      const ex = Math.min(bounds.right, maxStageX);
      stage = {
        x: sx,
        y: bounds.top,
        width: Math.max(0, ex - sx),
        height: Math.max(0, bounds.bottom - bounds.top),
      };
    } else {
      const span = Math.max(0, bounds.right - bounds.left);
      stage = {
        x: bounds.left + span * 0.22,
        y: bounds.top,
        width: span * 0.56,
        height: Math.max(0, bounds.bottom - bounds.top),
      };
    }

    this.wings = computeWings({ viewport, bounds, stage });
    this.stage = this.wings.stage;
    this.chromeRects = chromeRects;

    const { cols } = spriteSize(this.mascot);
    const baseW = Math.ceil(cols * CELL.w) + 8;
    const maxWingW = Math.max(this.wings.left.width, this.wings.right.width);
    if (maxWingW >= baseW) {
      this.scale = 1;
    } else if (maxWingW >= MIN_WING_WIDTH) {
      this.scale = clamp((maxWingW - 12) / baseW, 0.58, 1);
    } else {
      this.scale = 0.72;
    }

    for (const el of this.doc.querySelectorAll?.(INTERACTIVE) || []) {
      if (obstacles.length > 240) break;
      if (skip(el)) continue;
      const rect = rectOf(el);
      if (visible(rect, viewport)) obstacles.push(rect);
    }
    this.obstacles = obstacles;
  }

  /** The box the mascot occupies now, for placing a tip beside it. */
  get box() {
    const size = this.#size();
    return { x: this.origin.x - 4, y: this.origin.y - 4, ...size };
  }

  /** Find a free place for something else (the tip) next to the mascot, preferring its wing. */
  freeBoxFor(size, prefer = null) {
    this.#scan(this.win.performance?.now?.() ?? Date.now());
    const mascotBox = this.box;
    const blockers = [...this.obstacles, ...this.chromeRects, mascotBox];
    const preferPos = prefer || {
      x: mascotBox.x + mascotBox.width / 2,
      y: mascotBox.y + mascotBox.height + size.height / 2 + 12,
    };
    const wingSpot = findWingSpot(size, this.wings, blockers, {
      preferSide: this.side,
      preferY: preferPos.y,
      step: 16,
    });
    if (wingSpot) return wingSpot;
    if (this.stage) {
      const outsideStage = findFreeBox(size, [...blockers, this.stage], this.viewport, preferPos, { step: 16 });
      if (outsideStage) return outsideStage;
    }
    return findFreeBox(size, blockers, this.viewport, preferPos, { step: 16 });
  }

  #choosePlace(preferSide = null, preferY = null, avoid = null) {
    if (!this.wings) return null;
    const maxWingW = Math.max(this.wings.left.width, this.wings.right.width);
    if (maxWingW < MIN_WING_WIDTH) return null;
    const size = this.#size();
    return findWingSpot(size, this.wings, this.obstacles, {
      preferSide,
      preferY,
      avoid,
      step: 16,
    });
  }

  #enter(phase, now) {
    this.peeking = false;
    this.peekReturnHome = null;
    if (phase === "flowing") {
      const nextSide = this.side === "left" ? "right" : "left";
      const wingH = Math.max(this.wings?.left.height || 0, this.wings?.right.height || 0);
      const preferY = (this.wings?.left.y || 0) + wingH * (0.2 + this.rng() * 0.6);
      const spot = this.#choosePlace(nextSide, preferY);
      if (!spot) {
        this.phase = "perched";
        this.phaseStart = now;
        this.phaseUntil = now + phaseDuration("perched", this.rng) * 1000;
        return;
      }
      this.fromOrigin = { ...this.origin };
      this.home = { x: spot.x + 4, y: spot.y + 4 };
      this.origin = { ...this.home };
      this.side = spot.side;
      this.phase = "flowing";
      this.phaseStart = now;
      this.phaseUntil = now + phaseDuration("flowing", this.rng) * 1000;
      return;
    }

    this.phase = "perched";
    this.fromOrigin = null;
    this.phaseStart = now;
    this.phaseUntil = now + phaseDuration("perched", this.rng) * 1000;
    if (!this.home) {
      const spot = this.#choosePlace();
      if (spot) {
        this.home = { x: spot.x + 4, y: spot.y + 4 };
        this.origin = { ...this.home };
        this.side = spot.side;
      }
    }
  }

  #disperseFrom(x, y, now) {
    this.#scan(now);
    const result = pickBehaviour({
      cursor: { x, y },
      mascot: { ...this.box, side: this.side },
      wings: this.wings,
      obstacles: this.obstacles,
      clicked: true,
      rng: this.rng,
    });
    for (const p of this.particles) {
      const dx = p.x - x;
      const dy = p.y - y;
      const dist = Math.hypot(dx, dy) || 1;
      const burst = 240 + 180 * this.rng();
      p.vx += (dx / dist) * burst - (dy / dist) * burst * 0.45;
      p.vy += (dy / dist) * burst + (dx / dist) * burst * 0.45;
    }
    this.peeking = false;
    this.peekReturnHome = null;
    this.shyCooldownUntil = now + 22000;
    if (result.kind === "disperse" && result.box) {
      this.fromOrigin = { ...this.origin };
      this.home = { x: result.box.x + 4, y: result.box.y + 4 };
      this.origin = { ...this.home };
      this.side = result.side;
      this.phase = "flowing";
      this.phaseStart = now;
      this.phaseUntil = now + phaseDuration("flowing", this.rng) * 1000;
    }
  }

  #behave(now) {
    if (this.pinned) {
      if (this.peeking) {
        if (this.peekReturnHome) this.home = { ...this.peekReturnHome };
        this.peeking = false;
        this.peekReturnHome = null;
      }
      return;
    }
    if (this.phase !== "perched" || now - this.lastBehaviour < 300) return;
    this.lastBehaviour = now;

    if (this.peeking) {
      const box = this.box;
      const mid = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
      const cursorAway = !this.cursor || now - this.lastCursorAt > 1200 || Math.hypot(this.cursor.x - mid.x, this.cursor.y - mid.y) > 220;
      if (now >= this.peekUntil || cursorAway) {
        this.peeking = false;
        if (this.peekReturnHome) this.home = { ...this.peekReturnHome };
        this.peekReturnHome = null;
        return;
      }
    }

    if (now < this.shyCooldownUntil && !this.peeking) return;
    if (!this.cursor || now - this.lastCursorAt > 1200 || !this.home) return;
    const result = pickBehaviour({
      cursor: this.cursor,
      previous: this.previousCursor,
      dt: this.cursorDt || 0.05,
      mascot: { ...this.box, side: this.side },
      wings: this.wings,
      obstacles: this.obstacles,
      peeking: this.peeking,
      rng: this.rng,
    });
    if (result.kind === "peek" && result.box) {
      if (!this.peeking) this.peekReturnHome = { ...this.home };
      this.peeking = true;
      this.peekUntil = now + 4500;
      this.shyCooldownUntil = now + 22000;
      this.home = { x: result.box.x + 4, y: result.box.y + 4 };
      return;
    }
    if (result.kind === "disperse" && result.box) {
      this.#disperseFrom(this.cursor.x, this.cursor.y, now);
    }
  }

  #boxOutOfWing(box) {
    if (!this.wings) return false;
    const wing = this.side === "left" ? this.wings.left : this.wings.right;
    if (!wing || wing.width < box.width || wing.height < box.height) return true;
    const insideWing =
      box.x >= wing.x - 4 &&
      box.x + box.width <= wing.x + wing.width + 4 &&
      box.y >= wing.y - 4 &&
      box.y + box.height <= wing.y + wing.height + 4;
    if (!insideWing) return true;
    return this.obstacles.some((o) => boxesOverlap(box, o, 4));
  }

  #frame(now) {
    this.frameId = 0;
    if (this.destroyed || !this.shown || this.doc.hidden) return;
    this.frameId = this.win.requestAnimationFrame((t) => this.#frame(t));
    if (now - this.lastFrame < FRAME_MS) return;
    const dt = this.lastFrame ? (now - this.lastFrame) / 1000 : FRAME_MS / 1000;
    this.lastFrame = now;
    this.#scan(now);

    if (!this.home) {
      const spot = this.#choosePlace();
      if (spot) {
        this.home = { x: spot.x + 4, y: spot.y + 4 };
        this.origin = { ...this.home };
        this.side = spot.side;
        this.phase = "perched";
        this.phaseStart = now;
        this.phaseUntil = now + phaseDuration("perched", this.rng) * 1000;
      }
    }

    if (this.phase === "perched" && now >= this.phaseUntil && !this.pinned && !this.peeking) {
      this.#enter("flowing", now);
    } else if (this.phase === "flowing" && now >= this.phaseUntil) {
      this.#enter("perched", now);
    }

    if (this.phase === "perched") {
      this.#behave(now);
      if (this.home) {
        const ease = 1 - Math.exp(-dt * (this.peeking ? 6.5 : 3.5));
        this.origin.x += (this.home.x - this.origin.x) * ease;
        this.origin.y += (this.home.y - this.origin.y) * ease;
      }
      if (!this.pinned && !this.peeking && this.home && this.#boxOutOfWing(this.box)) {
        const spot = this.#choosePlace();
        if (spot) {
          this.fromOrigin = { ...this.origin };
          this.home = { x: spot.x + 4, y: spot.y + 4 };
          this.origin = { ...this.home };
          this.side = spot.side;
          this.phase = "flowing";
          this.phaseStart = now;
          this.phaseUntil = now + phaseDuration("flowing", this.rng) * 1000;
        } else {
          this.home = null;
        }
      }
    }

    const activeCursor = this.cursor && now - this.lastCursorAt <= 2500 ? this.cursor : null;
    const size = this.#size();
    const mascotCenter = { x: this.origin.x + size.width / 2, y: this.origin.y + size.height / 2 };
    const targetGaze = computeGaze(activeCursor, mascotCenter);
    const gazeEase = 1 - Math.exp(-dt * 8);
    this.gaze.x += (targetGaze.x - this.gaze.x) * gazeEase;
    this.gaze.y += (targetGaze.y - this.gaze.y) * gazeEase;

    const progress =
      this.phase === "flowing"
        ? clamp((now - this.phaseStart) / Math.max(1, this.phaseUntil - this.phaseStart), 0, 1)
        : 1;
    const cell = this.#cell();
    const targetOrigin = this.home || {
      x: this.wings?.right.x || this.viewport.width - 140,
      y: this.viewport.height * 0.4,
    };
    stepParticles(this.particles, {
      phase: this.home ? this.phase : "perched",
      dt,
      origin: targetOrigin,
      fromOrigin: this.fromOrigin,
      cell,
      time: now / 1000,
      progress,
      gaze: this.gaze,
    });
    this.#draw();
  }

  #clear() {
    this.context?.clearRect(0, 0, this.canvas?.width || 0, this.canvas?.height || 0);
  }

  #draw() {
    const ctx = this.context;
    if (!ctx) return;
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    if (!this.home && (!this.wings || Math.max(this.wings.left.width, this.wings.right.width) < MIN_WING_WIDTH)) {
      return;
    }

    const px = Math.max(6, Math.round(FONT_PX * this.scale * 10) / 10);
    ctx.font = `${px}px "JetBrains Mono", ui-monospace, monospace`;
    ctx.textBaseline = "top";
    for (const p of this.particles) {
      if (p.alpha < 0.03) continue;
      ctx.globalAlpha = p.alpha * 0.92;
      ctx.fillStyle = p.colour;
      ctx.fillText(p.ch, p.x, p.y);
    }
    ctx.globalAlpha = 1;

    // Mask out the active center stage softly so particles flow and shyly peek behind it, never over text.
    if (this.stage && this.stage.width > 0 && this.stage.height > 0) {
      const feather = 18;
      const sx = Math.max(0, this.stage.x - feather);
      const ex = Math.min(this.canvas.width, this.stage.x + this.stage.width + feather);
      const span = Math.max(1, ex - sx);
      if (typeof ctx.save === "function") ctx.save();
      ctx.globalCompositeOperation = "destination-out";
      if (typeof ctx.createLinearGradient === "function") {
        const grad = ctx.createLinearGradient(sx, 0, ex, 0);
        if (typeof grad?.addColorStop === "function") {
          const edge = Math.min(0.2, feather / span);
          grad.addColorStop(0, "rgba(0,0,0,0)");
          grad.addColorStop(edge, "rgba(0,0,0,1)");
          grad.addColorStop(1 - edge, "rgba(0,0,0,1)");
          grad.addColorStop(1, "rgba(0,0,0,0)");
          ctx.fillStyle = grad;
          ctx.fillRect(sx, this.stage.y, span, this.stage.height);
        } else {
          ctx.clearRect(this.stage.x, this.stage.y, this.stage.width, this.stage.height);
        }
      } else {
        ctx.clearRect(this.stage.x, this.stage.y, this.stage.width, this.stage.height);
      }
      if (typeof ctx.restore === "function") ctx.restore();
    }

    for (const c of this.chromeRects) ctx.clearRect(c.x, c.y, c.width, c.height);
    for (const o of this.obstacles) ctx.clearRect(o.x - 3, o.y - 3, o.width + 6, o.height + 6);
  }

  #drawStillIfNeeded(force = false) {
    if (!this.canvas || !this.shown) return;
    this.#scan(this.win.performance?.now?.() ?? Date.now());
    if (this.stillDrawn && !force) {
      this.#draw();
      return;
    }
    const spot = this.#choosePlace();
    if (!spot) {
      this.home = null;
      this.#clear();
      return;
    }
    this.home = { x: spot.x + 4, y: spot.y + 4 };
    this.origin = { ...this.home };
    this.side = spot.side;
    this.phase = "perched";
    settleParticles(this.particles, this.origin, this.#cell());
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
    this.win.removeEventListener?.("pointerdown", this.onPointerDown);
    this.doc.removeEventListener?.("visibilitychange", this.onVisibility);
    this.canvas?.remove?.();
    this.canvas = null;
  }
}
