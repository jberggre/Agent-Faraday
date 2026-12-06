import { clamp, lerp, lerpRGB, smoothstep } from './phases';
import type { FieldSample } from './sparky';
import type { NebulaFrameState, RGB } from './types';

const VESPER_PLUME_DEEP: RGB = { r: 22, g: 76, b: 192 };
const VESPER_PLUME_MID: RGB = { r: 44, g: 158, b: 236 };
const VESPER_PLUME_CYAN: RGB = { r: 84, g: 222, b: 244 };
const VESPER_GOLD_DEEP: RGB = { r: 218, g: 112, b: 30 };
const VESPER_GOLD_BRIGHT: RGB = { r: 255, g: 186, b: 64 };
const VESPER_HOT_CORAL: RGB = { r: 255, g: 82, b: 36 };
const VESPER_SLEEP_VIOLET: RGB = { r: 132, g: 122, b: 226 };
const VESPER_STAR_WHITE: RGB = { r: 248, g: 252, b: 255 };

function featherNoise(x: number, y: number, t: number): number {
  const a = Math.sin(x * 3.8 + t * 1.4 + Math.cos(y * 3.4 - t * 1.1));
  const b = Math.cos(y * 5.2 - t * 1.3 + Math.sin(x * 4.5 + t * 1.5)) * 0.55;
  return (a + b) / 1.55;
}

/**
 * Evaluates Vesper — a celestial stardust owl persona formed from the Helix Nebula,
 * with expressive feathered ear tufts, a luminous heart-shaped facial disc,
 * large gaze-tracking owl eyes, an articulated talking diamond beak, and scalloped
 * cosmic plumage across all five emotional phases.
 */
