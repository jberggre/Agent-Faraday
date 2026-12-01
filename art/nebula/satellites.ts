import { clamp, lerp, lerpRGB, smoothstep } from './phases';
import type {
  NebulaPhase,
  RGB,
  SatelliteInteraction,
  SatelliteKind,
  SatelliteState,
} from './types';

export const MAX_SATELLITES = 6;
export const DEFAULT_SATELLITE_COUNT = 2;

interface OrbitBlueprint {
  kind: SatelliteKind;
  semiMajor: number;
  semiMinor: number;
  tilt: number; // radians
  speed: number; // radians/sec (signed for prograde/retrograde)
  phaseOffset: number;
  radius: number;
  baseColor: RGB;
  highlightColor: RGB;
}

const ORBIT_BLUEPRINTS: OrbitBlueprint[] = [
  {
    // 1. Warm pearl-gold crescent moon
    kind: 'moon',
    semiMajor: 1.28,
    semiMinor: 0.46,
    tilt: -0.26,
    speed: 0.46,
    phaseOffset: 0.55,
    radius: 0.088,
    baseColor: { r: 248, g: 196, b: 122 },
    highlightColor: { r: 255, g: 246, b: 222 },
  },
  {
    // 2. Icy cerulean ringed moonlet
    kind: 'ringed',
    semiMajor: 1.48,
    semiMinor: 0.52,
    tilt: 0.22,
    speed: -0.34,
    phaseOffset: 3.45,
    radius: 0.084,
    baseColor: { r: 96, g: 204, b: 255 },
    highlightColor: { r: 230, g: 248, b: 255 },
  },
  {
    // 3. Friendly amber starlight probe satellite
    kind: 'probe',
    semiMajor: 1.16,
    semiMinor: 0.58,
    tilt: 0.34,
    speed: 0.62,
    phaseOffset: 2.15,
    radius: 0.072,
    baseColor: { r: 255, g: 158, b: 74 },
    highlightColor: { r: 255, g: 242, b: 206 },
  },
  {
    // 4. Soft rose-quartz cosmic moon
    kind: 'moon',
    semiMajor: 1.62,
    semiMinor: 0.44,
    tilt: -0.14,
    speed: 0.29,
    phaseOffset: 4.95,
    radius: 0.078,
    baseColor: { r: 242, g: 146, b: 186 },
    highlightColor: { r: 255, g: 236, b: 245 },
  },
  {
    // 5. Seafoam star-beacon satellite
    kind: 'probe',
    semiMajor: 1.38,
    semiMinor: 0.62,
    tilt: -0.36,
    speed: -0.51,
    phaseOffset: 1.32,
    radius: 0.068,
    baseColor: { r: 82, g: 232, b: 208 },
    highlightColor: { r: 224, g: 255, b: 248 },
  },
  {
    // 6. Pale lavender ringed moon
    kind: 'ringed',
    semiMajor: 1.56,
    semiMinor: 0.56,
    tilt: 0.12,
    speed: 0.38,
    phaseOffset: 5.75,
    radius: 0.08,
    baseColor: { r: 188, g: 174, b: 255 },
    highlightColor: { r: 242, g: 238, b: 255 },
  },
];

function getPhaseSpeedMultiplier(phase: NebulaPhase): number {
  switch (phase) {
    case 'sleeping':
      return 0.42;
    case 'melancholy':
      return 0.56;
    case 'idle':
      return 0.85;
    case 'affection':
      return 0.82;
    case 'wonder':
      return 0.78;
    case 'thinking':
      return 0.96;
    case 'excited':
      return 1.42;
    case 'overheating':
      return 1.12;
  }
}

function sampleOrbitPosition(
  bp: OrbitBlueprint,
  angle: number,
): { x: number; y: number; z: number } {
  const cosA = Math.cos(angle);
  const sinA = Math.sin(angle);
  const lx = cosA * bp.semiMajor;
  const ly = sinA * bp.semiMinor;
  const cosT = Math.cos(bp.tilt);
  const sinT = Math.sin(bp.tilt);
  return {
    x: lx * cosT - ly * sinT,
    y: lx * sinT + ly * cosT,
    z: sinA, // -1 behind avatar, +1 in front of avatar
  };
}

/**
 * Computes the 3D elliptical orbital states for `count` orbiting moons & satellites.
 */
