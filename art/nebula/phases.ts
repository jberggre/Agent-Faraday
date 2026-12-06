import type {
  DensityConfig,
  DensityPreset,
  NebulaPhase,
  PersonaId,
  PersonaMeta,
  PhaseMeta,
  PhasePalette,
  PhaseParameters,
  RGB,
  SpeechEnvelope,
} from './types';

export const PHASE_ORDER: NebulaPhase[] = [
  'idle',
  'thinking',
  'wonder',
  'affection',
  'excited',
  'melancholy',
  'overheating',
  'sleeping',
];

export const PERSONA_ORDER: PersonaId[] = ['nebula', 'sparky', 'vesper'];

export const PERSONA_META: Record<PersonaId, PersonaMeta> = {
  nebula: {
    id: 'nebula',
    label: 'Nebula',
    displayTitle: 'Helix',
  },
  sparky: {
    id: 'sparky',
    label: 'Sparky',
    displayTitle: 'Sparky',
  },
  vesper: {
    id: 'vesper',
    label: 'Vesper',
    displayTitle: 'Vesper',
  },
};

export const AUTO_PHASE_DURATION_SECONDS = 11;

export const PHASE_META: Record<NebulaPhase, PhaseMeta> = {
  idle: {
    id: 'idle',
    label: 'Idle',
    subtitle: 'Quiet waking stillness',
    sparkySubtitle: 'Awake and at ease',
    vesperSubtitle: 'Quiet starlight perch',
    glyphRamp: ' .·:;-=+*#O@',
    accentHex: '#F59E0B',
    shortcut: '1',
  },
  thinking: {
    id: 'thinking',
    label: 'Thinking',
    subtitle: 'Contemplative orbital resonance',
    sparkySubtitle: 'Curious electric pondering',
    vesperSubtitle: 'Wise nocturnal pondering',
    glyphRamp: ' .·:;~-=+*#%@',
    accentHex: '#38BDF8',
    shortcut: '2',
  },
  wonder: {
    id: 'wonder',
    label: 'Wonder',
    subtitle: 'Wide-eyed cosmic awe',
    sparkySubtitle: 'Starstruck & full of awe',
    vesperSubtitle: 'Gazing upon distant constellations',
    glyphRamp: ' .·:+*oO#@',
    accentHex: '#67E8F9',
    shortcut: '3',
  },
  affection: {
    id: 'affection',
    label: 'Affection',
    subtitle: 'Warm luminous devotion',
    sparkySubtitle: 'Glowing with heartfelt warmth',
    vesperSubtitle: 'Cozy feathered tenderness',
    glyphRamp: ' .·:~=+*oO@',
    accentHex: '#FB7185',
    shortcut: '4',
  },
  excited: {
    id: 'excited',
    label: 'Excited',
    subtitle: 'Radiant starburst cascade',
    sparkySubtitle: 'High-voltage joyful spark',
    vesperSubtitle: 'Starlit ruffled delight',
    glyphRamp: ' .·:+*x%&$#@',
    accentHex: '#2DD4BF',
    shortcut: '5',
  },
  melancholy: {
    id: 'melancholy',
    label: 'Melancholy',
    subtitle: 'Wistful stardust longing',
    sparkySubtitle: 'Tender & softly homesick',
    vesperSubtitle: 'Quiet rain beneath pale moons',
    glyphRamp: ' .,:;-~=+oO@',
    accentHex: '#818CF8',
    shortcut: '6',
  },
  overheating: {
    id: 'overheating',
    label: 'Overheating',
    subtitle: 'Running hot & radiating steam',
    sparkySubtitle: 'Flustered & sweating in the heat',
    vesperSubtitle: 'Ruffled & panting in the heat',
    glyphRamp: ' .·:~=-+*oO#@',
    accentHex: '#F97316',
    shortcut: '7',
  },
  sleeping: {
    id: 'sleeping',
    label: 'Sleeping',
    subtitle: 'Quiet cosmic slumber',
    sparkySubtitle: 'Low-power standby dream',
    vesperSubtitle: 'Tucked in feathered slumber',
    glyphRamp: ' .,-·:~=*+oO@',
    accentHex: '#A78BFA',
    shortcut: '8',
  },
};