export function evaluateVesperField(
  sx: number,
  sy: number,
  t: number,
  state: NebulaFrameState,
  rippleBoost: number,
  cellSeed: number,
): FieldSample {
  const { params, gazeX, gazeY, blinkFactor, talkBlend, speech } = state;

  // Continuous mood weights derived from smoothly interpolated PhaseParameters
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

  // Expressive owl head-tilt in Thinking, Affection, Melancholy, Moon focus, or Communing with distant void entities!
  const moonFocus = state.satelliteInteraction?.focusStrength ?? 0;
  const moonTiltDir = state.satelliteInteraction ? clamp(state.satelliteInteraction.moonX, -1, 1) : 0;
  const communeBlend = state.communing?.blend ?? 0;
  const communePulse = state.communing?.pulseLevel ?? 0;
  const communeTiltDir = state.communing ? clamp(state.communing.targetGazeX * 5.2, -1, 1) : 0;

  const headTilt =
    thinkingWeight * (0.11 + 0.03 * Math.sin(t * 0.9)) * (1 - moonFocus * 0.6) +
    moonFocus * moonTiltDir * 0.11 * (1 - sleepWeight * 0.7) +
    communeBlend * communeTiltDir * 0.095 * (1 - moonFocus * 0.65) +
    affectionWeight * Math.sin(t * 1.1) * 0.065 +
    melancholyWeight * -0.075 +
    excitedWeight * Math.sin(t * 3.2) * 0.035 +
    speech.level * Math.sin(speech.cadencePhase * 0.65) * 0.025;
  const cosT = Math.cos(headTilt);
  const sinT = Math.sin(headTilt);

  const talkBob =
    speech.level *
    (0.012 + excitedWeight * 0.018 + overheatWeight * 0.012) *
    Math.sin(speech.cadencePhase * 0.85);
  const bobAmp =
    lerp(0.014, 0.026, excitedWeight + affectionWeight * 0.3) *
    (1 - overheatWeight * 0.5) *
    (1 - idleWeight * 0.5) *
    (1 - melancholyWeight * 0.45);
  const shiftedY = sy - Math.sin(t * params.breathRate) * bobAmp - talkBob - melancholyWeight * 0.032;

  // Pivot head rotation gently around the owl's neck/beak center (0, 0.16)
  const pivotY = 0.16;
  const rx = sx * cosT - (shiftedY - pivotY) * sinT;
  const ry = sx * sinT + (shiftedY - pivotY) * cosT + pivotY;

  // Keep shoulders slightly more grounded than the tilted head
  const x = lerp(sx, rx, smoothstep(0.62, 0.12, shiftedY));
  const y = lerp(shiftedY, ry, smoothstep(0.62, 0.12, shiftedY));

  const fNoise = featherNoise(
    x * 1.5,
    y * 1.5,
    t * (0.35 + params.swirlSpeed * 0.55 + speech.level * 0.3),
  );

  // Mood-attuned cosmic owl palette driven by active color theme (defaults to Classic cobalt & gold)
  const tc = state.themeColors;
  const basePlumeMid = tc ? tc.primaryIdle : VESPER_PLUME_MID;
  const basePlumeDeep = tc ? tc.primaryDeep : VESPER_PLUME_DEEP;
  const basePlumeCyan = tc ? tc.coreGlow : VESPER_PLUME_CYAN;
  const baseGoldBright = tc ? tc.secondaryBright : VESPER_GOLD_BRIGHT;
  const baseGoldDeep = tc ? tc.secondaryDeep : VESPER_GOLD_DEEP;

  let plumeBlue = lerpRGB(basePlumeMid, VESPER_SLEEP_VIOLET, sleepWeight * 0.48 + melancholyWeight * 0.42);
  plumeBlue = lerpRGB(plumeBlue, basePlumeCyan, excitedWeight * 0.35 + wonderWeight * 0.42 + communePulse * 0.2);

  const plumeDeep = lerpRGB(
    basePlumeDeep,
    { r: 52, g: 46, b: 120 },
    sleepWeight * 0.5 + melancholyWeight * 0.45,
  );

  let accentGold = lerpRGB(baseGoldBright, VESPER_HOT_CORAL, overheatWeight * 0.52);
  accentGold = lerpRGB(accentGold, { r: 255, g: 142, b: 172 }, affectionWeight * 0.62);
  accentGold = lerpRGB(accentGold, { r: 172, g: 204, b: 250 }, melancholyWeight * 0.55);
  accentGold = lerpRGB(accentGold, { r: 196, g: 186, b: 248 }, sleepWeight * 0.45);

  const deepGold = lerpRGB(
    baseGoldDeep,
    { r: 184, g: 52, b: 26 },
    overheatWeight * 0.56,
  );

  // 1) Swirling Nebular Dust & Starlight Aura enveloping Vesper
  const rRadial = Math.sqrt(x * x + y * y);
  const thetaRadial = Math.atan2(y, x);
  const nebulaSwirlAngle =
    thetaRadial + t * (0.07 + params.swirlSpeed * 0.24) + 0.42 / (rRadial + 0.45);
  const dustA = featherNoise(
    Math.cos(nebulaSwirlAngle) * rRadial * 1.5,
    Math.sin(nebulaSwirlAngle) * rRadial * 1.5,
    t * 0.28,
  );
  const dustB = featherNoise(x * 2.6 - dustA * 0.5, y * 2.6 + dustA * 0.5, -t * 0.22);
  const dustHaloBand =
    Math.exp(-Math.pow((rRadial - (1.02 + dustA * 0.13)) / 0.34, 2)) *
    smoothstep(0.58, 0.88, rRadial);
  const nebulaDustCloud =
    dustHaloBand *
    clamp(0.5 + 0.36 * Math.sin(nebulaSwirlAngle * 3 - rRadial * 3.8 + dustB * 2.0) + 0.25 * dustA, 0.16, 1.0) *
    (0.24 + 0.12 * (1 - sleepWeight * 0.45));
  const dustGoldMix = clamp(
    0.4 + 0.48 * Math.sin(thetaRadial * 2.0 - rRadial * 3.1 + dustA * 2.2 + t * 0.35),
    0,
    1,
  );

  // 2) Rounded Owl Head Crown + Feathered Wing-Mantle Shoulders
  const headCenterY = -0.1;
  const hx = x / 0.78;
  const hy = (y - headCenterY) / 0.66;
  const headR = Math.sqrt(hx * hx + hy * hy);
  const headMask = smoothstep(1.06, 0.74, headR + fNoise * 0.035);
  const headOutline =
    Math.exp(-Math.pow((headR - 0.96 + fNoise * 0.032) / 0.11, 2)) *
    smoothstep(0.45, 0.08, y);

  // Soft scalloped cosmic feather body & shoulders below the head (y in 0.24 .. 0.96)
  let bodyFeathers = 0;
  let bodyOutline = 0;
  let chestScallops = 0;
  if (y > 0.2 && y < 1.02 && Math.abs(x) < 1.1) {
    const bodyT = clamp((y - 0.24) / 0.7, 0, 1);
    // Gentle flared owl mantle silhouette that tapers softly at the bottom edge
    const shoulderWidth = (0.68 + 0.24 * Math.sin(bodyT * Math.PI * 0.85)) * (1 + excitedWeight * 0.06);
    const bx = Math.abs(x) / shoulderWidth;
    const bodyVertFade = smoothstep(1.0, 0.68, y) * smoothstep(0.18, 0.34, y);
    const inBody = smoothstep(1.08, 0.74, bx + fNoise * 0.04) * bodyVertFade;

    // Scalloped overlapping owl chest feather arcs!
    const featherWave =
      Math.sin(x * 16.5 + Math.floor(y * 12) * 1.55) * 0.5 + 0.5;
    const rowWave =
      Math.sin((y + featherWave * 0.038 - speech.level * 0.015) * 26.0) * 0.5 + 0.5;
    chestScallops =
      inBody *
      Math.pow(rowWave, 2.2) *
      smoothstep(0.88, 0.18, bx) *
      (0.32 + 0.18 * (1 - sleepWeight * 0.5) + speech.level * 0.16);

    bodyFeathers = inBody * (0.16 + 0.1 * Math.max(0, fNoise + 0.3));
    bodyOutline =
      Math.exp(-Math.pow((bx - 0.96 + fNoise * 0.04) / 0.12, 2)) *
      bodyVertFade *
      0.66;
  }

  // 3) Signature Feathered Ear Tufts (left & right swept cosmic plumes)
  const sideSign = x < 0 ? -1 : 1;
  const absX = Math.abs(x);
  let earTufts = 0;
  let tuftTipGlow = 0;

  if (absX > 0.2 && absX < 1.15 && y < -0.18 && y > -1.12) {
    // Dynamic tuft angle & length per mood (with subtle asymmetry in Thinking!)
    const isRight = sideSign > 0;
    const tuftStartX = 0.42;
    const tuftStartY = -0.48;

    let tuftAngle = 0.72; // radians above horizontal (poised 41 deg sweep in Idle)
    let tuftLength = 0.48;

    if (excitedWeight > 0.05) {
      tuftAngle += excitedWeight * 0.36; // tall proud perked tufts!
      tuftLength += excitedWeight * 0.14;
    }
    if (wonderWeight > 0.05) {
      tuftAngle += wonderWeight * 0.42; // tall alert star-listening ear tufts!
      tuftLength += wonderWeight * 0.15;
    }
    if (affectionWeight > 0.05) {
      tuftAngle -= affectionWeight * 0.22; // soft cozy relaxed feathers
    }
    if (melancholyWeight > 0.05) {
      tuftAngle -= melancholyWeight * 0.62; // gently lowered wistful tufts
      tuftLength -= melancholyWeight * 0.06;
    }
    if (thinkingWeight > 0.05) {
      // Curious asymmetrical ear tufts: right perks steeply, left tilts wide!
      tuftAngle += thinkingWeight * (isRight ? 0.32 : -0.16);
      tuftLength += thinkingWeight * (isRight ? 0.08 : -0.02);
    }
    if (sleepWeight > 0.05) {
      tuftAngle -= sleepWeight * 0.56; // tucked flat & cozy
      tuftLength -= sleepWeight * 0.12;
    }
    if (overheatWeight > 0.05) {
      tuftAngle -= overheatWeight * 0.74; // wilted & drooping in the heat!
      tuftLength -= overheatWeight * 0.04;
    }

    // Gentle living feather flutter when speaking or excited
    tuftAngle +=
      Math.sin(t * (2.6 + excitedWeight * 3.5) + sideSign * 0.9) *
      (0.03 + excitedWeight * 0.05 + speech.level * 0.07);

    const dirX = Math.cos(tuftAngle);
    const dirY = -Math.sin(tuftAngle);
    const relX = absX - tuftStartX;
    const relY = y - tuftStartY;

    const along = relX * dirX + relY * dirY;
    const perp = -relX * dirY + relY * dirX;

    if (along > -0.08 && along < tuftLength + 0.12) {
      const u = clamp(along / tuftLength, 0, 1);
      // Slight graceful outward curl near the feather tip
      const curveOffset = u * u * lerp(0.055, -0.04, overheatWeight);
      const halfWidth = lerp(0.125, 0.024, Math.pow(u, 0.85));
      const featherStrand =
        0.72 + 0.28 * Math.sin(perp * 38 + along * 14 + fNoise * 1.8);
      const lengthEnv = smoothstep(-0.06, 0.06, along) * smoothstep(tuftLength + 0.08, tuftLength - 0.04, along);
      const tuftCore =
        Math.exp(-Math.pow((perp - curveOffset) / halfWidth, 2)) * lengthEnv * featherStrand;

      earTufts = tuftCore * 1.05;
      tuftTipGlow = tuftCore * smoothstep(0.45, 0.92, u);
    }
  }

  // 4) Iconic Heart-Shaped Twin Facial Disc Rim
  const eyeCenterX = 0.295;
  const eyeCenterY = -0.11;
  const ex = x - sideSign * eyeCenterX;
  const ey = y - eyeCenterY;

  const leftDiscR = Math.sqrt(Math.pow((x + 0.28) / 0.365, 2) + Math.pow((y + 0.08) / 0.365, 2));
  const rightDiscR = Math.sqrt(Math.pow((x - 0.28) / 0.365, 2) + Math.pow((y + 0.08) / 0.365, 2));
  // Smooth union of the two circular eye-discs creates the unmistakable owl heart-disc!
  const kSmooth = 0.18;
  const hUnion = clamp(0.5 + (0.5 * (rightDiscR - leftDiscR)) / kSmooth, 0, 1);
  const discField = lerp(rightDiscR, leftDiscR, hUnion) - kSmooth * hUnion * (1 - hUnion);

  const discAngle = Math.atan2(ey, ex);
  const radialDiscFeathers =
    0.62 + 0.38 * Math.sin(discAngle * 22 + fNoise * 1.5);
  const facialDiscRim =
    Math.exp(-Math.pow((discField - 0.98 + fNoise * 0.025) / 0.088, 2)) *
    radialDiscFeathers *
    (0.88 + excitedWeight * 0.22);

  // Subtle soft luminous inner feather disc radiating behind the eyes
  const facialDiscInterior =
    smoothstep(1.02, 0.65, discField) *
    (0.14 + 0.08 * radialDiscFeathers);

  // V-shaped feathered brow crest diving down between the eyes toward the beak
  const browCrestDist = Math.abs(y - (-0.28 + Math.abs(x) * 0.56));
  const browCrest =
    Math.abs(x) < 0.34
      ? Math.exp(-Math.pow(browCrestDist / 0.044, 2)) *
        smoothstep(0.34, 0.04, Math.abs(x)) *
        (0.74 + thinkingWeight * 0.24)
      : 0;

  // 5) Large Expressive Cosmic Owl Eyes (centered at ±0.295, -0.11)
  const eyeOpen = clamp(
    params.eyelidOpenness * (1 - blinkFactor * 0.95) + speech.level * excitedWeight * 0.05,
    0.04,
    1.08,
  );
  const eyeWidth = lerp(0.205, 0.236, Math.max(excitedWeight, wonderWeight));
  const eyeNormX = clamp(ex / eyeWidth, -1, 1);
  const eyeArch = Math.pow(Math.max(0, 1 - eyeNormX * eyeNormX), 0.72);

  let upperLid = -eyeArch * lerp(0.195, 0.234, Math.max(excitedWeight, wonderWeight)) * eyeOpen;
  let lowerLid = eyeArch * lerp(0.185, 0.218, Math.max(excitedWeight, wonderWeight)) * eyeOpen;

  if (idleWeight > 0.05) {
    upperLid += idleWeight * 0.02 * eyeArch;
  }
  if (thinkingWeight > 0.1) {
    lowerLid -= thinkingWeight * 0.042 * eyeArch;
    if (sideSign < 0) {
      upperLid += thinkingWeight * 0.03 * eyeArch;
    }
  }
  if (melancholyWeight > 0.05) {
    // Tender drooping outer eyelids for soft wistful owl eyes
    const outerDroop = clamp((ex * sideSign) / eyeWidth, -1, 1);
    upperLid += melancholyWeight * (0.048 + 0.062 * outerDroop) * eyeArch;
  }
  if (overheatWeight > 0.05) {
    // Weary, heat-exhausted drooping outer eyelids
    const outerDroop = clamp((ex * sideSign) / eyeWidth, -1, 1);
    upperLid += overheatWeight * (0.055 + 0.072 * outerDroop) * eyeArch;
    lowerLid -= overheatWeight * 0.025 * eyeArch;
  }

  const sleepCrescentY = 0.038 * (1 - eyeNormX * eyeNormX);
  const isNearEyeX = Math.abs(ex) < eyeWidth;
  const sleepLidLine =
    sleepWeight > 0.15 && isNearEyeX
      ? Math.exp(-Math.pow((ey - sleepCrescentY) / 0.032, 2)) * eyeArch * sleepWeight
      : 0;

  // Affection: cozy warm curved happy owl smile-eyes (`^ ^` crescents)!
  const happyOwlEyeY = -0.062 * (1 - eyeNormX * eyeNormX) + 0.028;
  const happyOwlEyeLine =
    affectionWeight > 0.15 && isNearEyeX
      ? Math.exp(-Math.pow((ey - happyOwlEyeY) / 0.034, 2)) *
        smoothstep(1.0, 0.64, Math.abs(eyeNormX)) *
        affectionWeight *
        1.26
      : 0;

  const closedEyeBlend = clamp(sleepWeight + affectionWeight * 0.94, 0, 1);
  const inEyeDist = Math.min(ey - upperLid, lowerLid - ey);
  const openEyeMask =
    isNearEyeX && closedEyeBlend < 0.88
      ? clamp((inEyeDist + 0.015) / 0.034, 0, 1) * clamp(eyeArch * 2.5, 0, 1) * (1 - closedEyeBlend * 0.94)
      : 0;

  const eyeRim =
    isNearEyeX && eyeArch > 0.08
      ? Math.max(
          Math.exp(-Math.pow((ey - upperLid) / 0.028, 2)),
          Math.exp(-Math.pow((ey - lowerLid) / 0.028, 2)) * 0.88,
        ) *
        eyeArch *
        (1 - closedEyeBlend * 0.88)
      : 0;

  // Big luminous owl irises & gaze-tracking pupils
  const externalFocus = Math.max(moonFocus, communeBlend * 0.75);
  const thinkGazeX = thinkingWeight * 0.032 * (1 - externalFocus);
  const thinkGazeY =
    (-thinkingWeight * 0.026 - wonderWeight * 0.024 + melancholyWeight * 0.038) * (1 - externalFocus);
  const pGazeX = clamp(gazeX * 0.42 + thinkGazeX, -0.075, 0.075);
  const pGazeY = clamp(gazeY * 0.34 + thinkGazeY, -0.06, 0.06);
  const px = ex - pGazeX;
  const py = ey - pGazeY;
  const pupilDist = Math.sqrt(px * px + py * py);
  const pupilR = lerp(0.068, 0.11, clamp((params.pupilRadius - 0.1) / 0.16, 0, 1));

  const irisSpokes = 0.76 + 0.24 * Math.sin(Math.atan2(py, px) * 14 + t * 0.9);
  const eyeIrisGlow =
    openEyeMask *
    irisSpokes *
    (0.55 + 0.65 * Math.exp(-Math.pow((pupilDist - pupilR * 1.25) / 0.065, 2))) *
    smoothstep(pupilR * 0.68, pupilR * 1.02, pupilDist);

  // Brilliant starlight catchlights (twin glints + big star sparkle in Excited & Wonder!)
  const cDist = Math.sqrt(Math.pow(px + 0.032, 2) + Math.pow(py + 0.032, 2));
  const cDist2 = Math.sqrt(Math.pow(px - 0.028, 2) + Math.pow(py - 0.022, 2));
  let eyeCatchlight =
    Math.max(
      Math.exp(-Math.pow(cDist / lerp(0.03, 0.04, wonderWeight), 2)) * (1.48 + wonderWeight * 0.28),
      Math.exp(-Math.pow(cDist2 / lerp(0.018, 0.026, wonderWeight + melancholyWeight * 0.6), 2)) * (0.9 + wonderWeight * 0.4 + melancholyWeight * 0.3),
    ) * openEyeMask;
  if (excitedWeight > 0.2 || wonderWeight > 0.2) {
    const starW = Math.max(excitedWeight, wonderWeight);
    const starH = Math.exp(-Math.pow(py / 0.018, 2)) * Math.exp(-Math.pow(px / 0.086, 2));
    const starV = Math.exp(-Math.pow(px / 0.018, 2)) * Math.exp(-Math.pow(py / 0.086, 2));
    eyeCatchlight = Math.max(eyeCatchlight, Math.max(starH, starV) * openEyeMask * starW * 1.44);
  }

  const insidePupilVoid =
    openEyeMask * smoothstep(pupilR * 0.94, pupilR * 0.56, pupilDist) * (1 - clamp(eyeCatchlight, 0, 1));

  // 6) Articulated Golden Diamond Beak (opens in Wonder awe, Talking, or Overheating panting!)
  const beakTopY = 0.025;
  const beakMidY = 0.135;
  const beakTipY = 0.265;
  const pantOpen = overheatWeight * (0.045 + 0.025 * Math.sin(t * 6.2));
  const wonderOpen = wonderWeight * (0.052 + 0.008 * Math.sin(t * 1.5));
  const communeOpen = communePulse * 0.022;
  const talkJawOpen =
    speech.syllable *
    (sleepWeight > 0.5 ? 0.045 : excitedWeight > 0.4 ? 0.115 : 0.088);
  const excitedChirp = excitedWeight * 0.038;
  const beakOpen = Math.max(pantOpen, wonderOpen, communeOpen, talkJawOpen + excitedChirp * 0.45);

  let beakGlow = 0;
  let beakMouthInterior = 0;
  let beakTipCore = 0;

  if (Math.abs(x) < 0.17 && y > beakTopY - 0.04 && y < beakTipY + beakOpen + 0.08) {
    // Upper diamond beak
    const upperWidthAtY =
      y < beakMidY
        ? lerp(0.012, 0.115, clamp((y - beakTopY) / (beakMidY - beakTopY), 0, 1))
        : lerp(0.115, 0.014, clamp((y - beakMidY) / (beakTipY - beakMidY), 0, 1));

    if (y >= beakTopY - 0.02 && y <= beakTipY + 0.02) {
      const distEdge = Math.abs(x) - upperWidthAtY;
      const inUpperBeak = smoothstep(0.028, -0.018, distEdge);
      const beakRim = Math.exp(-Math.pow(distEdge / 0.024, 2));
      beakGlow = Math.max(beakGlow, Math.max(inUpperBeak * 0.95, beakRim * 1.15));
      const tipD = Math.sqrt(x * x + Math.pow(y - beakTipY, 2));
      beakTipCore = Math.exp(-Math.pow(tipD / 0.034, 2));
    }

    // Articulated lower mandible when talking, chirping, or panting!
    if (beakOpen > 0.016) {
      const lowerTop = beakMidY + 0.02;
      const lowerTip = beakTipY + beakOpen;
      if (y > lowerTop && y < lowerTip + 0.03) {
        const lt = clamp((y - lowerTop) / Math.max(0.04, lowerTip - lowerTop), 0, 1);
        const lowerHalfW = lerp(0.092 * (1 + speech.vowelWidth * 0.18), 0.014, lt);
        const lowerEdgeDist = Math.abs(x) - lowerHalfW;
        const lowerRim = Math.exp(-Math.pow(lowerEdgeDist / 0.024, 2)) * smoothstep(0.0, 0.15, lt);
        beakGlow = Math.max(beakGlow, lowerRim * 1.12);

        if (Math.abs(x) < lowerHalfW * 0.85 && y > beakMidY + 0.05 && y < lowerTip - 0.015) {
          beakMouthInterior =
            (0.55 + speech.level * 0.7 + overheatWeight * 0.45) *
            smoothstep(lowerHalfW, lowerHalfW * 0.35, Math.abs(x));
        }
      }
    }
  }

  // Warm flushed rosy-gold owl cheeks under the outer eyes (Excited & Overheating)
  const cheekDistL = Math.sqrt(Math.pow((x + 0.48) / 0.15, 2) + Math.pow((y - 0.13) / 0.105, 2));
  const cheekDistR = Math.sqrt(Math.pow((x - 0.48) / 0.15, 2) + Math.pow((y - 0.13) / 0.105, 2));
  const cheekGlow =
    (Math.exp(-cheekDistL * cheekDistL * 1.6) + Math.exp(-cheekDistR * cheekDistR * 1.6)) *
    (params.cheekGlow * 0.75 + overheatWeight * 0.4 + speech.level * 0.2) *
    0.58;

  // 7) Mood-Specific Expressive Cosmic Details for Vesper
  // Thinking: Delicate 3-star constellation arc hovering above Vesper's perked right tuft!
  let constellationNodes = 0;
  if (thinkingWeight > 0.2) {
    const stars = [
      { cx: 0.78, cy: -0.92, r: 0.045 },
      { cx: 0.96, cy: -0.82, r: 0.058 },
      { cx: 1.08, cy: -0.98, r: 0.072 },
    ];
    for (let i = 0; i < stars.length; i++) {
      const s = stars[i];
      const bob = Math.sin(t * 2.1 + i * 1.3) * 0.02;
      const d = Math.sqrt(Math.pow(x - s.cx, 2) + Math.pow(y - (s.cy + bob), 2));
      const twinkle = 0.7 + 0.3 * Math.sin(t * 3.4 + i * 1.9);
      constellationNodes += Math.exp(-Math.pow(d / s.r, 2)) * twinkle * thinkingWeight * 1.05;
    }
  }

  // Excited: Joyful starlight sparkles bursting around Vesper's ruffled plumage!
  let excitedSparkles = 0;
  if (excitedWeight > 0.2) {
    const starCoords = [
      { cx: -0.96, cy: -0.66, phase: 0.3 },
      { cx: 0.98, cy: -0.62, phase: 1.9 },
      { cx: -0.98, cy: 0.18, phase: 3.4 },
      { cx: 0.98, cy: 0.24, phase: 4.7 },
      { cx: 0.0, cy: -0.94, phase: 2.5 },
    ];
    for (let i = 0; i < starCoords.length; i++) {
      const sc = starCoords[i];
      const twinkle = Math.pow(0.5 + 0.5 * Math.sin(t * 4.5 + sc.phase + speech.level * 2.0), 1.6);
      const dx = Math.abs(x - sc.cx);
      const dy = Math.abs(y - sc.cy);
      const hArm = Math.exp(-Math.pow(dy / 0.024, 2)) * Math.exp(-Math.pow(dx / (0.11 * twinkle + 0.02), 2));
      const vArm = Math.exp(-Math.pow(dx / 0.024, 2)) * Math.exp(-Math.pow(dy / (0.11 * twinkle + 0.02), 2));
      excitedSparkles += Math.max(hArm, vArm) * twinkle * excitedWeight * 0.95;
    }
  }

  // Wonder: Twinkling starlight constellation crown shimmering gracefully above Vesper's tall tufts!
  let wonderConstellation = 0;
  if (wonderWeight > 0.15) {
    const crownStars = [
      { cx: -0.78, cy: -0.92, phase: 0.4 },
      { cx: -0.34, cy: -1.04, phase: 1.8 },
      { cx: 0.0, cy: -1.08, phase: 2.9 },
      { cx: 0.36, cy: -1.04, phase: 4.1 },
      { cx: 0.8, cy: -0.9, phase: 5.2 },
    ];
    for (let i = 0; i < crownStars.length; i++) {
      const cs = crownStars[i];
      const bob = Math.sin(t * 1.5 + cs.phase) * 0.025;
      const twinkle = Math.pow(0.55 + 0.45 * Math.sin(t * 3.1 + cs.phase), 1.4);
      const dx = Math.abs(x - cs.cx);
      const dy = Math.abs(y - (cs.cy + bob));
      const cross = Math.max(
        Math.exp(-Math.pow(dy / 0.02, 2)) * Math.exp(-Math.pow(dx / (0.095 * twinkle + 0.02), 2)),
        Math.exp(-Math.pow(dx / 0.02, 2)) * Math.exp(-Math.pow(dy / (0.095 * twinkle + 0.02), 2)),
      );
      wonderConstellation = Math.max(wonderConstellation, cross * twinkle * wonderWeight * 1.08);
    }
  }

  // Affection: Warm rose-gold heart wisps floating upward around Vesper's heart-shaped facial disc
  let affectionHearts = 0;
  if (affectionWeight > 0.15) {
    const hSeeds = [
      { bx: -0.84, y0: 0.14, span: 0.84, speed: 0.26, phase: 0.18, scale: 0.068 },
      { bx: 0.84, y0: 0.2, span: 0.88, speed: 0.29, phase: 0.62, scale: 0.07 },
      { bx: 0.0, y0: -0.58, span: 0.56, speed: 0.23, phase: 0.4, scale: 0.06 },
    ];
    for (let i = 0; i < hSeeds.length; i++) {
      const hs = hSeeds[i];
      const cycle = (t * hs.speed + hs.phase) % 1;
      const hy = hs.y0 - cycle * hs.span;
      const hx = hs.bx + Math.sin(cycle * Math.PI * 2 + i * 1.5) * 0.05;
      const fade = smoothstep(0.0, 0.16, cycle) * smoothstep(1.0, 0.72, cycle);
      const dx = (x - hx) / hs.scale;
      const dy = -(y - hy) / hs.scale;
      const hEq = Math.pow(dx * dx + dy * dy - 1, 3) - dx * dx * dy * dy * dy;
      if (hEq < 0.42) {
        affectionHearts = Math.max(
          affectionHearts,
          smoothstep(0.42, -0.32, hEq) * fade * affectionWeight * 1.15,
        );
      }
    }
  }

  // Melancholy: Shimmering silver-blue stardust teardrops sliding softly beneath Vesper's owl eyes
  let melancholyTears = 0;
  let melancholyTearGlint = 0;
  if (melancholyWeight > 0.15) {
    const tearAnchors = [
      { bx: -0.42, y0: 0.04, span: 0.34, speed: 0.3, phase: 0.15 },
      { bx: 0.42, y0: 0.04, span: 0.34, speed: 0.3, phase: 0.64 },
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

  // Overheating: Rising wavy heat-shimmer fumes + dripping cyan-blue sweat drops!
  let heatShimmer = 0;
  let sweatDrops = 0;
  let sweatTail = 0;
  let sweatGlint = 0;
  if (overheatWeight > 0.1) {
    if (y < -0.58 && y > -1.06 && Math.abs(x) < 0.7) {
      const cols = [-0.42, 0.0, 0.42];
      for (let i = 0; i < cols.length; i++) {
        const waveX = cols[i] + Math.sin(y * 17 + t * 5.0 + i * 2.1) * 0.04;
        const envY = smoothstep(-1.05, -0.88, y) * smoothstep(-0.58, -0.7, y);
        const plume = Math.exp(-Math.pow((x - waveX) / 0.025, 2)) * envY;
        heatShimmer = Math.max(heatShimmer, plume * overheatWeight * 0.78);
      }
    }

    const droplets = [
      { baseX: -0.56, startY: -0.44, travelY: 0.22, speed: 0.54, phase: 0.12, scale: 1.32 },
      { baseX: 0.58, startY: -0.34, travelY: 0.24, speed: 0.6, phase: 0.58, scale: 1.28 },
      { baseX: -0.66, startY: 0.06, travelY: 0.2, speed: 0.52, phase: 0.36, scale: 1.12 },
      { baseX: 0.66, startY: 0.1, travelY: 0.2, speed: 0.56, phase: 0.82, scale: 1.1 },
    ];
    for (let i = 0; i < droplets.length; i++) {
      const d = droplets[i];
      const cycle = (t * d.speed + d.phase) % 1;
      const lifeEnv = smoothstep(0.0, 0.1, cycle) * smoothstep(1.0, 0.85, cycle);
      const dropY = d.startY + cycle * cycle * d.travelY;
      const dx = (x - d.baseX) / d.scale;
      const dy = (y - dropY) / d.scale;

      if (Math.abs(dx) < 0.14 && dy > -0.17 && dy < 0.1) {
        const bulbDist = Math.sqrt(Math.pow(dx / 0.06, 2) + Math.pow(dy / 0.062, 2));
        const bulb = Math.exp(-bulbDist * bulbDist * 1.35) * lifeEnv * overheatWeight;
        let tail = 0;
        if (dy < 0 && dy > -0.15) {
          const tp = clamp(-dy / 0.14, 0, 1);
          tail = Math.exp(-Math.pow(dx / lerp(0.046, 0.01, tp), 2)) * (1 - tp * 0.3) * lifeEnv * overheatWeight;
        }
        const dropVal = Math.max(bulb * 1.4, tail * 1.2);
        if (dropVal > sweatDrops) {
          sweatDrops = dropVal;
          sweatTail = tail > bulb ? tail : 0;
        }
        const gDist = Math.sqrt(Math.pow(dx + 0.02, 2) + Math.pow(dy + 0.016, 2));
        sweatGlint = Math.max(sweatGlint, Math.exp(-Math.pow(gDist / 0.024, 2)) * lifeEnv * overheatWeight);
      }
    }
  }

  // Acoustic Hoot-Wave Arcs shimmering gracefully outside Vesper's wings/cheeks when Talking!
  let hootWaveArcs = 0;
  if (talkBlend > 0.02 && speech.level > 0.05) {
    if (absX > 0.82 && absX < 1.38 && Math.abs(y - 0.04) < 0.56) {
      const waveDist = Math.sqrt(Math.pow(absX - 0.74, 2) + Math.pow((y - 0.04) * 1.2, 2));
      const angleMask = smoothstep(0.56, 0.16, Math.abs(y - 0.04));
      const freq = lerp(15, 24, excitedWeight * 0.5 + overheatWeight * 0.5);
      const traveling = Math.pow(
        Math.max(0, Math.sin(waveDist * freq - speech.cadencePhase * 1.6)),
        3.2,
      );
      const env = Math.exp(-Math.pow((waveDist - 0.32) / 0.24, 2));
      hootWaveArcs = traveling * env * angleMask * speech.level * talkBlend * 0.94;
    }
  }

  // 8) Combine Luminance & Celestial Owl Color Blending
  const structuralEnergy =
    nebulaDustCloud +
    headMask * (0.14 + 0.07 * Math.max(0, fNoise + 0.3)) +
    headOutline * (0.68 + communePulse * 0.16) +
    bodyFeathers +
    bodyOutline +
    chestScallops * (1 + affectionWeight * 0.35) +
    earTufts * (1 + communePulse * 0.22) +
    facialDiscInterior +
    facialDiscRim * (0.94 + affectionWeight * 0.2) +
    browCrest * 0.85 +
    eyeIrisGlow * 1.2 +
    eyeRim * 0.88 +
    sleepLidLine * 1.05 +
    happyOwlEyeLine * 1.18 +
    beakGlow * (1.15 + communePulse * 0.25) +
    beakMouthInterior * 0.85 +
    cheekGlow +
    constellationNodes +
    excitedSparkles +
    wonderConstellation +
    affectionHearts +
    melancholyTears * 1.2 +
    melancholyTearGlint * 0.85 +
    heatShimmer +
    sweatDrops * 1.22 +
    sweatGlint * 0.88 +
    hootWaveArcs +
    eyeCatchlight +
    rippleBoost;

  const shimmer =
    1 + Math.sin(t * (3.2 + params.sparkleRate * 5.8) + cellSeed * 6.283) * params.sparkleRate * 0.12;
  const finalIntensity = Math.max(0, (structuralEnergy - insidePupilVoid * 0.95) * params.luminance * shimmer);

  // Base deep cosmic sapphire & cerulean plumage
  let color = lerpRGB(plumeDeep, plumeBlue, clamp(headOutline + bodyOutline + chestScallops * 1.8 + 0.25, 0, 1));

  // Blend surrounding swirling orange-and-blue nebular dust
  if (nebulaDustCloud > 0.04) {
    const dustCol = lerpRGB(
      lerpRGB(plumeDeep, plumeBlue, 0.5),
      lerpRGB(deepGold, accentGold, 0.55),
      dustGoldMix,
    );
    color = lerpRGB(color, dustCol, clamp(nebulaDustCloud * 2.1 * (1 - headMask * 0.65), 0, 0.82));
  }

  // Luminous golden-amber accents on the heart-shaped facial disc, brow crest, and feather tuft tips!
  if (facialDiscRim > 0.12 || browCrest > 0.14) {
    const discCol = lerpRGB(accentGold, VESPER_PLUME_CYAN, sleepWeight * 0.35 + wonderWeight * 0.28);
    color = lerpRGB(color, discCol, clamp(facialDiscRim * 0.92 + browCrest * 0.85, 0, 0.92));
  }
  if (earTufts > 0.12) {
    const tuftCol = lerpRGB(plumeBlue, lerpRGB(accentGold, VESPER_PLUME_CYAN, communePulse * 0.55), clamp(tuftTipGlow * 1.3 + excitedWeight * 0.25 + wonderWeight * 0.35, 0, 1));
    color = lerpRGB(color, tuftCol, clamp(earTufts * 0.95, 0, 0.96));
  }
  if (chestScallops > 0.12) {
    const scallopCol = lerpRGB(VESPER_PLUME_CYAN, accentGold, 0.32 + affectionWeight * 0.45 + 0.25 * Math.sin(x * 5 + y * 4));
    color = lerpRGB(color, scallopCol, clamp(chestScallops * 1.4, 0, 0.82));
  }
  if (cheekGlow > 0.08) {
    const cheekCol = lerpRGB(lerpRGB(deepGold, accentGold, 0.72), { r: 255, g: 132, b: 168 }, affectionWeight * 0.75);
    color = lerpRGB(color, cheekCol, clamp(cheekGlow * 1.6, 0, 0.9));
  }
  // Luminous golden-amber owl irises (shifting turquoise-gold in Excited/Wonder, cozy gold on happy smile-eyes)
  if (eyeIrisGlow > 0.12 || sleepLidLine > 0.15 || happyOwlEyeLine > 0.15) {
    const owlEyeCol = lerpRGB(
      lerpRGB(accentGold, VESPER_PLUME_CYAN, excitedWeight * 0.32 + wonderWeight * 0.4 + sleepWeight * 0.55),
      VESPER_STAR_WHITE,
      happyOwlEyeLine > 0.15 ? 0.32 : 0.16,
    );
    color = lerpRGB(color, owlEyeCol, clamp(eyeIrisGlow + sleepLidLine + happyOwlEyeLine, 0, 0.96));
  }
  if (beakGlow > 0.12) {
    const beakCol = lerpRGB(VESPER_GOLD_BRIGHT, VESPER_STAR_WHITE, beakTipCore * 0.45 + communePulse * 0.25);
    color = lerpRGB(color, beakCol, clamp(beakGlow, 0, 0.98));
  }
  if (beakMouthInterior > 0.12) {
    const vocalCol = lerpRGB(VESPER_HOT_CORAL, VESPER_PLUME_CYAN, speech.level * 0.65 * (1 - overheatWeight * 0.6) + wonderWeight * 0.5);
    color = lerpRGB(color, vocalCol, clamp(beakMouthInterior, 0, 0.94));
  }
  if (constellationNodes > 0.12 || excitedSparkles > 0.12 || wonderConstellation > 0.12) {
    const starTint = wonderConstellation > excitedSparkles ? VESPER_PLUME_CYAN : VESPER_GOLD_BRIGHT;
    color = lerpRGB(color, lerpRGB(starTint, VESPER_STAR_WHITE, 0.58), clamp(constellationNodes + excitedSparkles + wonderConstellation, 0, 0.98));
  }
  if (affectionHearts > 0.14) {
    color = lerpRGB(color, { r: 255, g: 136, b: 170 }, clamp(affectionHearts * 1.1, 0, 0.98));
  }
  if (melancholyTears > 0.12) {
    const tearCol = lerpRGB({ r: 142, g: 214, b: 255 }, VESPER_STAR_WHITE, clamp(melancholyTearGlint * 1.15, 0, 0.9));
    color = lerpRGB(color, tearCol, clamp(melancholyTears * 1.25, 0, 0.98));
  }
  if (hootWaveArcs > 0.12) {
    const arcCol = lerpRGB(VESPER_PLUME_CYAN, accentGold, 0.45 + overheatWeight * 0.4);
    color = lerpRGB(color, arcCol, clamp(hootWaveArcs * 1.2, 0, 0.92));
  }
  if (heatShimmer > 0.12) {
    color = lerpRGB(color, lerpRGB(VESPER_GOLD_BRIGHT, VESPER_HOT_CORAL, 0.55), clamp(heatShimmer * 1.1, 0, 0.95));
  }
  if (sweatDrops > 0.12) {
    const sweatCyan: RGB = { r: 64, g: 226, b: 255 };
    const dropCol = lerpRGB(sweatCyan, VESPER_STAR_WHITE, clamp(sweatGlint * 1.1, 0, 0.88));
    color = lerpRGB(color, dropCol, clamp(sweatDrops * 1.3, 0, 0.98));
  }
  if (eyeCatchlight > 0.28) {
    color = lerpRGB(color, VESPER_STAR_WHITE, clamp(eyeCatchlight, 0, 1));
  }

  let forceChar: string | undefined;
  if (sweatGlint > 0.55 || melancholyTearGlint > 0.52) {
    forceChar = '*';
  } else if (sweatTail > 0.42) {
    forceChar = '|';
  } else if (sweatDrops > 0.52 || melancholyTears > 0.55) {
    forceChar = melancholyTears > sweatDrops ? 'o' : '0';
  } else if (happyOwlEyeLine > 0.62) {
    forceChar = Math.abs(eyeNormX) < 0.32 ? '^' : eyeNormX < 0 ? '/' : '\\';
  } else if (affectionHearts > 0.58) {
    forceChar = affectionHearts > 0.86 ? '*' : '+';
  } else if (eyeCatchlight > 0.72) {
    forceChar = excitedWeight > 0.4 || wonderWeight > 0.4 ? '+' : '@';
  } else if (eyeCatchlight > 0.38) {
    forceChar = '*';
  } else if (beakTipCore > 0.58 && beakOpen < 0.03) {
    forceChar = 'V';
  } else if (beakMouthInterior > 0.52) {
    forceChar = speech.syllable > 0.55 ? 'O' : 'o';
  } else if (excitedSparkles > 0.55 || constellationNodes > 0.65 || wonderConstellation > 0.52) {
    forceChar = '+';
  } else if (hootWaveArcs > 0.45) {
    forceChar = x < 0 ? '(' : ')';
  } else if (heatShimmer > 0.42) {
    forceChar = '~';
  } else if (chestScallops > 0.38 && bodyFeathers > 0.12) {
    forceChar = '^';
  }

  return {
    intensity: finalIntensity,
    color,
    forceChar,
  };
}
