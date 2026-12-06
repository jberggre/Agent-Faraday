// Generated from art/nebula/field.ts by tools/build_nebula.mjs. Do not edit.
import { evaluateCommuningAtCell } from './communing.js';
import { clamp, lerp, lerpRGB, smoothstep } from './phases.js';
import { evaluateSatellitesAtCell } from './satellites.js';
import { evaluateSparkyField,                  } from './sparky.js';
import { evaluateVesperField } from './vesper.js';


const TWO_PI = Math.PI * 2;

function hash2D(x        , y        )         {
  const n = Math.sin(x * 127.1 + y * 311.7) * 43758.5453123;
  return n - Math.floor(n);
}

/**
 * Fast, organic 3-octave trigonometric turbulence field for fluid cosmic gas.
 */
function cosmicFbm(x        , y        , t        )         {
  const a = Math.sin(x * 2.3 + t * 0.7 + Math.cos(y * 2.1 - t * 0.5));
  const b = Math.cos(y * 3.7 - t * 0.6 + Math.sin(x * 3.1 + t * 0.8)) * 0.55;
  const c = Math.sin((x + y) * 5.2 + t * 1.1) * 0.28;
  return (a + b + c) / 1.83;
}

/**
 * Computes the upper and lower cosmic eyelid vertical bounds at horizontal coordinate x.
 */
export function computeEyelidBounds(
  x        ,
  openness        ,
  browFurrow        ,
  breathOffset        ,
)                                                 {
  const eyeHalfWidth = 1.08;
  const u = clamp(x / eyeHalfWidth, -1, 1);
  const arch = Math.pow(Math.max(0, 1 - u * u), 0.76);

  const effectiveOpen = clamp(openness + breathOffset * 0.45, 0.03, 1.05);

  let upperHeight = arch * (0.64 * effectiveOpen);
  let lowerHeight = arch * (0.56 * effectiveOpen);

  if (browFurrow > 0) {
    // Gentle, weary heat-flustered arch: center lifts softly while outer wings droop (never an angry V-scowl)
    const centerLift = Math.exp(-u * u * 3.0);
    const outerDroop = Math.pow(Math.abs(u), 1.35) * arch;
    upperHeight += browFurrow * 0.11 * centerLift;
    upperHeight -= browFurrow * 0.24 * outerDroop;
    lowerHeight *= 1 - browFurrow * 0.08;
  } else if (browFurrow < 0) {
    upperHeight += -browFurrow * 0.22 * arch;
    lowerHeight += -browFurrow * 0.14 * arch;
  }

  const minHalfSlit = 0.014 * arch;
  const upper = -Math.max(minHalfSlit, upperHeight);
  const lower = Math.max(minHalfSlit, lowerHeight);

  return { upper, lower, arch };
}

/**
 * Evaluates the God's Eye Nebula persona field at warped eye coordinates (sx, sy).
 */
