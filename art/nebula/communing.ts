import { clamp, lerp, lerpRGB, smoothstep } from './phases';
import type {
  AvatarThemeColors,
  CommuningEntity,
  CommuningState,
  NebulaPhase,
  RGB,
} from './types';

export interface CommuneCamera {
  zoom: number;
  avatarOffsetX: number;
  avatarOffsetY: number;
}

/**
 * Computes the smooth cinematic pull-back / zoom-out transform when Communing is active.
 * As blend goes 0 -> 1, the camera zooms out (~2.15x) and gently seats the avatar
 * at the lower-front of a grand cosmic huddle.
 */
export function getCommuneCamera(communeBlend: number): CommuneCamera {
  const eased = smoothstep(0, 1, clamp(communeBlend, 0, 1));
  return {
    zoom: lerp(1.0, 2.15, eased),
    avatarOffsetX: 0,
    avatarOffsetY: lerp(0.0, 0.42, eased),
  };
}

interface HuddleBeingBlueprint {
  baseX: number;
  baseY: number;
  lean: number; // inward bowing tilt in radians
  scaleX: number;
  scaleY: number;
  kind: CommuningEntity['kind'];
  primaryColor: RGB; // shadowy astral cloak / mantle tint
  accentColor: RGB; // luminous rim-light & presence core tint
  curve: number;
  driftPhase: number;
}

/**
 * Three distinct, monumental, vague yet powerful veiled cosmic presences
 * spaced cleanly apart in a protective semicircle leaning inward around
 * our zoomed-out avatar.
 */
const HUDDLE_BEINGS: HuddleBeingBlueprint[] = [
  {
    // Left Towering Elder — tall shrouded astral monolith leaning inward from the left void
    baseX: -1.24,
    baseY: -0.22,
    lean: 0.21,
    scaleX: 0.96,
    scaleY: 1.05,
    kind: 'weaver',
    primaryColor: { r: 108, g: 92, b: 224 },
    accentColor: { r: 142, g: 234, b: 255 },
    curve: -0.22,
    driftPhase: 0.5,
  },
  {
    // Crown Sovereign — vast ethereal watcher towering above the huddle with flowing astral drapery
    baseX: 0.0,
    baseY: -0.74,
    lean: 0.0,
    scaleX: 1.06,
    scaleY: 0.96,
    kind: 'choir',
    primaryColor: { r: 58, g: 148, b: 204 },
    accentColor: { r: 250, g: 224, b: 164 },
    curve: 0.14,
    driftPhase: 2.1,
  },
  {
    // Right Cloaked Oracle — tall veiled presence leaning gently inward from the right void
    baseX: 1.26,
    baseY: -0.2,
    lean: -0.21,
    scaleX: 0.96,
    scaleY: 1.05,
    kind: 'echo',
    primaryColor: { r: 178, g: 92, b: 172 },
    accentColor: { r: 252, g: 208, b: 234 },
    curve: 0.22,
    driftPhase: 4.2,
  },
];

const NEXUS_X = 0.0;
const NEXUS_Y = -0.08;

/**
 * Slow, billowy 2-octave mist turbulence that keeps the huddled beings vague,
 * ethereal, and woven from cosmic shadow rather than hard geometric shapes.
 */
function huddleMist(x: number, y: number, t: number): number {
  const a = Math.sin(x * 2.8 + t * 0.42 + Math.cos(y * 2.5 - t * 0.34));
  const b = Math.cos(y * 4.4 - t * 0.38 + Math.sin(x * 3.9 + t * 0.48)) * 0.52;
  return (a + b) / 1.52;
}

/**
 * Computes the living state of the pulled-back cosmic huddle: the camera zoom-out,
 * three towering vague presences leaning in around the avatar, and slow weighty
 * turn-taking collaborative streams flowing through the shared confluence.
 */
