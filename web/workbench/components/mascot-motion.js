/* Pure geometry and motion for the roaming mascot: where it may stand, how its
 * particles form and dissolve, and when it follows or hides. No DOM here, so all
 * of it is tested without a browser.
 */

export const PHASES = ["forming", "idle", "dissolving", "gone"];
const PHASE_SECONDS = { forming: [1.6, 2.2], idle: [9, 15], dissolving: [1.2, 1.6], gone: [0.6, 1.2] };
const MARGIN = 6;

export function boxesOverlap(a, b, pad = 0) {
  return a.x < b.x + b.width + pad && a.x + a.width + pad > b.x && a.y < b.y + b.height + pad && a.y + a.height + pad > b.y;
}

function inside(box, viewport) {
  return box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width && box.y + box.height <= viewport.height;
}

/**
 * The free spot nearest `prefer` for a box of `size`: inside the window and
 * clear of every obstacle. Null when there is none, because covering a button is
 * worse than not showing.
 */
export function findFreeBox(size, obstacles, viewport, prefer, { step = 24, margin = MARGIN } = {}) {
  let best = null;
  let bestDistance = Infinity;
  const px = prefer?.x ?? viewport.width / 2;
  const py = prefer?.y ?? viewport.height / 2;
  for (let y = 0; y + size.height <= viewport.height; y += step) {
    for (let x = 0; x + size.width <= viewport.width; x += step) {
      const box = { x, y, width: size.width, height: size.height };
      if (obstacles.some((o) => boxesOverlap(box, o, margin))) continue;
      const distance = Math.hypot(x + size.width / 2 - px, y + size.height / 2 - py);
      if (distance < bestDistance) {
        best = box;
        bestDistance = distance;
      }
    }
  }
  return best;
}

/** How much of `box` lies behind the given cards, 0 to 1. */
export function hiddenFraction(box, cards) {
  const total = box.width * box.height;
  if (!total) return 0;
  let covered = 0;
  for (const card of cards) {
    const w = Math.min(box.x + box.width, card.x + card.width) - Math.max(box.x, card.x);
    const h = Math.min(box.y + box.height, card.y + card.height) - Math.max(box.y, card.y);
    if (w > 0 && h > 0) covered += w * h;
  }
  return Math.min(1, covered / total);
}

/** How long a phase lasts, in seconds, drawn once when the phase begins. */
export function phaseDuration(phase, rng = Math.random) {
  const [lo, hi] = PHASE_SECONDS[phase] || PHASE_SECONDS.idle;
  return lo + (hi - lo) * rng();
}

/** The phase after this one; the cycle never stops. */
export function nextPhase(phase) {
  return PHASES[(PHASES.indexOf(phase) + 1) % PHASES.length];
}

/** Each cell becomes a particle that starts scattered inside `scatter`. */
export function createParticles(cells, scatter, rng = Math.random) {
  return cells.map((cell) => ({
    ch: cell.ch,
    colour: cell.colour,
    cx: cell.x,
    cy: cell.y,
    x: scatter.x + rng() * scatter.width,
    y: scatter.y + rng() * scatter.height,
    vx: 0,
    vy: 0,
    alpha: 0,
    phase: rng() * Math.PI * 2,
  }));
}

/** The still pose: every particle on its target, fully drawn. */
export function settleParticles(particles, origin, cell) {
  for (const p of particles) {
    p.x = origin.x + p.cx * cell.w;
    p.y = origin.y + p.cy * cell.h;
    p.vx = 0;
    p.vy = 0;
    p.alpha = 1;
  }
}