export const PHASE_PARAMS: Record<NebulaPhase, PhaseParameters> = {
  idle: {
    eyelidOpenness: 0.84,
    browFurrow: 0.0,
    pupilRadius: 0.17,
    swirlSpeed: 0.065,
    swirlTwist: 0.18,
    turbulence: 0.16,
    breathRate: 0.6,
    breathAmp: 0.016,
    ringResonance: 0.0,
    flareIntensity: 0.04,
    sparkleRate: 0.16,
    tremor: 0.0,
    luminance: 0.98,
    gazeWanderAmp: 0.038,
    gazeWanderSpeed: 0.26,
    smileCurve: 0.12,
    mouthOpenness: 0.03,
    cheekGlow: 0.12,
    idleCalm: 1.0,
    wonderWeight: 0.0,
    affectionWeight: 0.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 4, g: 6, b: 14 },
      outerNebula: { r: 28, g: 88, b: 210 },
      midSwirl: { r: 248, g: 138, b: 42 },
      iris: { r: 64, g: 184, b: 252 },
      core: { r: 255, g: 242, b: 214 },
      catchlight: { r: 255, g: 252, b: 245 },
      lidTint: { r: 22, g: 52, b: 118 },
    },
  },
  thinking: {
    eyelidOpenness: 0.66,
    browFurrow: 0.1,
    pupilRadius: 0.155,
    swirlSpeed: 0.4,
    swirlTwist: 1.75,
    turbulence: 0.24,
    breathRate: 0.88,
    breathAmp: 0.025,
    ringResonance: 1.0,
    flareIntensity: 0.22,
    sparkleRate: 0.34,
    tremor: 0.0,
    luminance: 0.98,
    gazeWanderAmp: 0.13,
    gazeWanderSpeed: 0.58,
    smileCurve: -0.06,
    mouthOpenness: 0.04,
    cheekGlow: 0.22,
    idleCalm: 0.0,
    wonderWeight: 0.0,
    affectionWeight: 0.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 5, g: 7, b: 15 },
      outerNebula: { r: 36, g: 108, b: 228 },
      midSwirl: { r: 246, g: 132, b: 38 },
      iris: { r: 82, g: 204, b: 255 },
      core: { r: 255, g: 196, b: 96 },
      catchlight: { r: 255, g: 250, b: 240 },
      lidTint: { r: 30, g: 60, b: 124 },
    },
  },
  wonder: {
    eyelidOpenness: 1.0,
    browFurrow: -0.22,
    pupilRadius: 0.25,
    swirlSpeed: 0.24,
    swirlTwist: 1.15,
    turbulence: 0.26,
    breathRate: 0.72,
    breathAmp: 0.032,
    ringResonance: 0.32,
    flareIntensity: 0.38,
    sparkleRate: 0.88,
    tremor: 0.0,
    luminance: 1.1,
    gazeWanderAmp: 0.12,
    gazeWanderSpeed: 0.42,
    smileCurve: 0.24,
    mouthOpenness: 0.44,
    cheekGlow: 0.38,
    idleCalm: 0.0,
    wonderWeight: 1.0,
    affectionWeight: 0.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 4, g: 7, b: 16 },
      outerNebula: { r: 42, g: 104, b: 234 },
      midSwirl: { r: 102, g: 224, b: 244 },
      iris: { r: 152, g: 242, b: 255 },
      core: { r: 255, g: 246, b: 214 },
      catchlight: { r: 255, g: 255, b: 255 },
      lidTint: { r: 34, g: 72, b: 148 },
    },
  },
  affection: {
    eyelidOpenness: 0.72,
    browFurrow: -0.14,
    pupilRadius: 0.22,
    swirlSpeed: 0.22,
    swirlTwist: 0.82,
    turbulence: 0.2,
    breathRate: 0.92,
    breathAmp: 0.036,
    ringResonance: 0.18,
    flareIntensity: 0.28,
    sparkleRate: 0.62,
    tremor: 0.0,
    luminance: 1.06,
    gazeWanderAmp: 0.06,
    gazeWanderSpeed: 0.38,
    smileCurve: 0.84,
    mouthOpenness: 0.16,
    cheekGlow: 1.0,
    idleCalm: 0.0,
    wonderWeight: 0.0,
    affectionWeight: 1.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 8, g: 5, b: 13 },
      outerNebula: { r: 146, g: 68, b: 176 },
      midSwirl: { r: 252, g: 132, b: 148 },
      iris: { r: 255, g: 196, b: 132 },
      core: { r: 255, g: 244, b: 228 },
      catchlight: { r: 255, g: 252, b: 248 },
      lidTint: { r: 92, g: 42, b: 108 },
    },
  },
  excited: {
    eyelidOpenness: 1.0,
    browFurrow: -0.26,
    pupilRadius: 0.255,
    swirlSpeed: 1.08,
    swirlTwist: 2.35,
    turbulence: 0.52,
    breathRate: 2.45,
    breathAmp: 0.048,
    ringResonance: 0.25,
    flareIntensity: 1.0,
    sparkleRate: 1.0,
    tremor: 0.03,
    luminance: 1.14,
    gazeWanderAmp: 0.14,
    gazeWanderSpeed: 1.85,
    smileCurve: 1.08,
    mouthOpenness: 0.68,
    cheekGlow: 1.0,
    idleCalm: 0.0,
    wonderWeight: 0.0,
    affectionWeight: 0.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 6, g: 7, b: 15 },
      outerNebula: { r: 240, g: 68, b: 112 },
      midSwirl: { r: 252, g: 178, b: 44 },
      iris: { r: 42, g: 232, b: 210 },
      core: { r: 255, g: 250, b: 218 },
      catchlight: { r: 255, g: 255, b: 252 },
      lidTint: { r: 114, g: 40, b: 78 },
    },
  },
  melancholy: {
    eyelidOpenness: 0.58,
    browFurrow: 0.04,
    pupilRadius: 0.195,
    swirlSpeed: 0.1,
    swirlTwist: 0.58,
    turbulence: 0.15,
    breathRate: 0.52,
    breathAmp: 0.03,
    ringResonance: 0.12,
    flareIntensity: 0.08,
    sparkleRate: 0.28,
    tremor: 0.0,
    luminance: 0.86,
    gazeWanderAmp: 0.045,
    gazeWanderSpeed: 0.24,
    smileCurve: -0.44,
    mouthOpenness: 0.06,
    cheekGlow: 0.14,
    idleCalm: 0.0,
    wonderWeight: 0.0,
    affectionWeight: 0.0,
    melancholyWeight: 1.0,
    palette: {
      bg: { r: 4, g: 6, b: 14 },
      outerNebula: { r: 44, g: 72, b: 162 },
      midSwirl: { r: 102, g: 138, b: 214 },
      iris: { r: 154, g: 204, b: 248 },
      core: { r: 226, g: 240, b: 255 },
      catchlight: { r: 236, g: 246, b: 255 },
      lidTint: { r: 28, g: 46, b: 102 },
    },
  },
  overheating: {
    eyelidOpenness: 0.76,
    browFurrow: 0.82,
    pupilRadius: 0.175,
    swirlSpeed: 0.56,
    swirlTwist: 1.45,
    turbulence: 0.46,
    breathRate: 2.35,
    breathAmp: 0.044,
    ringResonance: 0.24,
    flareIntensity: 0.42,
    sparkleRate: 0.52,
    tremor: 0.06,
    luminance: 1.04,
    gazeWanderAmp: 0.06,
    gazeWanderSpeed: 0.95,
    smileCurve: -0.42,
    mouthOpenness: 0.46,
    cheekGlow: 0.92,
    idleCalm: 0.0,
    wonderWeight: 0.0,
    affectionWeight: 0.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 10, g: 6, b: 12 },
      outerNebula: { r: 214, g: 78, b: 86 },
      midSwirl: { r: 255, g: 138, b: 48 },
      iris: { r: 255, g: 204, b: 96 },
      core: { r: 255, g: 248, b: 228 },
      catchlight: { r: 255, g: 252, b: 242 },
      lidTint: { r: 108, g: 46, b: 64 },
    },
  },
  sleeping: {
    eyelidOpenness: 0.15,
    browFurrow: -0.02,
    pupilRadius: 0.21,
    swirlSpeed: 0.12,
    swirlTwist: 0.95,
    turbulence: 0.11,
    breathRate: 0.48,
    breathAmp: 0.055,
    ringResonance: 0.16,
    flareIntensity: 0.06,
    sparkleRate: 0.12,
    tremor: 0.0,
    luminance: 0.72,
    gazeWanderAmp: 0.025,
    gazeWanderSpeed: 0.22,
    smileCurve: 0.32,
    mouthOpenness: 0.14,
    cheekGlow: 0.22,
    idleCalm: 0.0,
    wonderWeight: 0.0,
    affectionWeight: 0.0,
    melancholyWeight: 0.0,
    palette: {
      bg: { r: 4, g: 5, b: 11 },
      outerNebula: { r: 64, g: 48, b: 114 },
      midSwirl: { r: 106, g: 116, b: 192 },
      iris: { r: 182, g: 172, b: 248 },
      core: { r: 228, g: 235, b: 255 },
      catchlight: { r: 218, g: 228, b: 252 },
      lidTint: { r: 36, g: 30, b: 68 },
    },
  },
};