export function computeCommuningState(
  time: number,
  communeBlend: number,
  phase: NebulaPhase,
  reducedMotion: boolean = false,
): CommuningState | null {
  if (communeBlend <= 0.005) {
    return null;
  }

  const camera = getCommuneCamera(communeBlend);
  const eased = smoothstep(0, 1, clamp(communeBlend, 0, 1));
  const speed =
    (phase === 'sleeping' ? 0.5 : phase === 'excited' ? 1.15 : 0.92) *
    (reducedMotion ? 0.32 : 1.0);
  const t = time * speed;

  // Weighty, solemn conversational cadence: alternates outbound avatar transmissions (+1)
  // and inbound responses (-1) from the huddled presences while maintaining collective resonance.
  const turnLength = 3.2;
  const turnIndex = Math.floor(t / turnLength);
  const turnLocal = (t - turnIndex * turnLength) / turnLength; // 0..1

  const activeEntityIndex = turnIndex % HUDDLE_BEINGS.length;
  const secondaryEntityIndex = (turnIndex + 1) % HUDDLE_BEINGS.length;
  const activeDirection = turnLocal < 0.48 ? 1 : -1;

  // As the camera zooms out, the monumental presences glide subtly inward from the outer void
  const approachSpread = lerp(1.36, 1.0, eased);

  const entities: CommuningEntity[] = HUDDLE_BEINGS.map((bp, idx) => {
    const x =
      bp.baseX * approachSpread + Math.sin(t * 0.42 + bp.driftPhase) * 0.032;
    const y =
      bp.baseY * lerp(1.22, 1.0, eased) + Math.cos(t * 0.36 + bp.driftPhase * 1.2) * 0.028;

    let activity = 0.34 + 0.1 * Math.sin(t * 1.1 + idx * 2.1);
    let direction = idx % 2 === 0 ? 1 : -1;

    if (idx === activeEntityIndex) {
      const turnPulse = Math.sin(turnLocal * Math.PI);
      activity = clamp(0.72 + 0.28 * turnPulse, 0, 1);
      direction = activeDirection;
    } else if (idx === secondaryEntityIndex) {
      const overlapEnv = smoothstep(0.18, 0.78, turnLocal);
      activity = clamp(0.44 + 0.42 * overlapEnv, 0, 1);
      direction = -activeDirection;
    }

    return {
      id: idx,
      x,
      y,
      kind: bp.kind,
      primaryColor: bp.primaryColor,
      accentColor: bp.accentColor,
      activity: activity * eased,
      direction,
      streamPhase: t * (2.2 + idx * 0.28),
      streamCurve: bp.curve * (1 + 0.18 * Math.sin(t * 0.65 + idx)),
    };
  });

  // Compute gaze vector FROM the zoomed-out avatar's seat toward the currently speaking being!
  const focused = entities[activeEntityIndex];
  const relX = focused.x - camera.avatarOffsetX;
  const relY = focused.y - camera.avatarOffsetY;
  const dist = Math.max(0.001, Math.hypot(relX, relY));
  const gazeMag = phase === 'sleeping' ? 0.065 : 0.15;

  const pulseLevel =
    eased *
    (0.46 + 0.34 * Math.sin(t * 2.1) + 0.2 * Math.cos(t * 3.6));

  return {
    blend: eased,
    cameraZoom: camera.zoom,
    avatarOffsetY: camera.avatarOffsetY,
    nexusX: NEXUS_X,
    nexusY: NEXUS_Y,
    entities,
    activeEntityIndex,
    targetGazeX: clamp((relX / dist) * gazeMag, -0.17, 0.17),
    targetGazeY: clamp((relY / dist) * gazeMag * 0.9, -0.15, 0.15),
    pulseLevel: clamp(pulseLevel, 0, 1),
  };
}

export interface CommuningCellOverlay {
  intensity: number;
  color: RGB;
  char?: string;
  /** Shadowy silhouette mass (0..1) of the monumental veiled beings that occludes background stars. */
  occlusion: number;
  /** True for streams & confluence glow that weave gently in front of the avatar's outer aura. */
  inFrontOfAvatar: boolean;
}