export function computeSatellites(
  time: number,
  count: number,
  phase: NebulaPhase,
  reducedMotion: boolean = false,
): SatelliteState[] {
  const clampedCount = Math.max(0, Math.min(MAX_SATELLITES, Math.floor(count)));
  if (clampedCount === 0) {
    return [];
  }

  const speedScale = getPhaseSpeedMultiplier(phase) * (reducedMotion ? 0.3 : 1.0);
  const result: SatelliteState[] = new Array(clampedCount);

  for (let i = 0; i < clampedCount; i++) {
    const bp = ORBIT_BLUEPRINTS[i];
    const angularRate = bp.speed * speedScale;
    const angle = bp.phaseOffset + time * angularRate;
    const pos = sampleOrbitPosition(bp, angle);

    const eps = 0.05;
    const prev = sampleOrbitPosition(bp, angle - Math.sign(bp.speed) * eps);
    const vx = (pos.x - prev.x) / eps;
    const vy = (pos.y - prev.y) / eps;

    // 5 stardust wake breadcrumbs trailing behind the moon along its exact orbit
    const trail: Array<{ x: number; y: number; z: number }> = [];
    const trailStep = Math.sign(bp.speed) * (phase === 'excited' ? 0.14 : 0.105);
    for (let k = 1; k <= 5; k++) {
      trail.push(sampleOrbitPosition(bp, angle - trailStep * k));
    }

    // Perspective radius boost when gliding across the front hemisphere
    const depthScale = lerp(0.82, 1.18, (pos.z + 1) * 0.5);

    result[i] = {
      id: i,
      kind: bp.kind,
      x: pos.x,
      y: pos.y,
      z: pos.z,
      vx,
      vy,
      radius: bp.radius * depthScale,
      angle,
      baseColor: bp.baseColor,
      highlightColor: bp.highlightColor,
      trail,
      focusGlow: 0,
    };
  }

  return result;
}

/**
 * Periodically selects an orbiting moon/satellite for the avatar to focus on
 * and interact with (or honors an explicit user-clicked satellite focus).
 */
export function computeSatelliteInteraction(
  time: number,
  satellites: SatelliteState[],
  phase: NebulaPhase,
  forcedFocus?: { index: number; startTime: number } | null,
): SatelliteInteraction | null {
  if (satellites.length === 0) {
    return null;
  }

  let focusedIndex = -1;
  let focusStrength = 0;

  // 1. Check user-clicked moon interaction override (4.2s playful response)
  if (
    forcedFocus &&
    forcedFocus.index >= 0 &&
    forcedFocus.index < satellites.length &&
    time >= forcedFocus.startTime
  ) {
    const age = time - forcedFocus.startTime;
    const duration = 4.2;
    if (age < duration) {
      focusedIndex = forcedFocus.index;
      focusStrength =
        smoothstep(0.0, 0.45, age) * smoothstep(duration, duration - 0.85, age);
    }
  }

  // 2. Autonomous periodic focus windows so avatars naturally notice & play with their moons
  if (focusedIndex < 0) {
    const cyclePeriod =
      phase === 'excited'
        ? 6.2
        : phase === 'thinking'
          ? 7.0
          : phase === 'sleeping'
            ? 12.0
            : phase === 'overheating'
              ? 7.8
              : 8.2;
    const activeWindow =
      phase === 'excited'
        ? 3.8
        : phase === 'thinking'
          ? 4.0
          : phase === 'sleeping'
            ? 3.2
            : 3.6;

    // Offset initial phase by 1.6s so users see an interaction fairly quickly after loading
    const shifted = Math.max(0, time + 1.6);
    const cycleNum = Math.floor(shifted / cyclePeriod);
    const localT = shifted - cycleNum * cyclePeriod;

    if (localT < activeWindow) {
      // Deterministic candidate selection preferring a moon on the visible front/side arc
      const basePick = (cycleNum * 7 + 3) % satellites.length;
      let bestIdx = basePick;
      if (satellites[bestIdx].z < -0.55 && satellites.length > 1) {
        let bestZ = satellites[bestIdx].z;
        for (let i = 0; i < satellites.length; i++) {
          const idx = (basePick + i) % satellites.length;
          if (satellites[idx].z > bestZ) {
            bestZ = satellites[idx].z;
            bestIdx = idx;
          }
        }
      }
      focusedIndex = bestIdx;
      focusStrength =
        smoothstep(0.0, 0.65, localT) *
        smoothstep(activeWindow, activeWindow - 0.75, localT);
    }
  }

  if (focusedIndex < 0 || focusStrength <= 0.005) {
    return null;
  }

  const target = satellites[focusedIndex];

  // Apply lively response glow & subtle orbital bob directly onto the focused moon
  target.focusGlow = focusStrength;
  const bobAmp = phase === 'excited' ? 0.042 : phase === 'sleeping' ? 0.012 : 0.024;
  const bobWave = Math.sin(time * (phase === 'excited' ? 7.5 : 4.2)) * bobAmp * focusStrength;
  target.y += bobWave;
  target.radius *= 1 + focusStrength * (phase === 'excited' ? 0.24 : 0.14);

  // Bounded gaze direction pointing cleanly toward the focused moon
  const dist = Math.max(0.001, Math.sqrt(target.x * target.x + target.y * target.y));
  const gazeMag = phase === 'sleeping' ? 0.06 : phase === 'excited' ? 0.19 : 0.165;
  const targetGazeX = clamp((target.x / dist) * gazeMag, -0.2, 0.2);
  const targetGazeY = clamp((target.y / dist) * gazeMag * 0.85, -0.16, 0.16);

  const kind: SatelliteInteraction['kind'] =
    phase === 'thinking' || phase === 'wonder'
      ? 'scan'
      : phase === 'excited' || phase === 'affection'
        ? 'play'
        : phase === 'overheating'
          ? 'cool'
          : phase === 'sleeping' || phase === 'melancholy'
            ? 'dream'
            : 'glance';

  return {
    focusedIndex,
    focusStrength,
    targetGazeX,
    targetGazeY,
    moonX: target.x,
    moonY: target.y,
    moonZ: target.z,
    interactionPhase: time * (phase === 'excited' ? 5.6 : phase === 'thinking' ? 3.8 : 2.8),
    kind,
  };
}

