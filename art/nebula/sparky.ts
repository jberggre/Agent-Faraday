import { clamp, lerp, lerpRGB, smoothstep } from './phases';
import type { NebulaFrameState, RGB } from './types';

export interface FieldSample {
  intensity: number;
  color: RGB;
  forceChar?: string;
}

const SPARKY_BLUE_DEEP: RGB = { r: 28, g: 112, b: 224 };
const SPARKY_BLUE_BRIGHT: RGB = { r: 78, g: 210, b: 255 };
const SPARKY_IDLE_BLUE: RGB = { r: 68, g: 178, b: 248 };
const SPARKY_IDLE_ORANGE: RGB = { r: 244, g: 146, b: 54 };
const SPARKY_ORANGE_DEEP: RGB = { r: 224, g: 102, b: 26 };
const SPARKY_ORANGE_BRIGHT: RGB = { r: 255, g: 176, b: 64 };
const SPARKY_HOT_RED_ORANGE: RGB = { r: 255, g: 76, b: 32 };
const SPARKY_WHITE_CORE: RGB = { r: 245, g: 252, b: 255 };

function electricNoise(x: number, y: number, t: number): number {
  const a = Math.sin(x * 4.1 + t * 2.4 + Math.cos(y * 3.7 - t * 1.8));
  const b = Math.cos(y * 5.8 - t * 2.1 + Math.sin(x * 4.9 + t * 2.6)) * 0.55;
  return (a + b) / 1.55;
}

/**
 * Evaluates Sparky — a friendly orange-and-blue humanoid electric ASCII face
 * supporting Idle, Thinking, Sleeping, Excited, and Overheating moods plus
 * mood-specific talking animations, gaze tracking, blinking, and ripples.
 */