/**
 * Evaluates a single towering, vague, powerful huddled presence at screen cell (nx, ny).
 * Returns silhouette mass (for dark-core star occlusion) + chiaroscuro rim/veil/presence intensity & color.
 */
function evaluateHuddleBeing(
  nx: number,
  ny: number,
  t: number,
  ent: CommuningEntity,
  bp: HuddleBeingBlueprint,
  nexusX: number,
  nexusY: number,
  avatarY: number,
  blend: number,
  avatarLightCol: RGB,
  cellSeed: number,
): { intensity: number; color: RGB; char?: string; occlusion: number } | null {
  const dxRaw = nx - ent.x;
  const dyRaw = ny - ent.y;
  if (Math.abs(dxRaw) > 0.88 || dyRaw < -0.68 || dyRaw > 1.24) {
    return null;
  }

  // Subtle slow breathing sway + inward bowing lean toward the huddle center
  const breath = Math.sin(t * 0.65 + bp.driftPhase);
  const lean = bp.lean + breath * 0.022;
  const cosL = Math.cos(lean);
  const sinL = Math.sin(lean);
  const lx = (dxRaw * cosL - dyRaw * sinL) / bp.scaleX;
  const ly = (dxRaw * sinL + dyRaw * cosL) / bp.scaleY;

  const mist = huddleMist(lx * 1.55 + bp.driftPhase, ly * 1.45, t);
  const fineMist = huddleMist(lx * 3.2 - mist * 0.4, ly * 3.2 + mist * 0.4, -t * 0.7);

  // Direction pointing from this being toward the huddle confluence (drives dramatic inner rim lighting!)
  const toNexX = nexusX - ent.x;
  const toNexY = (nexusY + avatarY * 0.25) - ent.y;
  const toNexLen = Math.max(0.01, Math.hypot(toNexX, toNexY));
  const lightDirX = toNexX / toNexLen;
  const lightDirY = toNexY / toNexLen;
  const lLightX = lightDirX * cosL - lightDirY * sinL;
  const lLightY = lightDirX * sinL + lightDirY * cosL;

  let bodyMass = 0;
  let rimLight = 0;
  let coreSlit = 0;
  let haloArc = 0;
  let charHint: string | undefined;

  if (ent.kind === 'choir') {
    // CROWN SOVEREIGN (Top-Center): sleek, towering veiled cowl & gracefully sloping cosmic shoulders
    const cowlX = lx / 0.21;
    const cowlY = (ly + 0.03) / 0.25;
    const cowlDist = Math.hypot(cowlX, cowlY) + mist * 0.13;
    const cowlMass = smoothstep(1.16, 0.42, cowlDist);

    // Gracefully sloping shoulders & draped robes (arched downward on flanks, dissolving smoothly below — never a flat bar)
    const shoulderArchY = 0.15 + Math.pow(Math.abs(lx), 1.45) * 0.34;
    const belowShoulder = ly - shoulderArchY;
    const shoulderWidth = 0.56 + Math.max(0, ly) * 0.22;
    const drapeMass =
      smoothstep(-0.16, 0.08, belowShoulder + mist * 0.06) *
      smoothstep(0.44, 0.04, belowShoulder + fineMist * 0.08) *
      smoothstep(shoulderWidth + 0.12, 0.14, Math.abs(lx) + mist * 0.08);

    // Delicate vertical aurora mist rising softly from the Sovereign's crown
    const crownMist =
      smoothstep(0.32, 0.0, Math.abs(lx)) *
      smoothstep(-0.5, -0.14, ly) *
      smoothstep(0.06, -0.18, ly) *
      clamp(0.45 + 0.55 * Math.sin(lx * 13 + mist * 2.8) * 0.5 + 0.22, 0, 1) *
      0.42;

    bodyMass = clamp(Math.max(cowlMass, drapeMass * 0.92, crownMist), 0, 1);

    // Sculpted rim-light tracing the cowl edges and graceful curved shoulder crest
    const cowlRim =
      Math.exp(-Math.pow((cowlDist - 0.94) / 0.2, 2)) *
      smoothstep(-0.45, 0.55, ly / 0.24 + 0.25);
    const shoulderCrestRim =
      Math.exp(-Math.pow((belowShoulder + mist * 0.045) / 0.085, 2)) *
      smoothstep(0.62, 0.16, Math.abs(lx)) *
      smoothstep(0.06, 0.24, Math.abs(lx)) *
      0.86;
    rimLight = Math.max(cowlRim * 0.92, shoulderCrestRim) * (0.72 + 0.28 * Math.sin(Math.abs(lx) * 8 - t * 1.4));

    // Majestic thin broken eclipse-halo curving high behind the Sovereign's veiled head
    const haloEl = Math.hypot(lx / 0.44, (ly + 0.08) / 0.22);
    const haloRing =
      Math.exp(-Math.pow((haloEl - 1.0) / 0.095, 2)) *
      smoothstep(0.16, -0.06, ly + 0.02) *
      (0.5 + 0.5 * Math.cos(Math.atan2(ly + 0.08, lx) * 6 + t * 0.5));
    haloArc = haloRing * (0.58 + 0.52 * ent.activity);

    // Single serene, piercing vertical light-cleft gleaming deep inside the shadowed hood
    const slitGlow =
      Math.exp(-Math.pow(lx / 0.028, 2)) *
      Math.exp(-Math.pow((ly + 0.01) / 0.115, 2));
    const slitPin = Math.exp(-Math.pow(Math.hypot(lx / 0.042, (ly + 0.01) / 0.042), 2));
    coreSlit = Math.max(slitGlow * 0.95, slitPin * 1.18) * (0.62 + 0.58 * ent.activity);

    if (coreSlit > 0.7) {
      charHint = slitPin > 0.72 ? '@' : '|';
    } else if (haloArc > 0.5) {
      charHint = Math.abs(lx) > 0.26 ? '-' : '=';
    }
  } else {
    // LEFT ELDER ('weaver') & RIGHT ORACLE ('echo'):
    // Tall, unmistakable shrouded cosmic figures leaning inward toward the shared circle!
    const inwardSign = ent.x < 0 ? 1 : -1;

    // 1. Bowed hooded cowl at top (ly ~ -0.08)
    const cowlX = lx / 0.22;
    const cowlY = (ly + 0.09) / 0.26;
    const cowlDist = Math.hypot(cowlX, cowlY) + mist * 0.13;
    const cowlMass = smoothstep(1.15, 0.42, cowlDist);

    // 2. Draped broad shoulders & tall flowing robes descending smoothly into fading mist
    const cloakDepth = clamp((ly - 0.04) / 1.02, 0, 1);
    const cloakHalfW = 0.2 + Math.sin(clamp(cloakDepth * 1.28, 0, 1) * Math.PI * 0.62) * 0.31;
    const spineCurve = inwardSign * Math.sin(cloakDepth * Math.PI) * 0.07;
    const cloakNormX = Math.abs(lx - spineCurve) / (cloakHalfW + mist * 0.08);
    const cloakVertical =
      smoothstep(-0.06, 0.14, ly) *
      smoothstep(1.06, 0.44, ly + fineMist * 0.11);
    const cloakMass = smoothstep(1.14, 0.46, cloakNormX) * cloakVertical;

    // 3. Ethereal outer veil wisps trailing gracefully off into the far void
    const outerSide = (lx * -inwardSign) > 0.06 ? 1 : 0;
    const outerTrail =
      outerSide *
      Math.exp(-Math.pow((cloakNormX - 1.06) / 0.32, 2)) *
      cloakVertical *
      clamp(0.45 + 0.55 * Math.sin(ly * 8.5 - t * 0.9 + mist * 2.5), 0, 1) *
      0.44;

    bodyMass = clamp(Math.max(cowlMass, cloakMass, outerTrail), 0, 1);

    // Dramatic luminous chiaroscuro rim-lighting along the INNER contour facing the huddle & avatar!
    const localLen = Math.max(0.01, Math.hypot(lx, ly + 0.06));
    const facingDot = (lx / localLen) * lLightX + ((ly + 0.06) / localLen) * lLightY;
    const innerFacing = smoothstep(-0.18, 0.55, facingDot);

    const cowlInnerRim = Math.exp(-Math.pow((cowlDist - 0.92) / 0.22, 2)) * (0.28 + 0.95 * innerFacing);
    const cloakInnerRim =
      Math.exp(-Math.pow((cloakNormX - 0.9) / 0.22, 2)) *
      cloakVertical *
      (0.24 + 0.98 * smoothstep(-0.15, 0.32, (lx - spineCurve) * inwardSign / Math.max(0.12, cloakHalfW)));
    const shoulderArchRim =
      Math.exp(-Math.pow((ly - 0.12 + mist * 0.04) / 0.08, 2)) *
      smoothstep(0.42, 0.12, Math.abs(lx - spineCurve)) *
      0.72;
    const speakWave =
      0.72 + 0.28 * Math.sin(ly * 4.6 - ent.direction * ent.streamPhase * 0.85);
    rimLight = Math.max(cowlInnerRim * 1.18, cloakInnerRim * 1.08, shoulderArchRim) * speakWave;

    // Luminous thin astral crescent / halo curving softly behind the bowed cowl
    const haloR = Math.hypot((lx + inwardSign * 0.04) / 0.34, (ly + 0.14) / 0.32);
    haloArc =
      Math.exp(-Math.pow((haloR - 1.0) / 0.11, 2)) *
      smoothstep(0.14, -0.18, ly) *
      (0.46 + 0.54 * Math.sin(Math.atan2(ly + 0.14, lx) * 3 + t * 0.6)) *
      (0.5 + 0.5 * ent.activity);

    // Vague, hauntingly calm inner presence glints deep inside the shadowed hood (facing inward!)
    const faceX = inwardSign * 0.055;
    const faceY = -0.085;
    if (ent.kind === 'weaver') {
      const eyeA = Math.exp(-Math.pow(Math.hypot((lx - (faceX - 0.04)) / 0.032, (ly - faceY) / 0.025), 2));
      const eyeB = Math.exp(-Math.pow(Math.hypot((lx - (faceX + 0.04)) / 0.032, (ly - (faceY + 0.008)) / 0.025), 2));
      const veilSeam =
        Math.exp(-Math.pow((lx - faceX) / 0.018, 2)) *
        Math.exp(-Math.pow((ly - (faceY + 0.065)) / 0.095, 2)) *
        0.55;
      coreSlit = Math.max(eyeA, eyeB, veilSeam) * (0.68 + 0.52 * ent.activity);
      if (Math.max(eyeA, eyeB) > 0.58) {
        charHint = ent.activity > 0.55 ? '*' : '+';
      }
    } else {
      const orbDist = Math.hypot((lx - faceX) / 0.06, (ly - faceY) / 0.06);
      const crescentRing =
        Math.exp(-Math.pow((orbDist - 0.72) / 0.34, 2)) *
        smoothstep(-0.2, 0.55, (lx - faceX) * inwardSign * 14);
      const innerPulse = Math.exp(-Math.pow(orbDist / 0.45, 2)) * 0.92;
      coreSlit = Math.max(crescentRing * 0.95, innerPulse) * (0.68 + 0.52 * ent.activity);
      if (coreSlit > 0.64) {
        charHint = innerPulse > 0.58 ? '*' : inwardSign > 0 ? ')' : '(';
      }
    }
  }

  if (bodyMass < 0.05 && rimLight < 0.06 && haloArc < 0.08 && coreSlit < 0.08) {
    return null;
  }

  const activityBoost = 0.65 + 0.55 * ent.activity;
  const cloakShading =
    bodyMass *
    (0.24 + 0.16 * Math.max(0, mist + 0.35) + 0.09 * Math.max(0, fineMist + 0.2)) *
    (0.78 + 0.22 * ent.activity);

  const rimContrib = rimLight * (0.76 + 0.56 * ent.activity);
  const totalIntensity =
    Math.max(cloakShading, rimContrib, haloArc * 0.72, coreSlit * 1.2) * blend;

  if (totalIntensity < 0.08 && bodyMass * blend < 0.18) {
    return null;
  }

  // Color progression: deep nocturnal shadow inside cloak -> rich ethereal tint -> luminous shared rim -> star-white core
  const deepShadow: RGB = {
    r: Math.round(ent.primaryColor.r * 0.48),
    g: Math.round(ent.primaryColor.g * 0.48),
    b: Math.round(ent.primaryColor.b * 0.6),
  };
  let col = lerpRGB(deepShadow, ent.primaryColor, clamp(0.36 + mist * 0.32 + rimLight * 0.48, 0, 1));
  const rimMix = clamp(rimLight * (0.64 + 0.36 * ent.activity) + haloArc * 0.6, 0, 1);
  const sharedRimCol = lerpRGB(ent.accentColor, avatarLightCol, 0.24 * activityBoost);
  col = lerpRGB(col, sharedRimCol, rimMix);

  if (coreSlit > 0.2) {
    col = lerpRGB(col, { r: 248, g: 252, b: 255 }, clamp(coreSlit * 0.88, 0, 0.96));
  }

  let finalChar = charHint;
  if (!finalChar) {
    if (rimContrib > 0.72) {
      finalChar = cellSeed > 0.5 ? '*' : '+';
    } else if (rimContrib > 0.44) {
      finalChar = cellSeed > 0.5 ? '=' : '~';
    } else if (haloArc > 0.34) {
      finalChar = cellSeed > 0.5 ? '-' : '·';
    } else if (cloakShading > 0.12 && rimContrib < 0.24) {
      finalChar = cloakShading > 0.3 ? ';' : cloakShading > 0.2 ? ':' : cellSeed > 0.45 ? '·' : '.';
    }
  }

  return {
    intensity: totalIntensity,
    color: col,
    char: finalChar,
    occlusion: clamp(bodyMass * 1.18 * blend, 0, 1),
  };
}