export const DENSITY_CONFIGS: Record<DensityPreset, DensityConfig> = {
  fine: {
    id: 'fine',
    label: 'Fine',
    fontSizeDesktop: 11,
    fontSizeMobile: 9,
    charWidthRatio: 0.62,
    lineHeightRatio: 1.06,
  },
  medium: {
    id: 'medium',
    label: 'Medium',
    fontSizeDesktop: 14,
    fontSizeMobile: 11,
    charWidthRatio: 0.62,
    lineHeightRatio: 1.08,
  },
  bold: {
    id: 'bold',
    label: 'Bold',
    fontSizeDesktop: 18,
    fontSizeMobile: 14,
    charWidthRatio: 0.62,
    lineHeightRatio: 1.1,
  },
};

export const DENSITY_ORDER: DensityPreset[] = ['fine', 'medium', 'bold'];

export function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

export function clamp(v: number, min: number, max: number): number {
  return v < min ? min : v > max ? max : v;
}

export function smoothstep(edge0: number, edge1: number, x: number): number {
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

export function lerpRGB(a: RGB, b: RGB, t: number): RGB {
  return {
    r: lerp(a.r, b.r, t),
    g: lerp(a.g, b.g, t),
    b: lerp(a.b, b.b, t),
  };
}

export function clonePhaseParams(p: PhaseParameters): PhaseParameters {
  return {
    ...p,
    palette: {
      bg: { ...p.palette.bg },
      outerNebula: { ...p.palette.outerNebula },
      midSwirl: { ...p.palette.midSwirl },
      iris: { ...p.palette.iris },
      core: { ...p.palette.core },
      catchlight: { ...p.palette.catchlight },
      lidTint: { ...p.palette.lidTint },
    },
  };
}

function lerpPalette(a: PhasePalette, b: PhasePalette, t: number): PhasePalette {
  return {
    bg: lerpRGB(a.bg, b.bg, t),
    outerNebula: lerpRGB(a.outerNebula, b.outerNebula, t),
    midSwirl: lerpRGB(a.midSwirl, b.midSwirl, t),
    iris: lerpRGB(a.iris, b.iris, t),
    core: lerpRGB(a.core, b.core, t),
    catchlight: lerpRGB(a.catchlight, b.catchlight, t),
    lidTint: lerpRGB(a.lidTint, b.lidTint, t),
  };
}

export function lerpPhaseParams(
  current: PhaseParameters,
  target: PhaseParameters,
  alpha: number,
): PhaseParameters {
  const t = clamp(alpha, 0, 1);
  return {
    eyelidOpenness: lerp(current.eyelidOpenness, target.eyelidOpenness, t),
    browFurrow: lerp(current.browFurrow, target.browFurrow, t),
    pupilRadius: lerp(current.pupilRadius, target.pupilRadius, t),
    swirlSpeed: lerp(current.swirlSpeed, target.swirlSpeed, t),
    swirlTwist: lerp(current.swirlTwist, target.swirlTwist, t),
    turbulence: lerp(current.turbulence, target.turbulence, t),
    breathRate: lerp(current.breathRate, target.breathRate, t),
    breathAmp: lerp(current.breathAmp, target.breathAmp, t),
    ringResonance: lerp(current.ringResonance, target.ringResonance, t),
    flareIntensity: lerp(current.flareIntensity, target.flareIntensity, t),
    sparkleRate: lerp(current.sparkleRate, target.sparkleRate, t),
    tremor: lerp(current.tremor, target.tremor, t),
    luminance: lerp(current.luminance, target.luminance, t),
    gazeWanderAmp: lerp(current.gazeWanderAmp, target.gazeWanderAmp, t),
    gazeWanderSpeed: lerp(current.gazeWanderSpeed, target.gazeWanderSpeed, t),
    smileCurve: lerp(current.smileCurve, target.smileCurve, t),
    mouthOpenness: lerp(current.mouthOpenness, target.mouthOpenness, t),
    cheekGlow: lerp(current.cheekGlow, target.cheekGlow, t),
    idleCalm: lerp(current.idleCalm, target.idleCalm, t),
    wonderWeight: lerp(current.wonderWeight, target.wonderWeight, t),
    affectionWeight: lerp(current.affectionWeight, target.affectionWeight, t),
    melancholyWeight: lerp(current.melancholyWeight, target.melancholyWeight, t),
    palette: lerpPalette(current.palette, target.palette, t),
  };
}

export interface AutoPhaseResult {
  phase: NebulaPhase;
  phaseIndex: number;
  progress: number; // 0..1 within current phase
}

export function getAutoPhaseAtTime(
  elapsedSeconds: number,
  durationPerPhase: number = AUTO_PHASE_DURATION_SECONDS,
): AutoPhaseResult {
  const safeDuration = Math.max(1, durationPerPhase);
  const totalDuration = safeDuration * PHASE_ORDER.length;
  const wrapped = ((elapsedSeconds % totalDuration) + totalDuration) % totalDuration;
  const phaseIndex = Math.floor(wrapped / safeDuration) % PHASE_ORDER.length;
  const progress = (wrapped - phaseIndex * safeDuration) / safeDuration;
  return {
    phase: PHASE_ORDER[phaseIndex],
    phaseIndex,
    progress,
  };
}

export function computeBlinkFactor(time: number, phase: NebulaPhase): number {
  if (phase === 'sleeping') {
    const wave = Math.sin(time * 0.55) * Math.sin(time * 0.23 + 1.1);
    return wave > 0.86 ? ((wave - 0.86) / 0.14) * 0.42 : 0;
  }

  const period =
    phase === 'idle'
      ? 5.8
      : phase === 'wonder'
        ? 7.4
        : phase === 'affection'
          ? 5.2
          : phase === 'melancholy'
            ? 6.8
            : phase === 'excited'
              ? 3.8
              : phase === 'overheating'
                ? 6.4
                : 4.9;
  const blinkDuration =
    phase === 'idle'
      ? 0.3
      : phase === 'melancholy'
        ? 0.42
        : phase === 'affection'
          ? 0.34
          : phase === 'excited'
            ? 0.2
            : phase === 'overheating'
              ? 0.16
              : 0.26;

  const cycleIndex = Math.floor(time / period);
  const jitter = Math.sin(cycleIndex * 12.9898) * 0.45;
  const localT = time - cycleIndex * period - period * 0.55 - jitter;

  if (localT < 0 || localT > blinkDuration) {
    return 0;
  }
  const u = localT / blinkDuration;
  return Math.sin(u * Math.PI) ** 1.6;
}

export function computeAutonomousGaze(
  time: number,
  params: PhaseParameters,
  phase: NebulaPhase,
): { x: number; y: number } {
  const w = params.gazeWanderSpeed;
  const amp = params.gazeWanderAmp;

  if (phase === 'idle') {
    // Calm, steady forward resting gaze with very slow gentle drift
    return {
      x: Math.sin(time * w * 0.5) * amp * 0.65,
      y: Math.cos(time * w * 0.37) * amp * 0.35,
    };
  }

  if (phase === 'thinking') {
    const saccade = Math.tanh(Math.sin(time * w * 0.62) * 2.1);
    const x = saccade * amp + Math.sin(time * w * 1.3) * amp * 0.25;
    const y = -0.03 + Math.cos(time * w * 0.47 + 0.8) * amp * 0.55;
    return { x, y };
  }

  if (phase === 'wonder') {
    // Slow, spellbound stargazing arc drifting softly upward across the heavens
    return {
      x: Math.sin(time * w * 0.58) * amp * 0.95,
      y: -0.048 + Math.sin(time * w * 0.36 + 0.6) * amp * 0.32,
    };
  }

  if (phase === 'affection') {
    // Warm, attentive forward gaze with a gentle adoring sway
    return {
      x: Math.sin(time * w * 0.6) * amp * 0.5,
      y: 0.008 + Math.cos(time * w * 0.45) * amp * 0.25,
    };
  }

  if (phase === 'melancholy') {
    // Tender downcast gaze slowly drifting low
    return {
      x: Math.sin(time * w * 0.45) * amp * 0.72,
      y: 0.068 + Math.sin(time * w * 0.3 + 1.1) * amp * 0.22,
    };
  }

  if (phase === 'excited') {
    const x = Math.sin(time * w * 0.85) * amp;
    const y = Math.sin(time * w * 1.7) * amp * 0.48;
    return { x, y };
  }

  if (phase === 'overheating') {
    const x = Math.sin(time * w * 2.4) * amp * 0.45;
    const y = Math.cos(time * w * 1.9) * amp * 0.25;
    return { x, y };
  }

  return {
    x: Math.sin(time * w * 0.7) * amp,
    y: Math.cos(time * w * 0.5) * amp * 0.5,
  };
}

export const SILENT_SPEECH: SpeechEnvelope = {
  level: 0,
  syllable: 0,
  vowelWidth: 0,
  cadencePhase: 0,
};

/**
 * Generates an expressive, mood-specific synthetic speech envelope (syllable bursts,
 * natural phrase pauses, vowel width variation, and acoustic wave cadence).
 */
export function computeSpeechEnvelope(
  time: number,
  phase: NebulaPhase,
  talkBlend: number,
): SpeechEnvelope {
  const blend = clamp(talkBlend, 0, 1);
  if (blend <= 0.001) {
    return SILENT_SPEECH;
  }

  let syllableRate = 7.2;
  let phraseRate = 1.65;
  let intensityScale = 0.78;
  let pauseDuty = 0.25; // higher = longer thoughtful pauses

  if (phase === 'idle') {
    // Easygoing conversational cadence
    syllableRate = 6.8;
    phraseRate = 1.45;
    intensityScale = 0.72;
    pauseDuty = 0.22;
  } else if (phase === 'thinking') {
    // Measured, deliberate cadence with reflective pauses
    syllableRate = 5.4;
    phraseRate = 1.15;
    intensityScale = 0.68;
    pauseDuty = 0.34;
  } else if (phase === 'wonder') {
    // Breathless, soft, awestruck cadence ("oh... look at that...")
    syllableRate = 4.9;
    phraseRate = 1.05;
    intensityScale = 0.74;
    pauseDuty = 0.28;
  } else if (phase === 'affection') {
    // Warm, lyrical, comforting gentle cadence
    syllableRate = 5.8;
    phraseRate = 1.25;
    intensityScale = 0.76;
    pauseDuty = 0.2;
  } else if (phase === 'melancholy') {
    // Quiet, tender, hesitant wistful cadence with longer gentle breaths
    syllableRate = 3.9;
    phraseRate = 0.82;
    intensityScale = 0.54;
    pauseDuty = 0.42;
  } else if (phase === 'sleeping') {
    // Soft, drowsy sleep-talking murmurs with long restful silences
    syllableRate = 3.2;
    phraseRate = 0.65;
    intensityScale = 0.42;
    pauseDuty = 0.46;
  } else if (phase === 'excited') {
    // Rapid, energetic, bouncy enthusiastic chatter
    syllableRate = 10.6;
    phraseRate = 2.35;
    intensityScale = 1.0;
    pauseDuty = 0.1;
  } else if (phase === 'overheating') {
    // Fast, flustered panting / puffing cadence
    syllableRate = 11.4;
    phraseRate = 2.4;
    intensityScale = 0.94;
    pauseDuty = 0.16;
  }

  // Phrase envelope creates realistic bursts of speech followed by brief breaths
  const phraseWave =
    0.52 + 0.34 * Math.sin(time * phraseRate) + 0.24 * Math.cos(time * phraseRate * 0.57 + 1.4);
  const phraseGate = smoothstep(pauseDuty, pauseDuty + 0.24, phraseWave);

  // Multi-harmonic syllable articulation (avoids robotic sine-only flapping)
  const rawSyllable =
    0.5 +
    0.35 * Math.sin(time * syllableRate) +
    0.22 * Math.sin(time * syllableRate * 1.73 + 0.9) +
    0.14 * Math.cos(time * syllableRate * 2.41 - 0.5);
  const syllable = clamp(rawSyllable, 0, 1) * phraseGate;

  // Smooth vocal energy envelope
  const level = clamp((0.28 + 0.72 * syllable) * phraseGate * intensityScale * blend, 0, 1);

  // Vowel shape oscillation (-1 rounded "oh/oo" .. +1 wide "ah/ee")
  const vowelWidth =
    Math.sin(time * (syllableRate * 0.58) + Math.cos(time * 2.1)) * phraseGate * blend;

  return {
    level,
    syllable: syllable * blend,
    vowelWidth,
    cadencePhase: time * (2.6 + syllableRate * 0.32),
  };
}
