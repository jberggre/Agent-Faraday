/* Pure geometry and motion for the roaming mascot: wing-only placement,
 * continuous particle flow behind the center stage, smooth gaze tracking, and
 * shy peeking behind the edge of the active screen. No DOM here, so all of it
 * is tested without a browser.
 */

export const PHASES = ["perched", "flowing"];
const PHASE_SECONDS = { perched: [10, 18], flowing: [3.2, 4.6] };
const MARGIN = 8;

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

export function boxesOverlap(a, b, pad = 0) {
  return (
    a.x < b.x + b.width + pad &&
    a.x + a.width + pad > b.x &&
    a.y < b.y + b.height + pad &&
    a.y + a.height + pad > b.y
  );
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

/**
 * Computes the left and right wings flanking the centered active stage inside `bounds`.
 */
export function computeWings({ viewport, bounds = null, stage = null, pad = 16 } = {}) {
  const b = bounds || {
    left: 0,
    right: viewport.width,
    top: 0,
    bottom: viewport.height,
  };
  const span = Math.max(0, b.right - b.left);
  const resolvedStage = stage || {
    x: b.left + span * 0.2,
    y: b.top,
    width: span * 0.6,
    height: Math.max(0, b.bottom - b.top),
  };
  const wy = b.top + pad;
  const wh = Math.max(0, b.bottom - pad - wy);
  const leftX = b.left + pad;
  const leftW = Math.max(0, resolvedStage.x - pad - leftX);
  const rightX = resolvedStage.x + resolvedStage.width + pad;
  const rightW = Math.max(0, b.right - pad - rightX);

  return {
    left: { x: leftX, y: wy, width: leftW, height: wh, side: "left" },
    right: { x: rightX, y: wy, width: rightW, height: wh, side: "right" },
    stage: resolvedStage,
  };
}

/**
 * Finds an unobstructed spot strictly inside the left or right wing.
 * Returns null if neither wing fits `size`.
 */
export function findWingSpot(
  size,
  wings,
  obstacles = [],
  { preferSide = null, preferY = null, avoid = null, step = 16, margin = MARGIN } = {},
) {
  if (!wings) return null;
  const candidates =
    preferSide === "right"
      ? [wings.right, wings.left]
      : preferSide === "left"
        ? [wings.left, wings.right]
        : wings.right.width >= wings.left.width
          ? [wings.right, wings.left]
          : [wings.left, wings.right];

  for (const wing of candidates) {
    if (!wing || wing.width < size.width || wing.height < size.height) continue;
    const wingCenterX = wing.x + wing.width / 2;
    const minX = wing.x;
    const maxX = wing.x + wing.width - size.width;
    const minY = wing.y;
    const maxY = wing.y + wing.height - size.height;

    const xs = [clamp(wingCenterX - size.width / 2, minX, maxX)];
    for (let x = minX; x <= maxX; x += step) {
      xs.push(x);
    }
    const ys = [];
    for (let y = minY; y <= maxY; y += step) {
      ys.push(y);
    }
    if (!ys.length || ys[ys.length - 1] !== maxY) ys.push(maxY);

    let best = null;
    let bestScore = Infinity;
    for (const y of ys) {
      for (const x of xs) {
        const box = { x, y, width: size.width, height: size.height, side: wing.side };
        if (obstacles.some((o) => boxesOverlap(box, o, margin))) continue;
        const cx = x + size.width / 2;
        const cy = y + size.height / 2;
        let score = Math.abs(cx - wingCenterX) * 0.6;
        if (preferY !== null && preferY !== undefined) {
          score += Math.abs(cy - preferY) * 0.35;
        } else {
          score += Math.abs(cy - (wing.y + wing.height * 0.45)) * 0.12;
        }
        if (avoid) {
          const dist = Math.hypot(cx - avoid.x, cy - avoid.y);
          score += Math.max(0, 260 - dist) * 2.5;
        }
        if (score < bestScore) {
          bestScore = score;
          best = box;
        }
      }
    }
    if (best) return best;
  }
  return null;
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
  const [lo, hi] = PHASE_SECONDS[phase] || PHASE_SECONDS.perched;
  return lo + (hi - lo) * rng();
}

/** The phase after this one; the cycle never stops. */
export function nextPhase(phase) {
  const idx = PHASES.indexOf(phase);
  if (idx === -1) return PHASES[0];
  return PHASES[(idx + 1) % PHASES.length];
}

/** Normalized gaze vector in [-1, 1] pointing smoothly toward `cursor`. */
export function computeGaze(cursor, targetCenter, maxRange = 480) {
  if (!cursor || !targetCenter) return { x: 0, y: 0 };
  const dx = cursor.x - targetCenter.x;
  const dy = cursor.y - targetCenter.y;
  const dist = Math.hypot(dx, dy);
  if (dist < 1) return { x: 0, y: 0 };
  const scale = Math.min(1, dist / Math.min(140, maxRange));
  return { x: (dx / dist) * scale, y: (dy / dist) * scale };
}

/** Each cell becomes a particle that starts visible inside `scatter`. */
export function createParticles(cells, scatter, rng = Math.random) {
  return cells.map((cell) => ({
    ch: cell.ch,
    colour: cell.colour,
    role: cell.role || "body",
    cx: cell.x,
    cy: cell.y,
    x: scatter.x + rng() * scatter.width,
    y: scatter.y + rng() * scatter.height,
    vx: 0,
    vy: 0,
    alpha: 0.78,
    phase: rng() * Math.PI * 2,
    delay: rng() * 0.35,
    arc: (rng() - 0.5) * 120,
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

function gazeOffset(role, gaze, cell) {
  if (!gaze) return { x: 0, y: 0 };
  const gx = clamp(gaze.x || 0, -1, 1);
  const gy = clamp(gaze.y || 0, -1, 1);
  if (role === "eye") return { x: gx * cell.w * 1.35, y: gy * cell.h * 0.55 };
  if (role === "brow") return { x: gx * cell.w * 0.75, y: gy * cell.h * 0.3 };
  if (role === "face") return { x: gx * cell.w * 0.35, y: gy * cell.h * 0.15 };
  return { x: gx * cell.w * 0.15, y: gy * cell.h * 0.08 };
}

export function stepParticles(
  particles,
  { phase = "perched", dt = 1 / 30, origin, fromOrigin = null, cell, time = 0, progress = 0, gaze = null },
) {
  const step = Math.min(dt, 0.1);
  if (phase === "flowing") {
    const start = fromOrigin || origin;
    const dx = origin.x - start.x;
    const dy = origin.y - start.y;
    const dist = Math.hypot(dx, dy);
    const nx = dist > 1 ? -dy / dist : 0;
    const ny = dist > 1 ? dx / dist : 1;

    for (const p of particles) {
      const rawT = clamp((progress - p.delay * 0.55) / (1 - 0.55 * 0.35), 0, 1);
      const eased = rawT * rawT * (3 - 2 * rawT);
      const ribbon = Math.sin(eased * Math.PI) * p.arc + Math.sin(eased * Math.PI * 2 + p.phase) * 12;
      const bob = Math.sin(time * 1.6 + p.cx * 0.12) * 2.0;
      const gOff = gazeOffset(p.role, gaze, cell);
      const tx = start.x + dx * eased + p.cx * cell.w + nx * ribbon + gOff.x * 0.35 * eased;
      const ty = start.y + dy * eased + p.cy * cell.h + ny * ribbon + bob + gOff.y * 0.35 * eased;

      const k = 32;
      p.vx += (tx - p.x) * k * step;
      p.vy += (ty - p.y) * k * step;
      const damping = Math.exp(-10 * step);
      p.vx *= damping;
      p.vy *= damping;
      p.x += p.vx * step;
      p.y += p.vy * step;
      p.alpha = clamp(0.72 + 0.14 * Math.sin(time * 2.2 + p.phase) + 0.12 * eased, 0.58, 0.96);
    }
    return;
  }

  for (const p of particles) {
    const bob = Math.sin(time * 1.6 + p.cx * 0.12) * 2.4 + Math.sin(time * 0.7) * 2;
    const sway = Math.cos(time * 1.1 + p.cy * 0.1) * 1.4;
    const gOff = gazeOffset(p.role, gaze, cell);
    const tx = origin.x + p.cx * cell.w + sway + gOff.x;
    const ty = origin.y + p.cy * cell.h + bob + gOff.y;

    // A critically damped spring pulls each particle onto its place.
    const k = 38;
    p.vx += (tx - p.x) * k * step;
    p.vy += (ty - p.y) * k * step;
    const damping = Math.exp(-11 * step);
    p.vx *= damping;
    p.vy *= damping;
    p.x += p.vx * step;
    p.y += p.vy * step;
    p.alpha = clamp(0.86 + 0.12 * Math.sin(time * 1.9 + p.phase), 0.72, 1.0);
  }
}

const PEEK_RANGE = 115;
const POKE_RANGE = 95;
const RUSH_SPEED = 550;
const RUSH_RANGE = 210;

function centre(box) {
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

/**
 * Keeps the mascot expressive around the cursor:
 * - Clicking on the mascot (`clicked: true`) always disperses it so it flows
 *   behind the active screen to the opposite wing (`kind: "disperse"`).
 * - Hovering/approaching only triggers a shy peek or disperse occasionally
 *   (`rng() < shyChance`), so most of the time the mascot calmly stays put
 *   watching the cursor.
 */
export function pickBehaviour({
  cursor,
  previous = null,
  dt = 0.05,
  mascot,
  wings,
  obstacles = [],
  peeking = false,
  clicked = false,
  rng = Math.random,
  shyChance = 0.08,
}) {
  if (!cursor || !wings || !mascot) return { kind: null, box: null, side: null };
  const mid = centre(mascot);
  const size = { width: mascot.width, height: mascot.height };
  const otherSide = mascot.side === "left" ? "right" : "left";

  if (clicked) {
    const spot = findWingSpot(size, wings, obstacles, {
      preferSide: otherSide,
      avoid: cursor,
      step: 20,
    });
    if (!spot) return { kind: null, box: null, side: null };
    return { kind: "disperse", box: spot, side: spot.side };
  }

  const near = Math.hypot(cursor.x - mid.x, cursor.y - mid.y);
  const speed = previous && dt > 0 ? Math.hypot(cursor.x - previous.x, cursor.y - previous.y) / dt : 0;
  const rushed = speed > RUSH_SPEED && near < RUSH_RANGE;
  if (near >= PEEK_RANGE && !rushed) return { kind: null, box: null, side: null };
  if (rng() >= shyChance) return { kind: null, box: null, side: null };

  if (!peeking && wings.stage) {
    const side = mascot.side || (mid.x < wings.stage.x ? "left" : "right");
    const wing = side === "left" ? wings.left : wings.right;
    if (wing && wing.width > 0 && wing.height > 0) {
      const px =
        side === "left"
          ? Math.max(wing.x, wings.stage.x - mascot.width * 0.45)
          : Math.min(wing.x + wing.width - mascot.width, wings.stage.x + wings.stage.width - mascot.width * 0.55);
      const py = clamp(mascot.y, wing.y, Math.max(wing.y, wing.y + wing.height - mascot.height));
      return {
        kind: "peek",
        box: { x: px, y: py, width: mascot.width, height: mascot.height, side },
        side,
      };
    }
  }

  if (peeking) {
    const spot = findWingSpot(size, wings, obstacles, {
      preferSide: otherSide,
      avoid: cursor,
      step: 20,
    });
    if (!spot) return { kind: null, box: null, side: null };
    const nextMid = centre(spot);
    if (Math.hypot(nextMid.x - cursor.x, nextMid.y - cursor.y) <= near) {
      return { kind: null, box: null, side: null };
    }
    return { kind: "disperse", box: spot, side: spot.side };
  }

  return { kind: null, box: null, side: null };
}

export function prefersReducedMotion(win = globalThis, appSetting = false) {
  if (appSetting) return true;
  try {
    return Boolean(win.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
  } catch {
    return false;
  }
}