/**
 * Evaluates a braided bidirectional collaboration stream flowing along a curved path from P0 -> P2.
 */
function evaluateCurvedStream(
  nx: number,
  ny: number,
  p0x: number,
  p0y: number,
  p2x: number,
  p2y: number,
  curveBow: number,
  direction: number,
  activity: number,
  streamPhase: number,
  outboundCol: RGB,
  inboundCol: RGB,
  cellSeed: number,
): { intensity: number; color: RGB; char: string } | null {
  const vx = p2x - p0x;
  const vy = p2y - p0y;
  const segLen = Math.max(0.2, Math.hypot(vx, vy));
  const ux = vx / segLen;
  const uy = vy / segLen;

  const rx = nx - p0x;
  const ry = ny - p0y;
  const proj = rx * ux + ry * uy;
  if (proj < 0.04 || proj > segLen - 0.04) {
    return null;
  }

  const u = proj / segLen; // 0 near avatar .. 1 near huddled being
  const perp = -rx * uy + ry * ux;
  const archEnv = Math.sin(u * Math.PI);
  const endFade = smoothstep(0.0, 0.14, u) * smoothstep(1.0, 0.84, u);

  let bestI = 0;
  let bestCol = outboundCol;
  let bestChar = '~';

  for (let strand = 0; strand < 2; strand++) {
    const isPrimary = strand === 0;
    const dir = isPrimary ? direction : -direction;
    const weight = isPrimary ? activity : activity * 0.68;
    if (weight < 0.08) continue;

    const baseBow = curveBow * archEnv * (isPrimary ? 1.0 : -0.62);
    const ripple =
      Math.sin(u * (isPrimary ? 10.5 : 8.5) - dir * streamPhase * 1.3 + strand * 2.1) *
      0.036 *
      archEnv;
    const d = Math.abs(perp - (baseBow + ripple));
    const width = isPrimary ? 0.046 : 0.036;
    if (d >= width * 2.0) continue;

    const transverse = Math.exp(-Math.pow(d / width, 2));
    const packetPhase = u * 12.5 - dir * streamPhase * 1.9 + strand * 2.3;
    const packetBurst = Math.pow(0.5 + 0.5 * Math.sin(packetPhase), 2.1);
    const carrier = 0.34 + 0.66 * packetBurst;

    const intensity = transverse * endFade * carrier * weight * (isPrimary ? 1.06 : 0.8);
    if (intensity > 0.14 && intensity > bestI) {
      bestI = intensity;
      const isOutbound = dir > 0;
      const baseC = isOutbound
        ? lerpRGB(outboundCol, inboundCol, u * 0.42)
        : lerpRGB(inboundCol, outboundCol, (1 - u) * 0.42);
      bestCol = lerpRGB(baseC, { r: 248, g: 252, b: 255 }, packetBurst * 0.45);

      const flowX = dir * ux;
      const flowY = dir * uy;
      if (packetBurst > 0.66) {
        if (Math.abs(flowY) > Math.abs(flowX) * 1.35) {
          bestChar = flowY < 0 ? '^' : 'v';
        } else {
          bestChar = isPrimary ? (flowX > 0 ? '>' : '<') : flowX > 0 ? '»' : '«';
        }
      } else if (packetBurst > 0.4) {
        bestChar = cellSeed > 0.5 ? '~' : '+';
      } else {
        bestChar = cellSeed > 0.5 ? '-' : '·';
      }
    }
  }

  if (bestI < 0.14) {
    return null;
  }
  return { intensity: bestI, color: bestCol, char: bestChar };
}