export function stepParticles(particles, { phase, dt, origin, cell, time = 0 }) {
  const step = Math.min(dt, 0.1);
  for (const p of particles) {
    if (phase === "dissolving") {
      // Drift outward and upward, then fade.
      p.vx += (Math.sin(p.phase + time) * 18 + (p.cx - 12) * 0.6) * step;
      p.vy += (-14 + Math.cos(p.phase * 1.3 + time) * 10) * step;
      p.vx *= 0.96;
      p.vy *= 0.96;
      p.x += p.vx * step * 4;
      p.y += p.vy * step * 4;
      p.alpha = Math.max(0, p.alpha - step / 1.0);
      continue;
    }
    if (phase === "gone") {
      p.alpha = 0;
      continue;
    }
    const bob = phase === "idle" ? Math.sin(time * 1.6 + p.cx * 0.12) * 2.4 + Math.sin(time * 0.7) * 2 : 0;
    const sway = phase === "idle" ? Math.cos(time * 1.1 + p.cy * 0.1) * 1.4 : 0;
    const tx = origin.x + p.cx * cell.w + sway;
    const ty = origin.y + p.cy * cell.h + bob;
    // A critically damped spring pulls each particle onto its place.
    const k = phase === "forming" ? 16 : 40;
    p.vx += (tx - p.x) * k * step;
    p.vy += (ty - p.y) * k * step;
    const damping = Math.exp(-(phase === "forming" ? 7 : 12) * step);
    p.vx *= damping;
    p.vy *= damping;
    p.x += p.vx * step;
    p.y += p.vy * step;
    p.alpha = Math.min(1, p.alpha + step * 1.4);
  }
}

const STARTLE_SPEED = 900; // pixels a second
const STARTLE_RANGE = 220;
const FOLLOW_CHANCE = 0.0025;
const FOLLOW_DISTANCE = 120;

function centre(box) {
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

/**
 * What the mascot should do about the pointer: hide behind a card when it is
 * startled, follow at a distance now and then, or carry on (kind null).
 */
export function pickBehaviour({ cursor, previous, dt, mascot, cards = [], obstacles = [], viewport, rng = Math.random, forceFollow = false }) {
  if (!cursor) return { kind: null, box: null };
  const speed = previous && dt > 0 ? Math.hypot(cursor.x - previous.x, cursor.y - previous.y) / dt : 0;
  const mid = centre(mascot);
  const near = Math.hypot(cursor.x - mid.x, cursor.y - mid.y);
  const size = { width: mascot.width, height: mascot.height };

  if (speed > STARTLE_SPEED && near < STARTLE_RANGE && cards.length) {
    // Tuck in behind the card nearest to the mascot, on the side away from the pointer.
    const ranked = [...cards].sort((a, b) => {
      const da = Math.hypot(centre(a).x - mid.x, centre(a).y - mid.y);
      const db = Math.hypot(centre(b).x - mid.x, centre(b).y - mid.y);
      return da - db;
    });
    for (const card of ranked) {
      const c = centre(card);
      const box = {
        x: Math.min(Math.max(0, c.x - size.width / 2), viewport.width - size.width),
        y: Math.min(Math.max(0, c.y - size.height / 2), viewport.height - size.height),
        ...size,
      };
      if (hiddenFraction(box, [card]) >= 0.6) return { kind: "hide", box };
    }
  }

  if (forceFollow || rng() < FOLLOW_CHANCE) {
    const aside = findFreeBox(size, obstacles, viewport, { x: cursor.x + FOLLOW_DISTANCE + size.width / 2, y: cursor.y }, { step: 20 });
    const candidates = [aside, findFreeBox(size, obstacles, viewport, { x: cursor.x - FOLLOW_DISTANCE - size.width / 2, y: cursor.y }, { step: 20 })];
    for (const box of candidates) {
      if (!box) continue;
      const c = centre(box);
      if (Math.hypot(c.x - cursor.x, c.y - cursor.y) > 90) return { kind: "follow", box };
    }
  }
  return { kind: null, box: null };
}

export function prefersReducedMotion(win = globalThis, appSetting = false) {
  if (appSetting) return true;
  try {
    return Boolean(win.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  } catch {
    return false;
  }
}