export interface SatelliteCellOverlay {
  intensity: number;
  color: RGB;
  char?: string;
  inFront: boolean;
}

/**
 * Evaluates all orbiting moons, ringed moonlets, probes, stardust wakes,
 * and active avatar-to-moon interaction beams at normalized cell (sx, sy).
 */
export function evaluateSatellitesAtCell(
  sx: number,
  sy: number,
  t: number,
  satellites: SatelliteState[] | undefined,
  interaction: SatelliteInteraction | null | undefined,
  cellSeed: number,
): SatelliteCellOverlay | null {
  if (!satellites || satellites.length === 0) {
    return null;
  }

  let bestIntensity = 0;
  let bestColor: RGB = { r: 255, g: 240, b: 210 };
  let bestChar: string | undefined;
  let bestInFront = false;

  // 1. Evaluate each moon/satellite body, rings/wings, halo, and stardust trail
  for (let i = 0; i < satellites.length; i++) {
    const sat = satellites[i];
    const inFront = sat.z >= -0.05;
    const dx = sx - sat.x;
    const dy = sy - sat.y;
    const distSq = dx * dx + dy * dy;

    // Fast bounding reject for body + rings + halo
    const maxBodyR = sat.radius * 3.4;
    if (distSq < maxBodyR * maxBodyR) {
      const dist = Math.sqrt(distSq);
      const normD = dist / sat.radius;

      // Directional lighting from the luminous celestial avatar at (0, 0)
      const toCenterLen = Math.max(0.001, Math.sqrt(sat.x * sat.x + sat.y * sat.y));
      const lx = -sat.x / toCenterLen;
      const ly = -sat.y / toCenterLen;
      const ndotl = dist > 0.0005 ? (dx / dist) * lx + (dy / dist) * ly : 0.65;
      const litFactor = clamp(0.46 + 0.54 * ndotl + sat.focusGlow * 0.35, 0.24, 1.15);

      const depthDim = inFront ? 1.0 : 0.68;

      // Core orb body
      if (normD < 1.18) {
        const bodyEnv = smoothstep(1.18, 0.28, normD);
        const coreIntensity = bodyEnv * (0.95 + sat.focusGlow * 0.45) * litFactor * depthDim;
        if (coreIntensity > bestIntensity) {
          bestIntensity = coreIntensity;
          bestColor = lerpRGB(sat.baseColor, sat.highlightColor, clamp((litFactor - 0.35) * 0.95 + sat.focusGlow * 0.45, 0, 1));
          bestInFront = inFront;
          if (sat.kind === 'probe') {
            bestChar = normD < 0.55 ? (sat.focusGlow > 0.4 ? '*' : 'O') : 'o';
          } else {
            bestChar =
              normD < 0.48
                ? litFactor > 0.72 || sat.focusGlow > 0.35
                  ? '@'
                  : 'O'
                : litFactor > 0.62
                  ? 'O'
                  : 'o';
          }
        }
      }

      // Kind-specific ornament: miniature Saturn ring or twin solar probe wings
      if (sat.kind === 'ringed') {
        const rTilt = 0.38;
        const rx = dx * Math.cos(rTilt) - dy * Math.sin(rTilt);
        const ry = dx * Math.sin(rTilt) + dy * Math.cos(rTilt);
        const ringEllip = Math.sqrt(Math.pow(rx / (sat.radius * 2.15), 2) + Math.pow(ry / (sat.radius * 0.62), 2));
        const ringBand = Math.exp(-Math.pow((ringEllip - 1.0) / 0.22, 2));
        if (ringBand > 0.25 && normD > 0.82) {
          const ringIntensity = ringBand * (0.78 + sat.focusGlow * 0.35) * depthDim;
          if (ringIntensity > bestIntensity) {
            bestIntensity = ringIntensity;
            bestColor = lerpRGB(sat.baseColor, sat.highlightColor, 0.55);
            bestChar = Math.abs(rx) > sat.radius * 1.35 ? '-' : '~';
            bestInFront = inFront;
          }
        }
      } else if (sat.kind === 'probe') {
        // Horizontal miniature solar wings (`=O=`) rotating subtly with orbit
        const wingAngle = -0.22 + Math.sin(t * 1.4 + sat.id) * 0.16;
        const wx = dx * Math.cos(wingAngle) - dy * Math.sin(wingAngle);
        const wy = dx * Math.sin(wingAngle) + dy * Math.cos(wingAngle);
        if (Math.abs(wx) > sat.radius * 0.85 && Math.abs(wx) < sat.radius * 2.35 && Math.abs(wy) < sat.radius * 0.46) {
          const wingEnv = smoothstep(sat.radius * 2.35, sat.radius * 1.15, Math.abs(wx)) *
            smoothstep(sat.radius * 0.46, sat.radius * 0.1, Math.abs(wy));
          const wingIntensity = wingEnv * (0.85 + sat.focusGlow * 0.35) * depthDim;
          if (wingIntensity > bestIntensity) {
            bestIntensity = wingIntensity;
            bestColor = lerpRGB(sat.baseColor, { r: 132, g: 222, b: 255 }, 0.45);
            bestChar = Math.abs(wx) < sat.radius * 1.55 ? '=' : '-';
            bestInFront = inFront;
          }
        }
      }

      // Focus sparkle halo when the avatar is actively looking at / interacting with this moon!
      if (sat.focusGlow > 0.08 && normD >= 1.05 && normD < 3.15) {
        const ang = Math.atan2(dy, dx);
        const sparkRays = Math.pow(Math.max(0, Math.cos(ang * 4 + t * 3.2)), 6);
        const ringPulse = Math.exp(-Math.pow((normD - (1.85 + 0.3 * Math.sin(t * 5.2))) / 0.42, 2));
        const haloVal = (ringPulse * 0.55 + sparkRays * Math.exp(-Math.pow((normD - 1.7) / 0.72, 2)) * 0.78) * sat.focusGlow;
        if (haloVal > 0.18 && haloVal > bestIntensity) {
          bestIntensity = haloVal;
          bestColor = lerpRGB(sat.highlightColor, { r: 255, g: 244, b: 196 }, 0.45);
          bestChar = sparkRays > 0.55 ? '+' : ringPulse > 0.6 ? '·' : '*';
          bestInFront = true;
        }
      }
    }

    // Stardust orbital wake breadcrumbs behind each moon
    for (let k = 0; k < sat.trail.length; k++) {
      const tp = sat.trail[k];
      const tdx = sx - tp.x;
      const tdy = sy - tp.y;
      const td2 = tdx * tdx + tdy * tdy;
      const tr = sat.radius * (0.62 - k * 0.075);
      if (td2 < tr * tr * 2.2) {
        const fade = (1 - k / (sat.trail.length + 0.5)) * (0.48 + sat.focusGlow * 0.42) * (tp.z >= 0 ? 1.0 : 0.55);
        const wakeEnv = Math.exp(-td2 / Math.max(0.0004, tr * tr * 0.65)) * fade;
        if (wakeEnv > 0.12 && wakeEnv > bestIntensity) {
          bestIntensity = wakeEnv;
          bestColor = lerpRGB(sat.baseColor, sat.highlightColor, 0.35 + sat.focusGlow * 0.35);
          bestChar = k === 0 && sat.focusGlow > 0.3 ? ':' : k < 2 ? '·' : '.';
          bestInFront = tp.z >= -0.05;
        }
      }
    }
  }

  // 2. Active Avatar-to-Moon Interaction Tether (stardust arc / scan pulse / cool breeze / play sparks)
  if (interaction && interaction.focusStrength > 0.06) {
    const mx = interaction.moonX;
    const my = interaction.moonY;
    const mDist = Math.max(0.25, Math.sqrt(mx * mx + my * my));
    const ux = mx / mDist;
    const uy = my / mDist;

    // Start beam gracefully outside the avatar's eyes/core and end just before the moon's rim
    const startR = 0.42;
    const endR = Math.max(startR + 0.15, mDist - 0.13);
    const segLen = endR - startR;

    // Project (sx, sy) onto line from (0,0) toward moon
    const proj = sx * ux + sy * uy;
    if (proj > startR && proj < endR) {
      const u = (proj - startR) / segLen; // 0 near avatar .. 1 near moon
      // Perpendicular signed distance with gentle organic cosmic wave curve
      const perp = -sx * uy + sy * ux;
      const waveFreq = interaction.kind === 'cool' ? 9.5 : interaction.kind === 'play' ? 7.5 : 5.5;
      const waveDir = interaction.kind === 'cool' ? 1 : -1; // cool breeze flows FROM moon TO warm avatar!
      const curveAmp = interaction.kind === 'scan' ? 0.025 : 0.058 * Math.sin(u * Math.PI);
      const curveOffset = Math.sin(u * waveFreq + waveDir * interaction.interactionPhase) * curveAmp;
      const distToCurve = Math.abs(perp - curveOffset);

      const beamWidth = interaction.kind === 'cool' ? 0.062 : 0.046;
      if (distToCurve < beamWidth * 1.7) {
        const transverse = Math.exp(-Math.pow(distToCurve / beamWidth, 2));
        const endFade = smoothstep(0.0, 0.16, u) * smoothstep(1.0, 0.82, u);

        // Traveling sparkle packets along the tether so the interaction feels alive and directional!
        const packetFreq = interaction.kind === 'scan' ? 22 : interaction.kind === 'play' ? 16 : 12;
        const packetWave = 0.5 + 0.5 * Math.sin(u * packetFreq + waveDir * interaction.interactionPhase * 1.45);
        const sparkGate = Math.pow(packetWave, interaction.kind === 'scan' ? 3.5 : 2.2);

        const tetherIntensity =
          transverse *
          endFade *
          (0.18 + 0.82 * sparkGate) *
          interaction.focusStrength *
          (interaction.kind === 'dream' ? 0.52 : interaction.kind === 'play' ? 0.96 : 0.8);

        if (tetherIntensity > 0.14 && tetherIntensity > bestIntensity) {
          bestIntensity = tetherIntensity;
          if (interaction.kind === 'cool') {
            bestColor = lerpRGB({ r: 86, g: 214, b: 255 }, { r: 215, g: 250, b: 255 }, sparkGate);
            bestChar = sparkGate > 0.65 ? '~' : '·';
          } else if (interaction.kind === 'scan') {
            bestColor = lerpRGB({ r: 92, g: 204, b: 255 }, { r: 255, g: 196, b: 96 }, u);
            bestChar = sparkGate > 0.72 ? ':' : '·';
          } else if (interaction.kind === 'play') {
            bestColor = lerpRGB({ r: 255, g: 194, b: 78 }, { r: 108, g: 244, b: 224 }, (u + cellSeed * 0.3) % 1);
            bestChar = sparkGate > 0.72 ? '+' : sparkGate > 0.42 ? '*' : '·';
          } else if (interaction.kind === 'dream') {
            bestColor = { r: 196, g: 184, b: 252 };
            bestChar = sparkGate > 0.6 ? '·' : '.';
          } else {
            bestColor = lerpRGB({ r: 120, g: 210, b: 255 }, { r: 255, g: 204, b: 120 }, u);
            bestChar = sparkGate > 0.7 ? '+' : sparkGate > 0.4 ? '·' : '.';
          }
          bestInFront = true;
        }
      }
    }
  }

  if (bestIntensity < 0.1) {
    return null;
  }

  return {
    intensity: bestIntensity,
    color: bestColor,
    char: bestChar,
    inFront: bestInFront,
  };
}