/**
 * Evaluates the pulled-back Cosmic Huddle at screen cell (nx, ny):
 * - Three distinct, towering, vague, powerful veiled presences leaning in around the zoomed-out avatar
 * - The luminous shared huddle confluence in the center of the circle
 * - Braided back-and-forth collaborative streams linking the avatar and huddled beings
 */
export function evaluateCommuningAtCell(
  nx: number,
  ny: number,
  t: number,
  communing: CommuningState | null | undefined,
  themeColors: AvatarThemeColors | undefined,
  cellSeed: number,
): CommuningCellOverlay | null {
  if (!communing || communing.blend <= 0.01) {
    return null;
  }

  const blend = communing.blend;
  const avatarOutboundCol: RGB = themeColors
    ? themeColors.secondaryBright
    : { r: 255, g: 186, b: 84 };
  const avatarHaloCol: RGB = themeColors
    ? themeColors.coreGlow
    : { r: 108, g: 224, b: 255 };

  let bestIntensity = 0;
  let bestColor: RGB = avatarHaloCol;
  let bestChar: string | undefined;
  let bestOcclusion = 0;
  let bestInFront = false;

  // 1. Three distinct, monumental, vague, powerful veiled beings leaning inward into the cosmic huddle
  for (let i = 0; i < communing.entities.length; i++) {
    const ent = communing.entities[i];
    const bp = HUDDLE_BEINGS[i];
    const sample = evaluateHuddleBeing(
      nx,
      ny,
      t,
      ent,
      bp,
      communing.nexusX,
      communing.nexusY,
      communing.avatarOffsetY,
      blend,
      avatarOutboundCol,
      cellSeed,
    );
    if (!sample) continue;
    bestOcclusion = Math.max(bestOcclusion, sample.occlusion);
    if (sample.intensity > bestIntensity) {
      bestIntensity = sample.intensity;
      bestColor = sample.color;
      bestChar = sample.char;
      bestInFront = false;
    }
  }

  // 2. Shared Huddle Confluence (the quiet luminous resonance hearth in the middle of the huddle)
  const ndx = nx - communing.nexusX;
  const ndy = ny - communing.nexusY;
  const nexR = Math.hypot(ndx / 0.38, ndy / 0.2);
  if (nexR < 1.55) {
    const nexAng = Math.atan2(ndy / 0.2, ndx / 0.38);
    const ripple = 0.5 + 0.5 * Math.sin(nexR * 10.5 - t * 2.2 + nexAng * 2.0);
    const ringEnv = Math.exp(-Math.pow((nexR - 0.72) / 0.34, 2)) * Math.pow(ripple, 2.2);
    const heartPool = Math.exp(-Math.pow(nexR / 0.4, 2)) * (0.45 + 0.55 * communing.pulseLevel);
    const nexIntensity = Math.max(heartPool * 0.62, ringEnv * 0.56) * blend;
    if (nexIntensity > 0.14 && nexIntensity > bestIntensity * 0.85) {
      const activeEnt = communing.entities[communing.activeEntityIndex];
      const mixCol = lerpRGB(
        avatarOutboundCol,
        activeEnt ? activeEnt.accentColor : avatarHaloCol,
        0.5 + 0.5 * Math.sin(t * 1.6 + nexR * 2.4),
      );
      bestIntensity = Math.max(bestIntensity, nexIntensity);
      bestColor = lerpRGB(mixCol, { r: 248, g: 252, b: 255 }, heartPool * 0.55);
      bestChar = heartPool > 0.65 ? '*' : ringEnv > 0.48 ? '~' : '·';
      bestInFront = true;
    }
  }

  // 3. Braided Bidirectional Collaborative Streams between the zoomed-out avatar and the huddled beings
  const avatarSeatX = 0.0;
  const avatarSeatY = communing.avatarOffsetY;
  for (let i = 0; i < communing.entities.length; i++) {
    const ent = communing.entities[i];
    if (ent.activity <= 0.05) continue;

    const toEx = ent.x - avatarSeatX;
    const toEy = ent.y - avatarSeatY;
    const fullDist = Math.max(0.3, Math.hypot(toEx, toEy));
    const ux = toEx / fullDist;
    const uy = toEy / fullDist;

    const p0x = avatarSeatX + ux * 0.34;
    const p0y = avatarSeatY + uy * 0.34;
    const p2x = ent.x - ux * 0.18;
    const p2y = ent.y - uy * 0.18;

    const stream = evaluateCurvedStream(
      nx,
      ny,
      p0x,
      p0y,
      p2x,
      p2y,
      ent.streamCurve,
      ent.direction,
      ent.activity,
      ent.streamPhase,
      avatarOutboundCol,
      ent.accentColor,
      cellSeed,
    );
    if (stream && stream.intensity > bestIntensity * 0.72) {
      bestIntensity = Math.max(bestIntensity, stream.intensity);
      bestColor = stream.color;
      bestChar = stream.char;
      bestInFront = true;
    }
  }

  // 4. Delicate faint inter-being resonance arcs linking the 3 huddled beings across the upper canopy
  if (communing.entities.length >= 3) {
    const pairs: Array<[number, number]> = [
      [0, 1],
      [1, 2],
    ];
    for (let p = 0; p < pairs.length; p++) {
      const a = communing.entities[pairs[p][0]];
      const b = communing.entities[pairs[p][1]];
      const pairActivity = Math.min(a.activity, b.activity) * 0.52;
      if (pairActivity < 0.08) continue;
      const arc = evaluateCurvedStream(
        nx,
        ny,
        a.x,
        a.y,
        b.x,
        b.y,
        -0.14,
        p === 0 ? 1 : -1,
        pairActivity,
        t * 1.5 + p * 1.7,
        a.accentColor,
        b.accentColor,
        cellSeed,
      );
      if (arc && arc.intensity * 0.7 > bestIntensity) {
        bestIntensity = arc.intensity * 0.7;
        bestColor = arc.color;
        bestChar = arc.char;
        bestInFront = false;
      }
    }
  }

  if (bestIntensity < 0.09 && bestOcclusion < 0.15) {
    return null;
  }

  return {
    intensity: bestIntensity,
    color: bestColor,
    char: bestChar,
    occlusion: bestOcclusion,
    inFrontOfAvatar: bestInFront,
  };
}