function evaluateGodsEyeField(
  sx        ,
  sy        ,
  t        ,
  breathWave        ,
  state                  ,
  rippleBoost        ,
  cellSeed        ,
)              {
  const { params, gazeX, gazeY, blinkFactor, talkBlend, speech } = state;
  const idleWeight = clamp(params.idleCalm, 0, 1);
  const wonderWeight = clamp(params.wonderWeight ?? 0, 0, 1);
  const affectionWeight = clamp(params.affectionWeight ?? 0, 0, 1);
  const melancholyWeight = clamp(params.melancholyWeight ?? 0, 0, 1);
  const communePulse = state.communing?.pulseLevel ?? 0;

  // Subtle diagonal tilt (-16 deg) like the real Helix Nebula photograph
  const tiltAngle = -0.27;
  const cosTilt = Math.cos(tiltAngle);
  const sinTilt = Math.sin(tiltAngle);
  const tx = sx * cosTilt - sy * sinTilt;
  const ty = sx * sinTilt + sy * cosTilt;

  // Elliptical foreshortening for the tilted planetary torus ring
  const ex = tx / lerp(1.22, 1.15, idleWeight);
  const ey = ty / lerp(0.86, 0.92, idleWeight);
  const re = Math.sqrt(ex * ex + ey * ey);

  const lidOpenness = clamp(
    params.eyelidOpenness * (1 - blinkFactor * 0.94) + speech.level * 0.08 * talkBlend,
    0.04,
    1.04,
  );
  const { upper, lower, arch } = computeEyelidBounds(
    sx,
    lidOpenness,
    params.browFurrow,
    breathWave * params.breathAmp * 2.5,
  );

  const distToUpper = sy - upper;
  const distToLower = lower - sy;
  const eyeInteriorDist = Math.min(distToUpper, distToLower);
  const inAlmondX = Math.abs(sx) < 1.14;

  const lidFeather = lerp(0.13, 0.24, idleWeight);
  const almondMask = inAlmondX
    ? clamp((eyeInteriorDist + lidFeather * 0.45) / lidFeather, 0, 1) * clamp(arch * 2.4, 0, 1)
    : 0;
  // In Idle or Overheating, keep the nebular ring softly round & warm (no angry squinting slit)
  const overheatWeight = clamp((params.browFurrow - 0.25) / 0.55, 0, 1);
  const softRoundBlend = Math.max(idleWeight, overheatWeight * 0.72) * (1 - blinkFactor);
  const circularEyeMask = smoothstep(1.04, 0.42, re) * clamp(1 - blinkFactor * 0.96, 0, 1);
  const eyeMask = lerp(
    almondMask,
    Math.max(almondMask, circularEyeMask * 0.96),
    softRoundBlend,
  );

  let lidRim = 0;
  if (inAlmondX && arch > 0.04) {
    const upperEdge = Math.exp(-Math.pow((sy - upper) / 0.068, 2));
    const lowerEdge = Math.exp(-Math.pow((sy - lower) / 0.075, 2));
    lidRim =
      Math.max(upperEdge, lowerEdge * 0.82) *
      arch *
      lerp(0.82, 0.18 + blinkFactor * 0.78, Math.max(idleWeight, overheatWeight * 0.65));
  }

  const baseAngle = Math.atan2(ey, ex);
  const swirlSpin = t * params.swirlSpeed;
  const vortexAngle = baseAngle + swirlSpin + params.swirlTwist / (re + 0.36);

  const warpX = Math.cos(vortexAngle) * re;
  const warpY = Math.sin(vortexAngle) * re;

  const noise1 = cosmicFbm(warpX * 1.65, warpY * 1.65, t * (0.55 + params.swirlSpeed * 0.55));
  const noise2 = cosmicFbm(
    warpX * 3.1 - noise1 * params.turbulence * 1.6,
    warpY * 3.1 + noise1 * params.turbulence * 1.6,
    -t * (0.4 + params.swirlSpeed * 0.4),
  );
  const fineCloud = cosmicFbm(ex * 4.4 + noise2 * 0.6, ey * 4.4 - noise1 * 0.6, t * 0.35);

  const sleepOuterAtten = lerp(0.62, 1.0, clamp((lidOpenness - 0.12) / 0.35, 0, 1));

  // 1) EXPANSIVE BILLOWY DEEP-COBALT BLUE OUTER NEBULAR ENVELOPE (re ~ 0.54 .. 1.18)
  // Diffuses softly inward into the orange torus and outward into the starry void
  const outerCloudRadius = 0.81 + noise1 * 0.14 + fineCloud * 0.07;
  const outerBlueEnvelope =
    Math.exp(-Math.pow((re - outerCloudRadius) / 0.29, 2)) *
    smoothstep(0.38, 0.72, re + noise1 * 0.08) *
    (0.48 + 0.52 * Math.max(0, noise1 * 0.65 + noise2 * 0.55 + 0.42)) *
    (0.72 + 0.28 * Math.sin(vortexAngle * 3.0 - re * 3.2 + noise1 * 2.0)) *
    sleepOuterAtten *
    lerp(0.96, 1.12, idleWeight);

  // Wispy outer blue filaments & tendrils reaching into the surrounding starfield (re ~ 0.90 .. 1.28)
  const outerBlueTendrils =
    Math.exp(-Math.pow((re - 1.02) / 0.22, 2)) *
    Math.pow(
      Math.max(0, 0.42 + 0.58 * Math.sin(baseAngle * 7 + noise1 * 2.8 - re * 2.6) + fineCloud * 0.35),
      1.75,
    ) *
    0.52 *
    sleepOuterAtten;

  // 2) BLAZING GOLDEN-ORANGE & FIERY AMBER MIDDLE TORUS CLOUD (ri ~ 0.32 .. 0.68)
  // Softly billowy, tilted elliptical cloud ring with radial cometary filaments
  const ix = (sx - gazeX) * cosTilt - (sy - gazeY) * sinTilt;
  const iy = (sx - gazeX) * sinTilt + (sy - gazeY) * cosTilt;
  const ri = Math.sqrt(Math.pow(ix / 1.12, 2) + Math.pow(iy / 0.88, 2));
  const irisAngle = Math.atan2(iy / 0.88, ix / 1.12);

  const orangeRingTarget =
    lerp(0.5, 0.49, idleWeight) +
    noise1 * lerp(0.085, 0.068, idleWeight) +
    fineCloud * 0.042;
  const orangeRingWidth = lerp(0.175, 0.168, idleWeight);
  const orangeRingBand = Math.exp(-Math.pow((ri - orangeRingTarget) / orangeRingWidth, 2));

  // Radial cometary-knot spokes & fibrous texture carving through the fiery orange cloud
  const irisTwistFactor = lerp(0.55, 0.05, idleWeight);
  const irisTwistAngle =
    irisAngle +
    swirlSpin * lerp(1.2, 0.18, idleWeight) +
    (params.swirlTwist * irisTwistFactor) / (ri + 0.22);

  const spokeHarmonicA = Math.sin(irisTwistAngle * 24 + noise1 * 1.1);
  const spokeHarmonicB = Math.cos(irisTwistAngle * 39 - ri * 5.5 + noise2 * 0.9);
  const radialFilaments = Math.pow(
    clamp(0.56 + 0.3 * spokeHarmonicA + 0.24 * spokeHarmonicB, 0.12, 1.0),
    1.2,
  );

  const fieryOrangeRing =
    orangeRingBand *
    (0.56 + 0.64 * radialFilaments) *
    (0.76 + 0.34 * Math.max(0, noise2 + 0.35)) *
    eyeMask *
    lerp(1.18, 1.32, idleWeight);

  // Soft golden-white cometary inner mist along the inside of the orange cloud (ri ~ 0.31 .. 0.43)
  const cometarySpokes = Math.pow(
    clamp(0.5 + 0.36 * Math.sin(irisAngle * 32 + noise1 * 0.5) + 0.24 * Math.cos(irisAngle * 51 - noise2 * 0.5), 0, 1),
    1.65,
  );
  const innerGoldenRim =
    Math.exp(-Math.pow((ri + noise2 * 0.035 - 0.36) / 0.075, 2)) *
    (0.48 + 0.72 * cometarySpokes) *
    eyeMask *
    lerp(0.82, 1.06, idleWeight);

  // 3) CERULEAN / CYAN-BLUE INNER CAVITY & RADIAL STREAMERS (ri ~ 0.07 .. 0.36)
  const talkPupilPulse = speech.syllable * 0.048 * talkBlend;
  const pupilR = params.pupilRadius * (1 + breathWave * 0.04) + talkPupilPulse;

  const cavityFloor = lerp(0.28, 0.45, idleWeight);
  const pupilFade = clamp((ri - pupilR * 0.38) / (pupilR * 0.45 + 0.02), cavityFloor, 1);

  const innerBlueCavity =
    Math.exp(-Math.pow((ri - 0.22) / 0.145, 2)) *
    (0.54 + 0.46 * cometarySpokes) *
    pupilFade *
    eyeMask *
    lerp(0.92, 1.15, idleWeight);

  const eventHorizonGlow =
    Math.exp(-Math.pow((ri - pupilR * 0.95) / (0.055 + speech.level * 0.022), 2)) *
    (lerp(0.75, 0.55, idleWeight) + speech.level * 0.65);

  // Cosmic Talking Animations for Nebula:
  let cosmicVoiceRings = 0;
  let cosmicVoiceWave = 0;
  if (talkBlend > 0.02 && speech.level > 0.04) {
    const waveFreq = lerp(16, 24, params.turbulence * 0.5 + params.flareIntensity * 0.5);
    const angularJitter =
      params.browFurrow > 0.25 ? Math.sin(irisAngle * 9 + t * 8) * params.browFurrow * 0.65 : 0;
    const radialPulse = Math.pow(
      Math.max(0, Math.sin(ri * waveFreq - speech.cadencePhase * 1.7 + angularJitter)),
      3.5,
    );
    const ringEnv =
      Math.exp(-Math.pow((ri - 0.52) / 0.45, 2)) * smoothstep(pupilR * 0.65, pupilR * 1.15, ri);
    cosmicVoiceRings = radialPulse * ringEnv * speech.level * talkBlend * 0.85;

    const rawIx = sx - gazeX;
    const rawIy = sy - gazeY;
    if (Math.abs(rawIx) < 0.72) {
      const envX = smoothstep(0.72, 0.14, Math.abs(rawIx));
      const ampY = (0.03 + speech.syllable * 0.13) * envX;
      const harmonic =
        Math.sin(rawIx * (14 + speech.vowelWidth * 5) - speech.cadencePhase * 2.2) *
        Math.cos(rawIx * 6 + t * 3.1);
      const waveY = harmonic * ampY;
      cosmicVoiceWave =
        Math.exp(-Math.pow((rawIy - waveY) / 0.032, 2)) *
        envX *
        speech.level *
        talkBlend *
        (0.45 + 0.75 * eyeMask);
    }
  }

  const thoughtWave =
    params.ringResonance *
    Math.pow(0.5 + 0.5 * Math.sin(ri * 30 - t * 2.6 + noise1 * 0.5), 2.0) *
    Math.exp(-Math.pow((ri - 0.34) / 0.22, 2)) *
    0.55;

  // Thinking: delicate luminous orbital calculation nodes revolving cleanly around the iris!
  let thoughtNodes = 0;
  if (params.ringResonance > 0.55) {
    const nodeWeight = clamp((params.ringResonance - 0.55) / 0.4, 0, 1);
    for (let k = 0; k < 3; k++) {
      const orbitR = 0.36 + k * 0.14;
      const orbitAng = t * (0.95 - k * 0.22) * (k % 2 === 0 ? 1 : -1) + k * 2.1;
      const nxNode = gazeX + Math.cos(orbitAng) * orbitR;
      const nyNode = gazeY + Math.sin(orbitAng) * orbitR * 0.78;
      const nd = Math.sqrt((sx - nxNode) * (sx - nxNode) + (sy - nyNode) * (sy - nyNode));
      thoughtNodes += Math.exp(-Math.pow(nd / 0.055, 2)) * nodeWeight * 0.95;
    }
  }

  // Excited: exuberant radial starburst rays + twinkling outer joy sparkles (exclude affection)
  const excitedMoodWeight = clamp(((params.smileCurve - 0.5) / 0.5) * (1 - affectionWeight), 0, 1);
  const flareSpikes =
    Math.pow(
      Math.max(0, Math.sin(irisAngle * 12 - swirlSpin * 1.9 + noise2 * (2.2 + params.turbulence * 2.2))),
      2.6,
    ) *
    Math.exp(-Math.pow((ri - 0.56) / 0.34, 2)) *
    params.flareIntensity *
    (0.58 + excitedMoodWeight * 0.32);

  let excitedTwinkles = 0;
  if (excitedMoodWeight > 0.2) {
    const glintAng = irisAngle * 8 + t * 1.4;
    const starRay =
      Math.pow(Math.max(0, Math.cos(glintAng)), 16) *
      Math.exp(-Math.pow((ri - 0.7) / 0.4, 2)) *
      excitedMoodWeight *
      0.72;
    excitedTwinkles = starRay;
  }

  // Wonder: shimmering celestial aurora curtains + twinkling constellation motes cradling the wide-open eye
  let wonderAurora = 0;
  let wonderStars = 0;
  if (wonderWeight > 0.05) {
    if (sy < 0.25 && sy > -1.25) {
      const curtainWave =
        Math.sin(sx * 4.2 + t * 0.85 + noise1 * 1.6) * 0.5 +
        0.5 * Math.cos(sx * 7.8 - t * 0.65 + sy * 2.4);
      const curtainBand =
        Math.exp(-Math.pow((sy + 0.62 + Math.sin(sx * 2.6 + t * 0.5) * 0.14) / 0.34, 2)) *
        smoothstep(1.38, 0.25, Math.abs(sx));
      wonderAurora =
        Math.pow(clamp(curtainWave * 0.65 + 0.35, 0, 1), 2.1) *
        curtainBand *
        wonderWeight *
        0.78;
    }
    const constellationRing = Math.exp(-Math.pow((ri - 0.68) / 0.26, 2));
    const starSpoke = Math.pow(Math.max(0, Math.sin(irisAngle * 6 + t * 0.55)), 18);
    wonderStars = constellationRing * starSpoke * wonderWeight * 0.95;
  }

  // Affection: warm heart-harmonic rose-gold cradle + drifting luminous star-hearts rising tenderly
  let affectionGlow = 0;
  let affectionHearts = 0;
  if (affectionWeight > 0.05) {
    // Heartbeat radial pulse radiating softly from the golden center
    const heartBeat = 0.65 + 0.35 * Math.pow(Math.max(0, Math.sin(t * 2.2)), 2);
    affectionGlow =
      Math.exp(-Math.pow((ri - 0.44) / 0.28, 2)) *
      (0.35 + 0.65 * Math.exp(-Math.pow((sy + 0.08 * Math.abs(sx) - 0.02) / 0.36, 2))) *
      heartBeat *
      affectionWeight *
      0.56;

    const heartAnchors = [
      { bx: -0.78, y0: 0.42, span: 1.05, speed: 0.22, phase: 0.1 },
      { bx: 0.82, y0: 0.38, span: 1.0, speed: 0.25, phase: 0.52 },
      { bx: -0.44, y0: -0.35, span: 0.65, speed: 0.19, phase: 0.34 },
      { bx: 0.48, y0: -0.32, span: 0.68, speed: 0.21, phase: 0.78 },
    ];
    for (let i = 0; i < heartAnchors.length; i++) {
      const ha = heartAnchors[i];
      const cycle = (t * ha.speed + ha.phase) % 1;
      const hy = ha.y0 - cycle * ha.span;
      const hx = ha.bx + Math.sin(cycle * Math.PI * 2 + i * 1.4) * 0.06;
      const fade = smoothstep(0.0, 0.15, cycle) * smoothstep(1.0, 0.72, cycle);
      const dx = (sx - hx) / 0.068;
      const dy = -(sy - hy) / 0.068; // upright heart coordinates
      const hEq = Math.pow(dx * dx + dy * dy - 1, 3) - dx * dx * dy * dy * dy;
      if (hEq < 0.45) {
        const hVal = smoothstep(0.45, -0.35, hEq) * fade * affectionWeight;
        affectionHearts = Math.max(affectionHearts, hVal * 1.12);
      }
    }
  }

  // Melancholy: tender falling silver-blue stardust rain drifting slowly below the eye
  let melancholyRain = 0;
  if (melancholyWeight > 0.05) {
    const rainCols = [-0.82, -0.54, -0.28, 0.04, 0.32, 0.58, 0.86];
    for (let i = 0; i < rainCols.length; i++) {
      const rx = rainCols[i] + Math.sin(t * 0.6 + i * 1.7) * 0.025;
      const dx = Math.abs(sx - rx);
      if (dx < 0.055) {
        const dropCycle = (t * (0.28 + (i % 3) * 0.07) + i * 0.37) % 1;
        const dropY = -0.55 + dropCycle * 1.65;
        const tailDist = dropY - sy;
        if (tailDist > -0.04 && tailDist < 0.24) {
          const streak =
            Math.exp(-Math.pow(dx / 0.024, 2)) *
            smoothstep(0.24, 0.0, tailDist) *
            smoothstep(-0.04, 0.015, tailDist) *
            smoothstep(0.0, 0.12, dropCycle) *
            smoothstep(1.0, 0.82, dropCycle);
          melancholyRain = Math.max(melancholyRain, streak * melancholyWeight * 0.88);
        }
      }
    }
  }

  // Overheating (celestial helper running too hot): rising wavy steam plumes, gentle thermal expansion waves,
  // and cool cyan condensation mist droplets — warm & flustered, never angry!
  let heatSteamPlumes = 0;
  let thermalPulseWaves = 0;
  let coolingMistDrops = 0;
  if (overheatWeight > 0.05) {
    // Gentle outward radiating warmth ripples
    thermalPulseWaves =
      Math.pow(0.5 + 0.5 * Math.sin(ri * 16 - t * 2.4 + noise1 * 0.9), 2.4) *
      Math.exp(-Math.pow((ri - 0.56) / 0.34, 2)) *
      overheatWeight *
      (0.38 + speech.level * 0.25);

    // Rising wavy heat-shimmer steam ribbons drifting upward above the warm nebula
    if (sy < -0.26 && sy > -1.24 && Math.abs(sx) < 0.88) {
      for (let s = -2; s <= 2; s++) {
        const baseX = s * 0.34 + Math.sin(sy * 5.2 + t * 2.8 + s * 1.4) * 0.075;
        const heightEnv = smoothstep(-0.26, -0.52, sy) * smoothstep(-1.24, -0.78, sy);
        const risePulse = 0.55 + 0.45 * Math.sin(sy * 4.5 + t * 3.1 + s * 1.9);
        const plume =
          Math.exp(-Math.pow((sx - baseX) / 0.048, 2)) *
          heightEnv *
          risePulse *
          overheatWeight;
        heatSteamPlumes = Math.max(heatSteamPlumes, plume * 0.82);
      }
    }

    // Soft cyan-blue condensation/sweat beads gently sliding down the outer rim of the warm nebula
    const dropAnchors = [
      { bx: -0.74, y0: -0.44, span: 0.56, speed: 0.26, phase: 0.15 },
      { bx: 0.78, y0: -0.36, span: 0.52, speed: 0.29, phase: 0.62 },
      { bx: 0.56, y0: -0.62, span: 0.44, speed: 0.23, phase: 0.38 },
      { bx: -0.52, y0: -0.58, span: 0.42, speed: 0.25, phase: 0.84 },
    ];
    for (let i = 0; i < dropAnchors.length; i++) {
      const dr = dropAnchors[i];
      const cycle = (t * dr.speed + dr.phase) % 1;
      const dropY = dr.y0 + cycle * dr.span;
      const dropX = dr.bx + Math.sin(cycle * Math.PI * 2 + i) * 0.025;
      const fade = smoothstep(0.0, 0.14, cycle) * smoothstep(1.0, 0.78, cycle);
      const ddx = (sx - dropX) / 0.048;
      const ddy = (sy - dropY) / 0.074;
      const bead = Math.exp(-(ddx * ddx + ddy * ddy)) * fade * overheatWeight;
      coolingMistDrops = Math.max(coolingMistDrops, bead * 1.05);
    }
  }

  // No dark angry brow shadow — celestial helpers stay luminous and approachable
  const browShadowMask = 1.0;

  // 4) BRILLIANT CENTRAL WHITE-DWARF STAR WITH 4-POINT DIFFRACTION SPIKES
  const starCenterX = gazeX;
  const starCenterY = gazeY;
  const starDx = sx - starCenterX;
  const starDy = sy - starCenterY;
  const starDist = Math.sqrt(starDx * starDx + starDy * starDy);

  const centralStarCore =
    Math.exp(-Math.pow(starDist / (0.044 + speech.level * 0.018), 2)) *
    eyeMask *
    (0.98 + 0.12 * Math.sin(t * 3.2));

  const spikeReach = lerp(0.14, 0.18, Math.max(idleWeight, excitedMoodWeight));
  const horizSpike =
    Math.exp(-Math.pow(starDy / 0.015, 2)) *
    Math.exp(-Math.pow(starDx / spikeReach, 2)) *
    eyeMask;
  const vertSpike =
    Math.exp(-Math.pow(starDx / 0.015, 2)) *
    Math.exp(-Math.pow(starDy / (spikeReach * 0.88), 2)) *
    eyeMask;
  const diffractionCross = Math.max(horizSpike, vertSpike) * lerp(0.78, 1.12, Math.max(idleWeight, excitedMoodWeight));

  const catchlight = Math.max(centralStarCore, diffractionCross);

  const lidVeil =
    (1 - eyeMask) *
    Math.exp(-Math.pow(re / 0.72, 2)) *
    (0.12 + 0.16 * Math.max(0, noise1 + 0.4)) *
    (0.55 + 0.45 * (1 - lidOpenness)) *
    (1 - idleWeight * 0.55);

  const lidRimWeight =
    lidRim * (0.28 + 0.38 * (1 - lidOpenness));

  const shimmer =
    1 + Math.sin(t * (3.5 + params.sparkleRate * 6.5) + cellSeed * TWO_PI) * params.sparkleRate * 0.14;

  const nebulaEnergy =
    ((outerBlueEnvelope * 0.88 +
      outerBlueTendrils +
      fieryOrangeRing * 1.22 +
      innerGoldenRim * 0.98 +
      flareSpikes * (0.42 + 0.58 * eyeMask) +
      excitedTwinkles +
      wonderAurora +
      wonderStars +
      affectionGlow +
      affectionHearts) *
      browShadowMask +
      innerBlueCavity * 0.98 +
      eventHorizonGlow * (0.65 + communePulse * 0.38) * eyeMask +
      thoughtWave +
      thoughtNodes +
      melancholyRain +
      thermalPulseWaves +
      heatSteamPlumes +
      coolingMistDrops +
      cosmicVoiceRings +
      cosmicVoiceWave * 1.15 +
      lidVeil * browShadowMask +
      lidRimWeight +
      rippleBoost) *
      params.luminance *
      shimmer +
    catchlight * (1.45 + wonderWeight * 0.25 + communePulse * 0.2);

  // Diffused Cloud Color Blending:
  // Perturb radial transition zones with multi-octave cloud turbulence, radial cometary wisps,
  // and subtle cell dithering so colors diffuse like billowy gas clouds instead of hard concentric lines!
  const pal = params.palette;
  let color      = pal.outerNebula;

  const cloudColorWarp =
    noise1 * 0.105 +
    noise2 * 0.075 +
    fineCloud * 0.055 +
    (cometarySpokes - 0.5) * 0.08 +
    (radialFilaments - 0.5) * 0.065 +
    (cellSeed - 0.5) * 0.048;
  const diffusedRi = ri + cloudColorWarp;

  // 1. Softly diffuse cerulean-blue inner cavity out into the inner cometary mist
  const innerBlueZone = smoothstep(0.46, 0.18, diffusedRi) * eyeMask;
  const innerBlueWeight = clamp(
    innerBlueZone * (0.76 + innerBlueCavity * 0.55) +
      thoughtWave * 0.9 +
      cosmicVoiceRings * 0.55,
    0,
    1,
  );
  color = lerpRGB(color, pal.iris, innerBlueWeight);

  // 2. Softly diffuse the golden-orange middle cloud into both the inner blue cavity and outer cobalt-blue nebula
  const innerToOrangeFade = smoothstep(0.22, 0.45, diffusedRi);
  const outerToBlueFade = smoothstep(0.86, 0.48, diffusedRi);
  const orangeCloudMask = innerToOrangeFade * outerToBlueFade * eyeMask;
  const orangeRingWeight = clamp(
    (fieryOrangeRing * 0.92 +
      orangeCloudMask * (0.58 + 0.34 * radialFilaments) +
      innerGoldenRim * 0.52 +
      flareSpikes * 0.48) *
      smoothstep(0.19, 0.39, diffusedRi),
    0,
    1,
  );
  color = lerpRGB(color, pal.midSwirl, orangeRingWeight);

  // 3. Soft warm white-gold mist on the inner cometary wisps, central star halo, and active peaks
  const coreHeat = clamp(
    innerGoldenRim * 0.72 +
      Math.max(0, fieryOrangeRing - 0.85) * 0.85 +
      centralStarCore * 0.95 +
      diffractionCross * 0.55 +
      thoughtNodes * 0.95 +
      excitedTwinkles * 0.8 +
      thermalPulseWaves * 0.65 +
      heatSteamPlumes * 0.55 +
      cosmicVoiceWave * 1.1 +
      rippleBoost * 0.65,
    0,
    1,
  );
  color = lerpRGB(color, pal.core, coreHeat);

  // Warm peach-cream tint on rising steam plumes & sparkling cyan-aqua tint on cooling sweat/mist drops
  if (heatSteamPlumes > 0.2) {
    color = lerpRGB(color, { r: 255, g: 222, b: 178 }, clamp(heatSteamPlumes * 0.85, 0, 0.88));
  }
  if (coolingMistDrops > 0.18) {
    color = lerpRGB(color, { r: 108, g: 224, b: 255 }, clamp(coolingMistDrops * 1.05, 0, 0.95));
  }
  if (wonderAurora > 0.16) {
    const auroraTint = lerpRGB({ r: 84, g: 236, b: 242 }, { r: 168, g: 142, b: 255 }, 0.5 + 0.5 * Math.sin(sx * 3.1 + t));
    color = lerpRGB(color, auroraTint, clamp(wonderAurora * 0.9, 0, 0.86));
  }
  if (wonderStars > 0.22) {
    color = lerpRGB(color, { r: 248, g: 252, b: 255 }, clamp(wonderStars, 0, 0.95));
  }
  if (affectionHearts > 0.18) {
    color = lerpRGB(color, { r: 255, g: 138, b: 168 }, clamp(affectionHearts * 1.05, 0, 0.96));
  }
  if (melancholyRain > 0.16) {
    color = lerpRGB(color, { r: 158, g: 204, b: 255 }, clamp(melancholyRain * 0.95, 0, 0.92));
  }

  if (lidVeil > 0.08 && eyeMask < 0.45) {
    const lidBlend = clamp((1 - eyeMask) * 0.58, 0, 0.74);
    color = lerpRGB(color, pal.lidTint, lidBlend);
  }
  if (lidRimWeight > 0.16) {
    color = lerpRGB(color, lerpRGB(pal.iris, pal.midSwirl, 0.5), clamp(lidRimWeight * 0.75, 0, 0.7));
  }
  if (catchlight > 0.22) {
    color = lerpRGB(color, pal.catchlight, clamp(catchlight, 0, 1));
  }

  let forceChar                    ;
  if (centralStarCore > 0.7) {
    forceChar = '@';
  } else if (diffractionCross > 0.42) {
    if (Math.abs(starDx) > Math.abs(starDy) * 1.5) {
      forceChar = '-';
    } else if (Math.abs(starDy) > Math.abs(starDx) * 1.5) {
      forceChar = '|';
    } else {
      forceChar = '+';
    }
  } else if (affectionHearts > 0.58) {
    forceChar = affectionHearts > 0.85 ? '*' : '+';
  } else if (wonderStars > 0.55) {
    forceChar = '+';
  } else if (melancholyRain > 0.36) {
    forceChar = melancholyRain > 0.62 ? '|' : ':';
  } else if (coolingMistDrops > 0.44) {
    forceChar = coolingMistDrops > 0.74 ? '0' : 'o';
  } else if (heatSteamPlumes > 0.34) {
    forceChar = '~';
  } else if (cosmicVoiceWave > 0.62) {
    forceChar = speech.syllable > 0.6 ? '=' : '~';
  }

  return {
    intensity: nebulaEnergy,
    color,
    forceChar,
  };
}