export function evaluateSparkyField(
  sx: number,
  sy: number,
  t: number,
  state: NebulaFrameState,
  rippleBoost: number,
  cellSeed: number,
): FieldSample {
  const { params, gazeX, gazeY, blinkFactor, talkBlend, speech } = state;

  // Mood weights derived continuously from interpolated PhaseParameters
  const idleWeight = clamp(params.idleCalm, 0, 1);
  const wonderWeight = clamp(params.wonderWeight ?? 0, 0, 1);
  const affectionWeight = clamp(params.affectionWeight ?? 0, 0, 1);
  const melancholyWeight = clamp(params.melancholyWeight ?? 0, 0, 1);
  const sleepWeight = clamp((0.35 - params.eyelidOpenness) / 0.22, 0, 1);
  const overheatWeight = clamp((params.browFurrow - 0.2) / 0.6, 0, 1);
  const excitedWeight = clamp(((params.smileCurve - 0.45) / 0.5) * (1 - affectionWeight), 0, 1);
  const thinkingWeight = clamp(
    (1 - idleWeight) *
      (1 - sleepWeight) *
      (1 - overheatWeight) *
      (1 - excitedWeight * 0.85) *
      (1 - wonderWeight) *
      (1 - affectionWeight) *
      (1 - melancholyWeight),
    0,
    1,
  );
  const communePulse = state.communing?.pulseLevel ?? 0;

  // Subtle lively float/bob + expressive speech head emphasis!
  const talkBob =
    speech.level *
    (0.014 + excitedWeight * 0.022 + overheatWeight * 0.015) *
    Math.sin(speech.cadencePhase * 0.9);
  const bobAmp =
    lerp(0.016, 0.03, excitedWeight + affectionWeight * 0.35) *
    (1 - overheatWeight * 0.6) *
    (1 - idleWeight * 0.55) *
    (1 - melancholyWeight * 0.45);
  const melancholyDroopY = melancholyWeight * 0.035;
  const y = sy - Math.sin(t * params.breathRate) * bobAmp - talkBob - melancholyDroopY;
  const x = sx;

  // Dynamic electric palette driven by active color theme (defaults to Classic deep blue & fiery orange)
  const tc = state.themeColors;
  const basePrimaryBright = tc ? tc.primaryBright : SPARKY_BLUE_BRIGHT;
  const basePrimaryIdle = tc ? tc.primaryIdle : SPARKY_IDLE_BLUE;
  const basePrimaryDeep = tc ? tc.primaryDeep : SPARKY_BLUE_DEEP;
  const baseSecondaryBright = tc ? tc.secondaryBright : SPARKY_ORANGE_BRIGHT;
  const baseSecondaryIdle = tc ? tc.secondaryIdle : SPARKY_IDLE_ORANGE;
  const baseSecondaryDeep = tc ? tc.secondaryDeep : SPARKY_ORANGE_DEEP;

  let primaryBlue = lerpRGB(
    basePrimaryBright,
    { r: 118, g: 158, b: 238 },
    sleepWeight * 0.45 + melancholyWeight * 0.52,
  );
  primaryBlue = lerpRGB(primaryBlue, basePrimaryIdle, idleWeight * 0.72);
  primaryBlue = lerpRGB(primaryBlue, { r: 120, g: 242, b: 255 }, wonderWeight * 0.42 + communePulse * 0.22);

  const secondaryBlue = lerpRGB(
    basePrimaryDeep,
    { r: 54, g: 76, b: 148 },
    sleepWeight * 0.45 + idleWeight * 0.25 + melancholyWeight * 0.45,
  );

  let primaryOrange = lerpRGB(
    baseSecondaryBright,
    SPARKY_HOT_RED_ORANGE,
    overheatWeight * 0.55,
  );
  primaryOrange = lerpRGB(primaryOrange, { r: 255, g: 132, b: 162 }, affectionWeight * 0.68);
  primaryOrange = lerpRGB(primaryOrange, { r: 164, g: 196, b: 245 }, melancholyWeight * 0.52);
  primaryOrange = lerpRGB(primaryOrange, baseSecondaryIdle, idleWeight * 0.68);

  const deepOrange = lerpRGB(
    baseSecondaryDeep,
    { r: 196, g: 48, b: 22 },
    overheatWeight * 0.58,
  );

  const eNoise = electricNoise(
    x * 1.4,
    y * 1.4,
    t * (0.42 + params.swirlSpeed * 0.75 + speech.level * 0.45),
  );
  const fastArc = Math.sin(x * 14 - y * 9 + t * (4.5 + params.swirlSpeed * 4.5) + eNoise * 2.8);

  // 1) Rounder, Friendly Cosmic Head Silhouette + Swirling Nebular Dust & Starry Halo
  // Soft rounded contour (gentle chin curve instead of a narrow taper) that dissolves into nebular dust
  const chinTaper =
    y > 0 ? 1 - clamp((y * y) / 1.55, 0, 0.12) : 1 - clamp((y * y) / 1.9, 0, 0.04);
  const jawStretch = y > 0.25 ? 1 + speech.syllable * 0.065 * (1 - sleepWeight * 0.6) : 1;
  const headX = x / (0.85 * chinTaper);
  const headY = (y + 0.01) / (0.86 * jawStretch);
  const headR = Math.sqrt(headX * headX + headY * headY);

  // Softer, cloud-diffused outer head rim that blends into the surrounding nebula dust
  const headRim = Math.exp(-Math.pow((headR - 0.97 + eNoise * 0.035) / 0.135, 2));
  const faceInteriorMask = smoothstep(1.08, 0.78, headR + eNoise * 0.04);
  const faceAmbient =
    faceInteriorMask *
    (0.14 + 0.085 * Math.max(0, eNoise + 0.35) + 0.04 * Math.sin(y * 9 - t * 1.8));

  // Dusty, starry nebular cloud aura surrounding & forming Sparky (headR ~ 0.68 .. 1.48)
  const rRadial = Math.sqrt(x * x + y * y);
  const thetaRadial = Math.atan2(y, x);
  const nebulaSwirlAngle =
    thetaRadial + t * (0.08 + params.swirlSpeed * 0.28) + 0.45 / (rRadial + 0.4);
  const dustNoiseA = electricNoise(
    Math.cos(nebulaSwirlAngle) * rRadial * 1.6,
    Math.sin(nebulaSwirlAngle) * rRadial * 1.6,
    t * 0.35,
  );
  const dustNoiseB = electricNoise(x * 2.7 - dustNoiseA * 0.5, y * 2.7 + dustNoiseA * 0.5, -t * 0.28);
  const dustHaloBand =
    Math.exp(-Math.pow((headR - (1.08 + dustNoiseA * 0.14)) / 0.34, 2)) *
    smoothstep(0.62, 0.92, headR);
  const dustWisps =
    0.52 +
    0.48 * Math.sin(nebulaSwirlAngle * 3.0 - rRadial * 4.2 + dustNoiseB * 2.2) * 0.6 +
    0.35 * dustNoiseA;
  const nebulaDustCloud =
    dustHaloBand *
    clamp(dustWisps, 0.18, 1.0) *
    (0.24 + 0.14 * (1 - sleepWeight * 0.5));
  // Alternating pockets of warm nebular orange dust and deep cosmic blue gas
  const dustOrangeMix = clamp(
    0.42 + 0.48 * Math.sin(thetaRadial * 2.0 - rRadial * 3.4 + dustNoiseA * 2.4 + t * 0.4),
    0,
    1,
  );

  // Friendly electric ear/temple energy nodes adjusted for the rounder head silhouette
  const earDistL = Math.sqrt(Math.pow((x + 0.85) / 0.13, 2) + Math.pow((y + 0.03) / 0.22, 2));
  const earDistR = Math.sqrt(Math.pow((x - 0.85) / 0.13, 2) + Math.pow((y + 0.03) / 0.22, 2));
  const earGlow =
    (Math.exp(-Math.pow(earDistL - 0.65, 2) / 0.24) +
      Math.exp(-Math.pow(earDistR - 0.65, 2) / 0.24)) *
    (0.54 + speech.level * 0.35 + communePulse * 0.52);

  // Soft cloudy nebula wisp base under chin instead of a rigid mechanical neck
  const neckMask =
    y > 0.72 && y < 1.12
      ? Math.exp(-Math.pow(x / (0.36 + (y - 0.72) * 0.55), 2)) *
        smoothstep(1.12, 0.76, y) *
        (0.24 + 0.12 * Math.max(0, dustNoiseA))
      : 0;

  // 2) Electric Hair / Crown Arcs
  // In Idle: calm, smooth, low resting electric fringe — noticeably tamer than Excited/Thinking/Overheating!
  let hairSparks = 0;
  let hairIsOrange = 0;
  if (y < -0.45 && Math.abs(x) < 1.16) {
    const crownAngle = Math.atan2(y + 0.35, x);
    const crownDist = Math.sqrt(x * x + Math.pow(y + 0.35, 2));
    const boltFreq = lerp(5, 11, excitedWeight * 0.5 + thinkingWeight * 0.2 + overheatWeight * 0.2);
    const boltWave = Math.sin(
      crownAngle * boltFreq +
        eNoise * (1.4 + params.turbulence * 2.5) -
        t * (1.2 + params.swirlSpeed * 2.4 + speech.level * 1.6),
    );
    const boltSpikes = Math.pow(Math.max(0, boltWave), lerp(1.5, 2.4, 1 - idleWeight - overheatWeight * 0.5));
    // When overheating ("too hot & sweating"), Sparky's hair wilts/droops slightly instead of spiking up wildly!
    const hairReach =
      lerp(0.65, 0.74, 1 - idleWeight) +
      params.flareIntensity * 0.24 * (1 - overheatWeight * 0.85) -
      overheatWeight * 0.05 +
      speech.level * (excitedWeight * 0.14 + overheatWeight * 0.06);
    const crownBand =
      Math.exp(-Math.pow((crownDist - hairReach) / lerp(0.22, 0.28, 1 - idleWeight), 2)) *
      smoothstep(-0.4, -0.74, y);
    hairSparks =
      crownBand *
      (0.24 + (0.42 + 0.46 * (1 - idleWeight)) * boltSpikes) *
      (0.46 + 0.55 * (1 - sleepWeight) + speech.level * 0.25);
    hairIsOrange = clamp(0.45 + 0.55 * Math.sin(crownAngle * 4 + t * 1.4), 0, 1);
  }

  // Overheating: Rising wavy heat-shimmer lines wafting upward + animated dripping cyan-blue sweat drops!
  let heatShimmerWaves = 0;
  let sweatDrops = 0;
  let sweatHighlight = 0;
  let sweatTail = 0;

  if (overheatWeight > 0.1) {
    // 1) Wavy rising heat-shimmer fumes wafting gently above his head & shoulders
    if (y < -0.58 && y > -1.06 && Math.abs(x) < 0.75) {
      const shimmerCols = [-0.46, 0.0, 0.46];
      for (let i = 0; i < shimmerCols.length; i++) {
        const cx = shimmerCols[i];
        const waveX = cx + Math.sin(y * 18 + t * 5.2 + i * 1.9) * 0.042;
        const envY = smoothstep(-1.05, -0.9, y) * smoothstep(-0.58, -0.7, y);
        const plume = Math.exp(-Math.pow((x - waveX) / 0.025, 2)) * envY;
        heatShimmerWaves = Math.max(heatShimmerWaves, plume * overheatWeight * 0.78);
      }
    }

    // 2) Prominent, unmistakable animated dripping cyan-blue teardrop sweat beads!
    const droplets = [
      // Big classic cartoon sweat drop on upper-left temple/forehead
      {
        baseX: -0.54,
        startY: -0.44,
        travelY: 0.22,
        speed: 0.52,
        phase: 0.15,
        scale: 1.38,
      },
      // Right temple/outer-brow big dripping sweat drop
      {
        baseX: 0.58,
        startY: -0.32,
        travelY: 0.26,
        speed: 0.6,
        phase: 0.55,
        scale: 1.32,
      },
      // Upper-right forehead sweat bead
      {
        baseX: 0.25,
        startY: -0.48,
        travelY: 0.14,
        speed: 0.45,
        phase: 0.82,
        scale: 1.05,
      },
      // Left outer-cheek dripping sweat drop
      {
        baseX: -0.68,
        startY: 0.02,
        travelY: 0.24,
        speed: 0.58,
        phase: 0.42,
        scale: 1.18,
      },
      // Right lower-cheek dripping sweat drop
      {
        baseX: 0.68,
        startY: 0.1,
        travelY: 0.22,
        speed: 0.54,
        phase: 0.08,
        scale: 1.12,
      },
    ];

    for (let i = 0; i < droplets.length; i++) {
      const d = droplets[i];
      const cycle = (t * d.speed + d.phase) % 1;
      const dripProgress = cycle * cycle;
      const lifeEnv = smoothstep(0.0, 0.1, cycle) * smoothstep(1.0, 0.85, cycle);
      const dropX = d.baseX;
      const dropY = d.startY + dripProgress * d.travelY;

      const dx = (x - dropX) / d.scale;
      const dy = (y - dropY) / d.scale;

      // Teardrop anatomy: rounded lower bulb (dy around 0) + tapered upper tail (dy in -0.15..0)
      if (Math.abs(dx) < 0.14 && dy > -0.17 && dy < 0.1) {
        const bulbDist = Math.sqrt(Math.pow(dx / 0.062, 2) + Math.pow(dy / 0.064, 2));
        const bulb = Math.exp(-bulbDist * bulbDist * 1.35) * lifeEnv * overheatWeight;

        let tail = 0;
        if (dy < 0 && dy > -0.155) {
          const tailProgress = clamp(-dy / 0.145, 0, 1);
          const halfWidth = lerp(0.048, 0.01, tailProgress);
          tail =
            Math.exp(-Math.pow(dx / halfWidth, 2)) *
            (1 - tailProgress * 0.3) *
            lifeEnv *
            overheatWeight;
        }

        const dropVal = Math.max(bulb * 1.45, tail * 1.25);
        if (dropVal > sweatDrops) {
          sweatDrops = dropVal;
          sweatTail = tail > bulb ? tail : 0;
        }

        const glintDist = Math.sqrt(Math.pow(dx + 0.02, 2) + Math.pow(dy + 0.016, 2));
        const glint = Math.exp(-Math.pow(glintDist / 0.025, 2)) * lifeEnv * overheatWeight;
        sweatHighlight = Math.max(sweatHighlight, glint);
      }
    }
  }

  // Thinking: Classic ascending 3-orb thought-bubble trail rising off Sparky's upper-right temple!
  let thoughtOrbit = 0;
  if (thinkingWeight > 0.2) {
    const pulse = 1 + speech.level * 0.35 + 0.12 * Math.sin(t * 2.8);
    // Small dot closest to temple
    const b1x = 0.72 + Math.sin(t * 1.4) * 0.02;
    const b1y = -0.54 + Math.cos(t * 1.4) * 0.02;
    const d1 = Math.sqrt((x - b1x) * (x - b1x) + (y - b1y) * (y - b1y));
    // Medium floating thought orb
    const b2x = 0.88 + Math.sin(t * 1.4 - 0.7) * 0.03;
    const b2y = -0.71 + Math.cos(t * 1.4 - 0.7) * 0.025;
    const d2 = Math.sqrt((x - b2x) * (x - b2x) + (y - b2y) * (y - b2y));
    // Large luminous orbiting idea cloud/ring
    const b3x = 1.07 + Math.sin(t * 1.4 - 1.3) * 0.04;
    const b3y = -0.9 + Math.cos(t * 1.4 - 1.3) * 0.03;
    const d3 = Math.sqrt((x - b3x) * (x - b3x) + (y - b3y) * (y - b3y));
    const cloudRing =
      Math.exp(-Math.pow((d3 - 0.115 * pulse) / 0.042, 2)) +
      Math.exp(-Math.pow(d3 / 0.06, 2)) * 0.6;

    thoughtOrbit =
      (Math.exp(-Math.pow(d1 / 0.046, 2)) * 0.85 +
        Math.exp(-Math.pow(d2 / 0.072, 2)) * 0.95 +
        cloudRing * 1.05) *
      thinkingWeight *
      (0.95 + speech.level * 0.35);
  }

  // Excited: Joyful twinkling 4-point celebration starbursts popping around Sparky's head!
  let excitedSparkles = 0;
  if (excitedWeight > 0.2) {
    const starCoords = [
      { cx: -0.96, cy: -0.58, phase: 0.2 },
      { cx: 0.98, cy: -0.52, phase: 1.7 },
      { cx: -0.92, cy: 0.22, phase: 3.1 },
      { cx: 0.94, cy: 0.28, phase: 4.5 },
      { cx: 0.04, cy: -1.04, phase: 2.3 },
    ];
    for (let i = 0; i < starCoords.length; i++) {
      const sc = starCoords[i];
      const twinkle = Math.pow(0.5 + 0.5 * Math.sin(t * 4.4 + sc.phase + speech.level * 2.2), 1.6);
      const dx = Math.abs(x - sc.cx);
      const dy = Math.abs(y - sc.cy);
      // 4-point star cross shape
      const hArm = Math.exp(-Math.pow(dy / 0.025, 2)) * Math.exp(-Math.pow(dx / (0.11 * twinkle + 0.02), 2));
      const vArm = Math.exp(-Math.pow(dx / 0.025, 2)) * Math.exp(-Math.pow(dy / (0.11 * twinkle + 0.02), 2));
      excitedSparkles += Math.max(hArm, vArm) * twinkle * excitedWeight * 0.95;
    }
  }

  // Wonder: Drifting stargazing constellation sparkles floating upward around Sparky's temples
  let wonderSparkles = 0;
  if (wonderWeight > 0.15) {
    const wStars = [
      { cx: -0.92, cy: -0.68, phase: 0.4 },
      { cx: 0.94, cy: -0.62, phase: 1.9 },
      { cx: -0.62, cy: -0.96, phase: 3.1 },
      { cx: 0.66, cy: -0.94, phase: 4.4 },
      { cx: 0.0, cy: -1.06, phase: 2.2 },
    ];
    for (let i = 0; i < wStars.length; i++) {
      const ws = wStars[i];
      const driftY = Math.sin(t * 1.3 + ws.phase) * 0.04;
      const twinkle = Math.pow(0.5 + 0.5 * Math.sin(t * 2.8 + ws.phase), 1.4);
      const dx = Math.abs(x - ws.cx);
      const dy = Math.abs(y - (ws.cy + driftY));
      const cross = Math.max(
        Math.exp(-Math.pow(dy / 0.022, 2)) * Math.exp(-Math.pow(dx / (0.1 * twinkle + 0.02), 2)),
        Math.exp(-Math.pow(dx / 0.022, 2)) * Math.exp(-Math.pow(dy / (0.1 * twinkle + 0.02), 2)),
      );
      wonderSparkles = Math.max(wonderSparkles, cross * twinkle * wonderWeight * 1.05);
    }
  }

  // Affection: Warm floating rose-gold hearts drifting tenderly upward in the starry aura around Sparky
  let affectionHearts = 0;
  if (affectionWeight > 0.15) {
    const hSeeds = [
      { bx: -1.04, y0: 0.24, span: 0.92, speed: 0.26, phase: 0.12, scale: 0.088 },
      { bx: 1.06, y0: 0.28, span: 0.94, speed: 0.29, phase: 0.58, scale: 0.09 },
      { bx: -0.82, y0: -0.48, span: 0.58, speed: 0.23, phase: 0.38, scale: 0.072 },
      { bx: 0.84, y0: -0.44, span: 0.62, speed: 0.25, phase: 0.82, scale: 0.074 },
    ];
    for (let i = 0; i < hSeeds.length; i++) {
      const hs = hSeeds[i];
      const cycle = (t * hs.speed + hs.phase) % 1;
      const hy = hs.y0 - cycle * hs.span;
      const hx = hs.bx + Math.sin(cycle * Math.PI * 2 + i * 1.3) * 0.055;
      const fade = smoothstep(0.0, 0.16, cycle) * smoothstep(1.0, 0.72, cycle);
      const dx = (x - hx) / hs.scale;
      const dy = -(y - hy) / hs.scale;
      const heartEq = Math.pow(dx * dx + dy * dy - 1, 3) - dx * dx * dy * dy * dy;
      if (heartEq < 0.25) {
        affectionHearts = Math.max(
          affectionHearts,
          smoothstep(0.25, -0.18, heartEq) * fade * affectionWeight * 1.18,
        );
      }
    }
  }

  // Melancholy: Delicate shimmering silver-cyan stardust teardrops slipping softly from Sparky's lower outer eye corners!
  let melancholyTears = 0;
  let melancholyTearGlint = 0;
  if (melancholyWeight > 0.15) {
    const tearAnchors = [
      { bx: -0.41, y0: 0.02, span: 0.34, speed: 0.32, phase: 0.1 },
      { bx: 0.41, y0: 0.02, span: 0.34, speed: 0.32, phase: 0.58 },
    ];
    for (let i = 0; i < tearAnchors.length; i++) {
      const ta = tearAnchors[i];
      const cycle = (t * ta.speed + ta.phase) % 1;
      const dropY = ta.y0 + cycle * cycle * ta.span;
      const fade = smoothstep(0.0, 0.12, cycle) * smoothstep(1.0, 0.8, cycle);
      const tdx = x - ta.bx;
      const tdy = y - dropY;
      if (Math.abs(tdx) < 0.09 && tdy > -0.11 && tdy < 0.08) {
        const bulb = Math.exp(-(Math.pow(tdx / 0.044, 2) + Math.pow(tdy / 0.048, 2))) * fade * melancholyWeight;
        const tail =
          tdy < 0 && tdy > -0.1
            ? Math.exp(-Math.pow(tdx / lerp(0.032, 0.008, clamp(-tdy / 0.095, 0, 1)), 2)) *
              fade *
              melancholyWeight *
              0.85
            : 0;
        melancholyTears = Math.max(melancholyTears, Math.max(bulb * 1.38, tail * 1.12));
        const gD = Math.hypot(tdx + 0.014, tdy + 0.012);
        melancholyTearGlint = Math.max(
          melancholyTearGlint,
          Math.exp(-Math.pow(gD / 0.02, 2)) * fade * melancholyWeight,
        );
      }
    }
  }

  // Acoustic Voice Wave Arcs shimmering gracefully outside Sparky's cheeks/ears when talking!
  let voiceWaveArcs = 0;
  if (talkBlend > 0.02 && speech.level > 0.05) {
    const sideAbsX = Math.abs(x);
    if (sideAbsX > 0.84 && sideAbsX < 1.38 && Math.abs(y - 0.08) < 0.52) {
      const waveDist = Math.sqrt(Math.pow(sideAbsX - 0.76, 2) + Math.pow((y - 0.08) * 1.25, 2));
      const arcAngleMask = smoothstep(0.55, 0.18, Math.abs(y - 0.08));
      const rippleFreq = lerp(16, 26, excitedWeight * 0.5 + overheatWeight * 0.5);
      const travelingWave = Math.pow(
        Math.max(0, Math.sin(waveDist * rippleFreq - speech.cadencePhase * 1.65)),
        3.2,
      );
      const env = Math.exp(-Math.pow((waveDist - 0.3) / 0.24, 2));
      voiceWaveArcs = travelingWave * env * arcAngleMask * speech.level * talkBlend * 0.92;
    }
  }

  // 3) Two Expressive Humanoid Eyes (centered at ±0.275, -0.10)
  const eyeCenterX = 0.275;
  const eyeCenterY = -0.10;
  const sideSign = x < 0 ? -1 : 1;
  const ex = x - sideSign * eyeCenterX;
  const ey = y - eyeCenterY;

  const eyeOpen = clamp(
    params.eyelidOpenness * (1 - blinkFactor * 0.95) + speech.level * excitedWeight * 0.06,
    0.04,
    1.08,
  );
  const eyeWidth = lerp(0.195, 0.224, Math.max(excitedWeight, wonderWeight));
  const eyeNormX = clamp(ex / eyeWidth, -1, 1);
  const eyeArch = Math.pow(Math.max(0, 1 - eyeNormX * eyeNormX), 0.75);

  let upperLid = -eyeArch * lerp(0.175, 0.222, Math.max(excitedWeight, wonderWeight)) * eyeOpen;
  let lowerLid = eyeArch * lerp(0.155, 0.195, Math.max(excitedWeight, wonderWeight)) * eyeOpen;

  // Idle has a relaxed, slightly heavy-lidded calm resting upper lid (awake & chill!)
  if (idleWeight > 0.05) {
    upperLid += idleWeight * 0.032 * eyeArch;
  }
  // Thinking: subtle contemplative lower-lid squint ("hmm...")
  if (thinkingWeight > 0.1) {
    lowerLid -= thinkingWeight * 0.038 * eyeArch;
    // Left eye narrows slightly more in deep concentration
    if (sideSign < 0) {
      upperLid += thinkingWeight * 0.025 * eyeArch;
    }
  }
  // Melancholy: gentle drooping outer lids for tender wistful eyes
  if (melancholyWeight > 0.05) {
    const outerDroop = clamp((ex * sideSign) / eyeWidth, -1, 1);
    upperLid += melancholyWeight * (0.045 + 0.055 * outerDroop) * eyeArch;
  }

  // Overheating: instead of an angry inner-corner glare, give Sparky weary, heat-exhausted
  // eyelids that droop toward the outer temples ("phew, it's way too hot!")
  if (overheatWeight > 0.05) {
    const outerDroop = clamp((ex * sideSign) / eyeWidth, -1, 1);
    upperLid += overheatWeight * (0.048 + 0.068 * outerDroop) * eyeArch;
    lowerLid -= overheatWeight * 0.022 * eyeArch;
  } else if (params.browFurrow < -0.05) {
    upperLid += params.browFurrow * 0.045 * eyeArch;
  }

  const sleepCrescentY = 0.032 * (1 - eyeNormX * eyeNormX);
  const isNearEyeX = Math.abs(ex) < eyeWidth;
  const sleepLidLine =
    sleepWeight > 0.15 && isNearEyeX
      ? Math.exp(-Math.pow((ey - sleepCrescentY) / 0.034, 2)) * eyeArch * sleepWeight
      : 0;

  // Affection: unmistakable happy curved smiling-squint eyes (`^ ^` / warm arched crescents)!
  const happyCrescentY = -0.058 * (1 - eyeNormX * eyeNormX) + 0.026;
  const happySmileEyeLine =
    affectionWeight > 0.15 && isNearEyeX
      ? Math.exp(-Math.pow((ey - happyCrescentY) / 0.034, 2)) *
        smoothstep(1.0, 0.65, Math.abs(eyeNormX)) *
        affectionWeight *
        1.25
      : 0;

  const closedEyeBlend = clamp(sleepWeight + affectionWeight * 0.94, 0, 1);
  const inEyeDist = Math.min(ey - upperLid, lowerLid - ey);
  const openEyeMask =
    isNearEyeX && closedEyeBlend < 0.88
      ? clamp((inEyeDist + 0.015) / 0.035, 0, 1) * clamp(eyeArch * 2.5, 0, 1) * (1 - closedEyeBlend * 0.94)
      : 0;

  const eyeRim =
    isNearEyeX && eyeArch > 0.08
      ? Math.max(
          Math.exp(-Math.pow((ey - upperLid) / 0.028, 2)),
          Math.exp(-Math.pow((ey - lowerLid) / 0.03, 2)) * 0.75,
        ) *
        eyeArch *
        (1 - closedEyeBlend * 0.88)
      : 0;

  // Living Gaze-Tracking Pupils & Iris inside each eye
  // In Thinking, subtly bias upward-right; in Wonder, slightly upward; in Melancholy, tender downcast!
  const moonFocus = state.satelliteInteraction?.focusStrength ?? 0;
  const communeFocus = state.communing?.blend ?? 0;
  const externalFocus = Math.max(moonFocus, communeFocus * 0.75);
  const thinkGazeBiasX = thinkingWeight * 0.034 * (1 - externalFocus);
  const thinkGazeBiasY =
    (-thinkingWeight * 0.026 - wonderWeight * 0.022 + melancholyWeight * 0.038) * (1 - externalFocus);
  const pGazeX = clamp(gazeX * (0.42 + externalFocus * 0.12) + thinkGazeBiasX, -0.082, 0.082);
  const pGazeY = clamp(gazeY * (0.34 + externalFocus * 0.1) + thinkGazeBiasY, -0.062, 0.062);
  const px = ex - pGazeX;
  const py = ey - pGazeY;
  const pupilDist = Math.sqrt(px * px + py * py);
  const pupilR = lerp(0.056, 0.098, clamp((params.pupilRadius - 0.1) / 0.16, 0, 1));

  const eyeIrisGlow =
    openEyeMask *
    (0.45 + 0.65 * Math.exp(-Math.pow((pupilDist - pupilR * 1.15) / 0.06, 2))) *
    smoothstep(pupilR * 0.62, pupilR * 1.05, pupilDist);

  // Sparkling catchlights: huge twinkling dual starlight reflections in Wonder & Excited!
  const cDist = Math.sqrt(Math.pow(px + 0.026, 2) + Math.pow(py + 0.026, 2));
  const cDist2 = Math.sqrt(Math.pow(px - 0.026, 2) + Math.pow(py - 0.02, 2));
  let eyeCatchlight =
    Math.max(
      Math.exp(-Math.pow(cDist / lerp(0.028, 0.038, wonderWeight), 2)) * (1.45 + moonFocus * 0.35 + wonderWeight * 0.3),
      Math.exp(-Math.pow(cDist2 / 0.024, 2)) * (wonderWeight * 1.25 + melancholyWeight * 0.95),
    ) * openEyeMask;
  if (excitedWeight > 0.2 || wonderWeight > 0.2) {
    const starW = Math.max(excitedWeight, wonderWeight * 0.95);
    const starGlintH =
      Math.exp(-Math.pow(py / 0.018, 2)) * Math.exp(-Math.pow(px / 0.076, 2));
    const starGlintV =
      Math.exp(-Math.pow(px / 0.018, 2)) * Math.exp(-Math.pow(py / 0.076, 2));
    const starEyeGlint = Math.max(starGlintH, starGlintV) * openEyeMask * starW * 1.38;
    eyeCatchlight = Math.max(eyeCatchlight, starEyeGlint);
  }

  const insidePupilVoid =
    openEyeMask * smoothstep(pupilR * 0.92, pupilR * 0.55, pupilDist) * (1 - clamp(eyeCatchlight, 0, 1));

  // 4) Expressive Floating Electric Eyebrows
  const browHalfW = 0.215;
  const inBrowX = Math.abs(ex) < browHalfW;
  let browGlow = 0;
  if (inBrowX) {
    const bu = ex / browHalfW;
    const innerTerm = (-ex * sideSign) / browHalfW; // +1 at inner corner near nose, -1 at outer temple
    let browY = -0.245 + bu * bu * lerp(0.045, 0.018, idleWeight);

    // Thinking: dramatic classic pondering brow asymmetry —
    // Left brow knits down thoughtfully while right brow arches high in curiosity!
    if (thinkingWeight > 0.1) {
      if (sideSign > 0) {
        browY -= 0.088 * thinkingWeight * (1 - bu * bu * 0.45);
      } else {
        browY += 0.032 * thinkingWeight * (0.6 + 0.4 * innerTerm);
      }
    }

    // Wonder & Excited: eyebrows lift high in wide-eyed awe & joyful amazement!
    browY -= (excitedWeight * 0.088 + wonderWeight * 0.095) * (1 - bu * bu * 0.35);
    // Affection: softly arched warm tender brows
    browY -= affectionWeight * 0.042 * (1 - bu * bu * 0.5);
    browY += sleepWeight * 0.035;

    // Melancholy: gentle upturned inner corners & softly lowered outer corners (classic tender wistful arch!)
    if (melancholyWeight > 0.05) {
      browY += melancholyWeight * (-0.082 * innerTerm + 0.022);
    }

    // Overheating: lift INNER corners up and slope OUTER ends down for a flustered heat-exhausted brow!
    if (overheatWeight > 0.05) {
      browY += overheatWeight * (-0.072 * innerTerm + 0.024 * bu * bu);
    }

    const talkBrowImpulse =
      speech.level *
      -(0.022 + excitedWeight * 0.026 + thinkingWeight * 0.02 + overheatWeight * 0.024) *
      (1 - sleepWeight);
    browY += talkBrowImpulse * (1 - bu * bu * 0.4);

    const browArchFade = smoothstep(1.0, 0.72, Math.abs(bu));
    browGlow = Math.exp(-Math.pow((ey - browY) / 0.032, 2)) * browArchFade * 1.08;
  }

  // 5) Warm Glowing Orange Cheeks (warm rosy-orange blush in Excited and Overheating!)
  const cheekY = lerp(0.14, 0.105, excitedWeight + overheatWeight * 0.35);
  const cheekDistL = Math.sqrt(Math.pow((x + 0.41) / 0.165, 2) + Math.pow((y - cheekY) / 0.115, 2));
  const cheekDistR = Math.sqrt(Math.pow((x - 0.41) / 0.165, 2) + Math.pow((y - cheekY) / 0.115, 2));
  const cheekGlow =
    (Math.exp(-cheekDistL * cheekDistL * 1.55) + Math.exp(-cheekDistR * cheekDistR * 1.55)) *
    (params.cheekGlow + speech.level * 0.28 * (1 - sleepWeight * 0.7)) *
    0.64;

  // 6) Subtle Glowing Nose Hint
  const noseDist = Math.sqrt(Math.pow(x / 0.032, 2) + Math.pow((y - 0.085) / 0.095, 2));
  const noseHint = Math.exp(-noseDist * noseDist * 1.8) * 0.34;

  // 7) Expressive Animated & Talking Mouth (centered around y = 0.335)
  // Thinking shifts the pursed mouth slightly sideways for that unmistakable "hmm" pondering look!
  const mouthShiftX = thinkingWeight * 0.068 * (1 - talkBlend * 0.65);
  const mx = x - mouthShiftX;
  const mouthYCenter = 0.335;
  const baseMouthHalfW =
    lerp(0.21, 0.34, excitedWeight * 0.75 + affectionWeight * 0.45 + overheatWeight * 0.18) *
    (1 - sleepWeight * 0.4) *
    (1 - wonderWeight * 0.56) *
    (1 - melancholyWeight * 0.24) *
    (1 - thinkingWeight * 0.26) *
    (1 - idleWeight * 0.08);
  const mouthHalfW = clamp(baseMouthHalfW * (1 + speech.vowelWidth * 0.24), 0.085, 0.4);

  let mouthGlow = 0;
  let mouthFill = 0;
  let vocalCoreBar = 0;
  let pantingTongue = 0;

  if (Math.abs(mx) < mouthHalfW * 1.08) {
    const mu = clamp(mx / mouthHalfW, -1, 1);
    const mEdgeFade = smoothstep(1.04, 0.82, Math.abs(mu));

    // In Overheating, soften the curve into a weary wavy "phew" panting mouth; in Wonder, rounded sweet "o" of awe
    const effectiveSmile = lerp(lerp(params.smileCurve, -0.18, overheatWeight), 0.02, wonderWeight);
    let curveOffset = -effectiveSmile * 0.145 * (mu * mu - 0.45);
    // Thinking: distinctive pensive wavy/tilted "hmm" mouth curve
    if (thinkingWeight > 0.25) {
      curveOffset += thinkingWeight * (-0.048 * mu + 0.018 * Math.sin(mu * 4.5));
    }
    if (overheatWeight > 0.15) {
      curveOffset +=
        Math.sin(mu * Math.PI * 2) * 0.014 * overheatWeight;
    }

    const baseMouthY = mouthYCenter + curveOffset;
    const breathMouth = sleepWeight * (0.018 + 0.015 * Math.sin(t * params.breathRate));
    // Sweet rounded "o" of awe in Wonder!
    const wonderAweOpen = wonderWeight * (0.068 + 0.01 * Math.sin(t * 1.4));
    // Subtle telepathic resonance shimmer when Communing!
    const communeHum = communePulse * 0.022;
    // Rapid panting rhythm when overheated!
    const pantPulse = overheatWeight * (0.042 + 0.026 * Math.sin(t * 6.4));

    const moodTalkAmp =
      sleepWeight > 0.5
        ? 0.068
        : melancholyWeight > 0.5
          ? 0.085
          : idleWeight > 0.5
            ? 0.125
            : thinkingWeight > 0.4
              ? 0.11
              : excitedWeight > 0.4
                ? 0.18
                : 0.15;

    const talkOpen = speech.syllable * moodTalkAmp * (1 - mu * mu * 0.82);

    const restingOpen =
      ((params.mouthOpenness * 0.11 + pantPulse + breathMouth + wonderAweOpen + communeHum) * (1 - mu * mu)) *
      (1 - thinkingWeight * 0.85) *
      (1 - idleWeight * 0.85) *
      (1 - affectionWeight * 0.65);

    const halfMouthOpen = Math.max(restingOpen, talkOpen + restingOpen * 0.35);

    // Excited gets a classic beaming D-shaped open laughing smile; Wonder gets a symmetric rounded "o"!
    const upperFactor = lerp(lerp(0.48, 0.22, excitedWeight), 0.92, wonderWeight);
    const lowerFactor = lerp(lerp(1.02, 1.35, excitedWeight), 0.98, wonderWeight);
    const upperLipY = baseMouthY - halfMouthOpen * upperFactor;
    const lowerLipY = baseMouthY + halfMouthOpen * lowerFactor;

    const upperLip = Math.exp(-Math.pow((y - upperLipY) / 0.028, 2));
    const lowerLip = Math.exp(-Math.pow((y - lowerLipY) / 0.03, 2));
    mouthGlow =
      Math.max(upperLip, lowerLip * (halfMouthOpen > 0.015 ? 0.96 : 0.62)) * mEdgeFade * 1.18;

    if (halfMouthOpen > 0.022 && y > upperLipY && y < lowerLipY) {
      mouthFill =
        mEdgeFade *
        (excitedWeight * 0.46 + overheatWeight * 0.38 + speech.level * 0.45);

      if (talkBlend > 0.05 && speech.level > 0.08) {
        const waveY =
          (upperLipY + lowerLipY) * 0.5 +
          Math.sin(mu * 12 + speech.cadencePhase * 2.4) * halfMouthOpen * 0.42;
        vocalCoreBar =
          Math.exp(-Math.pow((y - waveY) / 0.024, 2)) * mEdgeFade * speech.level * 1.15;
      }
    }

    // Overheating panting tongue dipping out the bottom of the open mouth!
    if (overheatWeight > 0.25 && Math.abs(mx) < 0.105) {
      const tu = mx / 0.105;
      const tongueTop = baseMouthY + 0.01;
      const tongueBottom = lowerLipY + (0.068 + 0.016 * Math.sin(t * 6.4)) * (1 - tu * tu);
      if (y > tongueTop && y < tongueBottom + 0.03) {
        const inTongueY = smoothstep(tongueBottom + 0.025, tongueBottom - 0.02, y) * smoothstep(tongueTop - 0.01, tongueTop + 0.025, y);
        const tongueRim = Math.exp(-Math.pow((y - tongueBottom) / 0.024, 2)) * smoothstep(1.0, 0.7, Math.abs(tu));
        pantingTongue = Math.max(inTongueY * 0.85, tongueRim * 1.15) * overheatWeight;
      }
    }
  }

  // 8) Combine Facial Luminance & Signature Orange-and-Blue Electric Color Blending
  const structuralEnergy =
    headRim * (0.72 + 0.24 * Math.max(0, fastArc) + speech.level * 0.12 + communePulse * 0.16) +
    faceAmbient +
    nebulaDustCloud +
    earGlow +
    neckMask +
    hairSparks +
    heatShimmerWaves +
    sweatDrops * 1.25 +
    sweatHighlight * 0.9 +
    thoughtOrbit +
    excitedSparkles +
    wonderSparkles +
    affectionHearts +
    melancholyTears * 1.2 +
    melancholyTearGlint * 0.85 +
    voiceWaveArcs +
    eyeIrisGlow * 1.18 +
    eyeRim * 0.85 +
    sleepLidLine * 1.05 +
    happySmileEyeLine * 1.18 +
    browGlow +
    cheekGlow +
    noseHint +
    mouthGlow +
    mouthFill +
    pantingTongue +
    vocalCoreBar +
    eyeCatchlight +
    rippleBoost;

  const shimmer =
    1 + Math.sin(t * (3.8 + params.sparkleRate * 6.0) + cellSeed * 6.283) * params.sparkleRate * 0.12;
  const finalIntensity = Math.max(0, (structuralEnergy - insidePupilVoid * 0.95) * params.luminance * shimmer);

  let color = lerpRGB(secondaryBlue, primaryBlue, clamp(headRim + faceAmbient * 2.2 + eyeRim, 0, 1));

  // Blend in the dusty orange-and-blue cosmic nebula cloud surrounding Sparky
  if (nebulaDustCloud > 0.04) {
    const dustCol = lerpRGB(
      lerpRGB(secondaryBlue, primaryBlue, 0.45),
      lerpRGB(deepOrange, primaryOrange, 0.55),
      dustOrangeMix,
    );
    color = lerpRGB(color, dustCol, clamp(nebulaDustCloud * 2.1 * (1 - faceInteriorMask * 0.65), 0, 0.82));
  }

  const rimOrangeBand = clamp(0.5 + 0.5 * Math.sin(Math.atan2(y, x) * 3 - t * 1.2 + eNoise * 2.0), 0, 1);
  if (headRim > 0.12) {
    color = lerpRGB(
      color,
      primaryOrange,
      headRim * (lerp(0.38, 0.28, idleWeight) + 0.42 * rimOrangeBand + overheatWeight * 0.35),
    );
  }

  if (earGlow > 0.12) {
    color = lerpRGB(color, lerpRGB(primaryOrange, { r: 120, g: 236, b: 255 }, communePulse * 0.65), clamp(earGlow * 1.1, 0, 0.88));
  }
  if (hairSparks > 0.1) {
    const hairCol = lerpRGB(primaryBlue, primaryOrange, clamp(hairIsOrange + overheatWeight * 0.4, 0, 1));
    color = lerpRGB(color, hairCol, clamp(hairSparks * 1.2, 0, 1));
  }
  if (cheekGlow > 0.08) {
    const cheekCol = lerpRGB(
      lerpRGB(deepOrange, primaryOrange, 0.7),
      { r: 255, g: 122, b: 158 },
      affectionWeight * 0.78,
    );
    color = lerpRGB(color, cheekCol, clamp(cheekGlow * 1.6, 0, 0.92));
  }
  if (browGlow > 0.15) {
    color = lerpRGB(color, primaryOrange, clamp(browGlow, 0, 0.96));
  }
  if (mouthGlow > 0.12 || mouthFill > 0.1) {
    const mouthCol = lerpRGB(primaryOrange, SPARKY_WHITE_CORE, excitedWeight * 0.28 + speech.level * 0.18 + affectionWeight * 0.18);
    color = lerpRGB(color, mouthCol, clamp(mouthGlow + mouthFill, 0, 0.95));
  }
  if (pantingTongue > 0.12) {
    const tongueCol = lerpRGB(SPARKY_HOT_RED_ORANGE, { r: 255, g: 164, b: 142 }, 0.55);
    color = lerpRGB(color, tongueCol, clamp(pantingTongue * 1.1, 0, 0.96));
  }
  if (vocalCoreBar > 0.15) {
    const voiceCoreCol = lerpRGB(primaryBlue, SPARKY_WHITE_CORE, 0.65);
    color = lerpRGB(color, voiceCoreCol, clamp(vocalCoreBar, 0, 0.95));
  }
  if (voiceWaveArcs > 0.12) {
    const arcCol = lerpRGB(primaryBlue, primaryOrange, 0.4 + overheatWeight * 0.45);
    color = lerpRGB(color, arcCol, clamp(voiceWaveArcs * 1.2, 0, 0.92));
  }
  if (eyeIrisGlow > 0.12 || sleepLidLine > 0.15 || happySmileEyeLine > 0.15) {
    const eyeCol = lerpRGB(
      lerpRGB(primaryBlue, primaryOrange, overheatWeight * 0.35),
      { r: 255, g: 214, b: 164 },
      happySmileEyeLine > 0.15 ? 0.68 : 0,
    );
    color = lerpRGB(color, eyeCol, clamp(eyeIrisGlow + sleepLidLine + happySmileEyeLine, 0, 0.96));
  }
  if (thoughtOrbit > 0.12) {
    color = lerpRGB(color, SPARKY_ORANGE_BRIGHT, clamp(thoughtOrbit, 0, 0.95));
  }
  if (excitedSparkles > 0.12 || wonderSparkles > 0.12) {
    const sparkCol = lerpRGB(
      wonderSparkles > excitedSparkles ? { r: 120, g: 244, b: 255 } : SPARKY_ORANGE_BRIGHT,
      SPARKY_WHITE_CORE,
      0.55,
    );
    color = lerpRGB(color, sparkCol, clamp(excitedSparkles + wonderSparkles, 0, 0.98));
  }
  if (affectionHearts > 0.14) {
    color = lerpRGB(color, { r: 255, g: 132, b: 166 }, clamp(affectionHearts * 1.1, 0, 0.98));
  }
  if (melancholyTears > 0.12) {
    const tearCol = lerpRGB({ r: 136, g: 212, b: 255 }, SPARKY_WHITE_CORE, clamp(melancholyTearGlint * 1.15, 0, 0.9));
    color = lerpRGB(color, tearCol, clamp(melancholyTears * 1.25, 0, 0.98));
  }
  if (heatShimmerWaves > 0.12) {
    color = lerpRGB(color, lerpRGB(SPARKY_ORANGE_BRIGHT, SPARKY_HOT_RED_ORANGE, 0.5), clamp(heatShimmerWaves * 1.1, 0, 0.95));
  }
  // Luminous cooling cyan-blue sweat drops with bright white specular tips!
  if (sweatDrops > 0.12) {
    const sweatCyan: RGB = { r: 64, g: 224, b: 255 };
    const dropCol = lerpRGB(sweatCyan, SPARKY_WHITE_CORE, clamp(sweatHighlight * 1.1, 0, 0.88));
    color = lerpRGB(color, dropCol, clamp(sweatDrops * 1.3, 0, 0.98));
  }
  if (eyeCatchlight > 0.28) {
    color = lerpRGB(color, SPARKY_WHITE_CORE, clamp(eyeCatchlight, 0, 1));
  }

  let forceChar: string | undefined;
  if (sweatHighlight > 0.55 || melancholyTearGlint > 0.52) {
    forceChar = '*';
  } else if (sweatTail > 0.42) {
    forceChar = '|';
  } else if (sweatDrops > 0.52 || melancholyTears > 0.55) {
    forceChar = melancholyTears > sweatDrops ? 'o' : '0';
  } else if (happySmileEyeLine > 0.62) {
    forceChar = Math.abs(eyeNormX) < 0.32 ? '^' : eyeNormX < 0 ? '/' : '\\';
  } else if (affectionHearts > 0.58) {
    forceChar = affectionHearts > 0.86 ? '*' : '+';
  } else if (eyeCatchlight > 0.72) {
    forceChar = excitedWeight > 0.4 || wonderWeight > 0.4 ? '+' : '@';
  } else if (eyeCatchlight > 0.38) {
    forceChar = '*';
  } else if (excitedSparkles > 0.55 || wonderSparkles > 0.52) {
    forceChar = '+';
  } else if (pantingTongue > 0.65) {
    forceChar = 'U';
  } else if (vocalCoreBar > 0.55) {
    forceChar = speech.syllable > 0.65 ? '=' : '~';
  } else if (voiceWaveArcs > 0.45) {
    forceChar = x < 0 ? '(' : ')';
  } else if (heatShimmerWaves > 0.42) {
    forceChar = '~';
  }

  return {
    intensity: finalIntensity,
    color,
    forceChar,
  };
}