function evaluatePersonaField(
  personaId           ,
  evalX        ,
  evalY        ,
  t        ,
  breathWave        ,
  state                  ,
  rippleBoost        ,
  cellSeed        ,
)              {
  if (personaId === 'sparky') {
    return evaluateSparkyField(evalX, evalY, t, state, rippleBoost, cellSeed);
  }
  if (personaId === 'vesper') {
    return evaluateVesperField(evalX, evalY, t, state, rippleBoost, cellSeed);
  }
  return evaluateGodsEyeField(evalX, evalY, t, breathWave, state, rippleBoost, cellSeed);
}

/**
 * Evaluates a single ASCII cell in normalized eye coordinates (nx, ny),
 * seamlessly supporting the God's Eye Nebula, Sparky electric face, Vesper
 * celestial owl, and the dramatic vortex swirl-and-coalesce transition between them!
 */
export function evaluateNebulaCell(
  nx        ,
  ny        ,
  col        ,
  row        ,
  state                  ,
)                   {
  const { time, params, glyphRamp, persona, personaMorph, ripples, reducedMotion } = state;
  const motionScale = reducedMotion ? 0.25 : 1.0;
  const t = time * motionScale;

  const cameraZoom = state.communing?.cameraZoom ?? 1.0;
  const avatarOffsetY = state.communing?.avatarOffsetY ?? 0.0;
  const ax = nx * cameraZoom;
  const ay = (ny - avatarOffsetY) * cameraZoom;

  const breathWave = Math.sin(t * params.breathRate);
  const breathScale = 1 + breathWave * params.breathAmp;

  let sx = ax / breathScale;
  let sy = ay / breathScale;

  if (params.tremor > 0.01 && !reducedMotion) {
    const jitterFreq = t * 27;
    sx += Math.sin(jitterFreq + ay * 9.3) * params.tremor * 0.022;
    sy += Math.cos(jitterFreq * 1.17 + ax * 8.7) * params.tremor * 0.022;
  }

  // Interactive gravitational / electric ripples
  let rippleBoost = 0;
  for (let i = 0; i < ripples.length; i++) {
    const rp = ripples[i];
    const age = time - rp.startTime;
    if (age < 0 || age > 3.2) continue;
    const dx = sx - rp.x;
    const dy = sy - rp.y;
    const d = Math.sqrt(dx * dx + dy * dy);
    const waveRadius = age * 0.78;
    const ringDist = Math.abs(d - waveRadius);
    if (ringDist < 0.18) {
      const fade = (1 - age / 3.2) * rp.strength;
      const env = Math.cos((ringDist / 0.18) * (Math.PI * 0.5));
      const wave = env * env * fade;
      rippleBoost += wave * 0.55;
      if (d > 0.001) {
        sx += (dx / d) * wave * 0.065;
        sy += (dy / d) * wave * 0.065;
      }
    }
  }

  // Resolve active 3-way persona transition (with full backwards compatibility for legacy personaMorph)
  let fromPersona            = state.fromPersona ?? persona;
  const toPersona            = persona;
  let progress        ;
  if (state.morphProgress !== undefined) {
    progress = clamp(state.morphProgress, 0, 1);
  } else if (state.fromPersona === undefined && persona === 'sparky' && personaMorph > 0.002 && personaMorph < 0.998) {
    fromPersona = 'nebula';
    progress = clamp(personaMorph, 0, 1);
  } else if (state.fromPersona === undefined && persona === 'nebula' && personaMorph > 0.002 && personaMorph < 0.998) {
    fromPersona = 'sparky';
    progress = clamp(1 - personaMorph, 0, 1);
  } else {
    progress = 1;
  }

  const isMorphing = fromPersona !== toPersona && progress > 0.002 && progress < 0.998;
  const fromIsCharacter = fromPersona !== 'nebula' ? 1 : 0;
  const toIsCharacter = toPersona !== 'nebula' ? 1 : 0;
  const characterWeight = isMorphing ? lerp(fromIsCharacter, toIsCharacter, progress) : toIsCharacter;

  const rBase = Math.sqrt(sx * sx + sy * sy);
  const cellSeed = hash2D(col, row);

  // Rich deep-space starfield & faint cosmic stardust motes (denser around Sparky & Vesper so they feel formed from the nebula)
  let starVal = 0;
  let starIsWarm = false;
  const starInnerRadius = lerp(0.38, 0.26, characterWeight);
  if (rBase > starInnerRadius) {
    const h = hash2D(col * 1.13, row * 1.37);
    const starThreshold = lerp(0.966, 0.954, characterWeight);
    if (h > starThreshold) {
      const twinkle = 0.6 + 0.4 * Math.sin(t * (1.2 + h * 3.8) + h * 90);
      const brightTier = h > 0.991 ? 1.0 : h > 0.98 ? 0.74 : 0.46;
      const faceCoreFade = characterWeight > 0.1 ? smoothstep(0.35, 0.78, rBase) : 1.0;
      starVal = twinkle * brightTier * (0.45 + 0.55 * faceCoreFade);
      starIsWarm = hash2D(row * 2.17, col * 1.91) > 0.48;
    } else if (characterWeight > 0.2 && rBase > 0.68 && rBase < 1.55) {
      const dustCloud = cosmicFbm(sx * 2.2, sy * 2.2, t * 0.25);
      if (dustCloud > 0.15 && h > 0.89) {
        const dustEnv = Math.exp(-Math.pow((rBase - 1.05) / 0.38, 2));
        starVal = (0.11 + 0.08 * dustCloud) * dustEnv * characterWeight;
        starIsWarm = Math.sin(Math.atan2(sy, sx) * 2 + dustCloud * 2) > 0;
      }
    }
  }

  // Swirl-and-coalesce vortex transform during any persona morph
  const transitionEnergy = isMorphing ? Math.sin(progress * Math.PI) : 0;

  let evalX = sx;
  let evalY = sy;
  let vortexBurst = 0;
  let vortexColor      = { r: 255, g: 162, b: 56 };

  if (transitionEnergy > 0.004) {
    const angle = Math.atan2(sy, sx);
    const direction = progress < 0.5 ? 1 : -1;
    const twistAmount = transitionEnergy * (2.85 / (rBase + 0.3)) * (reducedMotion ? 0.35 : 1.0);
    const warpedAngle = angle + twistAmount * direction;
    const pullFactor = 1 + transitionEnergy * 0.24 * Math.exp(-rBase * 0.85);
    const warpedR = rBase * pullFactor;

    evalX = Math.cos(warpedAngle) * warpedR;
    evalY = Math.sin(warpedAngle) * warpedR;

    const spiralRibbon =
      0.5 +
      0.5 * Math.sin(warpedAngle * 4 - rBase * 6.5 - t * 5.2) *
      Math.cos(warpedAngle * 2 + rBase * 3.8 + t * 3.1);
    const radialBelt = Math.exp(-Math.pow((rBase - 0.58) / 0.46, 2));
    vortexBurst = transitionEnergy * radialBelt * (0.28 + 0.82 * Math.max(0, spiralRibbon));

    const colorWave = 0.5 + 0.5 * Math.sin(warpedAngle * 3 + rBase * 5 - t * 4);
    const tc = state.themeColors;
    const coolVortex = tc
      ? tc.primaryBright
      : toPersona === 'vesper' || fromPersona === 'vesper'
        ? { r: 72, g: 218, b: 242 }
        : { r: 64, g: 204, b: 255 };
    const warmVortex = tc ? tc.secondaryBright : { r: 255, g: 154, b: 48 };
    vortexColor = lerpRGB(coolVortex, warmVortex, colorWave);
  }

  // Evaluate active persona(s) — when zoomed out for Communing, skip pixels far outside the avatar's outer halo
  let energy = 0;
  let color      = params.palette.outerNebula;
  let forceChar                    ;

  const withinAvatarBounds = cameraZoom <= 1.12 || rBase < 1.72;
  if (withinAvatarBounds) {
    if (!isMorphing) {
      const activePersona = progress <= 0.002 ? fromPersona : toPersona;
      const sample = evaluatePersonaField(activePersona, evalX, evalY, t, breathWave, state, rippleBoost, cellSeed);
      energy = sample.intensity;
      color = sample.color;
      forceChar = sample.forceChar;
    } else {
      const mix = smoothstep(0.14, 0.86, progress);
      const fromSample = evaluatePersonaField(fromPersona, evalX, evalY, t, breathWave, state, rippleBoost, cellSeed);
      const toSample = evaluatePersonaField(toPersona, evalX, evalY, t, breathWave, state, rippleBoost, cellSeed);

      energy =
        lerp(fromSample.intensity, toSample.intensity, mix) * (1 - transitionEnergy * 0.22) +
        vortexBurst * 0.92;
      const baseCol = lerpRGB(fromSample.color, toSample.color, mix);
      color = lerpRGB(baseCol, vortexColor, clamp(vortexBurst * 1.05, 0, 0.85));
      forceChar = mix > 0.5 ? toSample.forceChar : fromSample.forceChar;
    }
  }

  // 3D depth-sorted orbiting moons, ringed moonlets, starlight probes & active focus interaction beams
  const satOverlay = evaluateSatellitesAtCell(
    sx,
    sy,
    t,
    state.satellites,
    state.satelliteInteraction,
    cellSeed,
  );
  let satTakesChar = false;
  if (satOverlay) {
    if (satOverlay.inFront) {
      // Front-hemisphere moon or interaction tether glides visibly in front of the avatar
      const frontBlend = clamp(satOverlay.intensity * 1.35, 0, 1);
      if (satOverlay.intensity > energy * 0.55 || satOverlay.intensity > 0.32) {
        energy = Math.max(energy, satOverlay.intensity * 1.12);
        color = lerpRGB(color, satOverlay.color, frontBlend);
        if (satOverlay.char && (satOverlay.intensity > 0.24 || satOverlay.intensity > energy * 0.65)) {
          forceChar = satOverlay.char;
          satTakesChar = true;
        }
      }
    } else {
      // Far-hemisphere moon passes cleanly behind the avatar, emerging around the silhouette
      const backVisibility = smoothstep(0.32, 0.1, energy);
      const backSatIntensity = satOverlay.intensity * backVisibility;
      if (backSatIntensity > 0.1 && backSatIntensity > energy * 0.85) {
        energy = Math.max(energy, backSatIntensity);
        color = lerpRGB(color, satOverlay.color, clamp(backVisibility * 0.92, 0, 1));
        if (satOverlay.char && backVisibility > 0.45) {
          forceChar = satOverlay.char;
          satTakesChar = true;
        }
      }
    }
  }

  // Communing mode: pulled-back cosmic huddle with monumental vague beings & braided collaborative streams
  const communeOverlay = evaluateCommuningAtCell(
    nx,
    ny,
    t,
    state.communing,
    state.themeColors,
    cellSeed,
  );
  let communeTakesChar = false;
  const communeOcclusion = communeOverlay ? communeOverlay.occlusion : 0;
  if (communeOverlay && communeOverlay.intensity > 0.08) {
    if (communeOverlay.inFrontOfAvatar) {
      // Collaborative streams & huddle confluence weave vividly into the avatar's outer halo
      if (communeOverlay.intensity > energy * 0.38 || communeOverlay.intensity > 0.22) {
        const cBlend = clamp(communeOverlay.intensity * 1.35, 0, 0.98);
        energy = Math.max(energy, communeOverlay.intensity * 1.1);
        color = lerpRGB(color, communeOverlay.color, cBlend);
        if (communeOverlay.char && (communeOverlay.intensity > 0.19 || communeOverlay.intensity > energy * 0.45)) {
          forceChar = communeOverlay.char;
          communeTakesChar = true;
        }
      }
    } else {
      // Monumental huddled presences loom behind and flanking the zoomed-out avatar
      const behindVis = smoothstep(0.46, 0.12, energy);
      const behindIntensity = communeOverlay.intensity * behindVis;
      if (behindIntensity > 0.085 && behindIntensity > energy * 0.72) {
        const cBlend = clamp(behindVis * 0.96, 0, 1);
        energy = Math.max(energy, behindIntensity);
        color = lerpRGB(color, communeOverlay.color, cBlend);
        if (communeOverlay.char && behindVis > 0.48) {
          forceChar = communeOverlay.char;
          communeTakesChar = true;
        }
      }
    }
  }

  // Background stars yield cleanly wherever the avatar, orbiting moon, collaborative stream, or dark huddled silhouette is present
  const starVisibility =
    smoothstep(0.22, 0.08, energy) * smoothstep(0.38, 0.06, communeOcclusion);
  const visibleStar = starVal * starVisibility;

  const finalIntensity = Math.max(energy, visibleStar * 0.72);
  if (finalIntensity < 0.085) {
    return null;
  }

  // Distant starlight tint only in open space / faintest outer fringe
  const overlayTakesChar = satTakesChar || communeTakesChar;
  if (!overlayTakesChar && visibleStar > energy && energy < 0.16) {
    const starColor = starIsWarm
      ? { r: 255, g: 224, b: 182 }
      : lerpRGB(params.palette.iris, params.palette.catchlight, 0.65);
    color = lerpRGB(color, starColor, smoothstep(0.16, 0.08, energy));
  }

  const rampLen = glyphRamp.length;
  let char        ;

  if (!overlayTakesChar && visibleStar > energy && energy < 0.12) {
    char = visibleStar > 0.68 ? '+' : visibleStar > 0.46 ? '·' : '.';
  } else if (forceChar) {
    char = forceChar;
  } else if (vortexBurst > 0.62 && transitionEnergy > 0.35) {
    // Crackling spiral coalesce glyphs during morph!
    const vortexGlyphs = '~/*+x%@';
    const vIdx = Math.min(vortexGlyphs.length - 1, Math.floor(cellSeed * vortexGlyphs.length));
    char = vortexGlyphs[vIdx];
  } else {
    const aboveFloor = Math.max(0, finalIntensity - 0.075);
    const toneMapped = 1 - Math.exp(-aboveFloor * 1.65);
    const dither = (cellSeed - 0.5) * 0.045;
    const normalized = clamp(toneMapped + dither, 0.02, 0.999);
    const glyphIndex = Math.min(rampLen - 1, Math.max(1, Math.floor(normalized * rampLen)));
    char = glyphRamp[glyphIndex];
  }

  const alpha = clamp(lerp(0.28, 1.0, 1 - Math.exp(-Math.max(0, finalIntensity - 0.08) * 1.9)), 0.2, 1.0);

  return {
    char,
    r: Math.round(clamp(color.r, 0, 255)),
    g: Math.round(clamp(color.g, 0, 255)),
    b: Math.round(clamp(color.b, 0, 255)),
    alpha,
  };
}

/**
 * Generates a plain-text ASCII snapshot of the current frame (Nebula or Sparky).
 */
export function buildPlainTextFrame(
  cols        ,
  rows        ,
  state                  ,
  charAspect         = 0.56,
)         {
  const safeCols = Math.max(10, Math.floor(cols));
  const safeRows = Math.max(6, Math.floor(rows));
  const halfCols = safeCols / 2;
  const halfRows = safeRows / 2;
  const scale = Math.min(halfCols * charAspect, halfRows) * 0.86;

  const lines           = new Array(safeRows);

  for (let row = 0; row < safeRows; row++) {
    let line = '';
    const ny = (row - halfRows) / scale;
    for (let col = 0; col < safeCols; col++) {
      const nx = ((col - halfCols) * charAspect) / scale;
      const cell = evaluateNebulaCell(nx, ny, col, row, state);
      line += cell ? cell.char : ' ';
    }
    lines[row] = line;
  }

  return lines.join('\n');
}
