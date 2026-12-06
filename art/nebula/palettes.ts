import { clamp, clonePhaseParams, lerp, lerpRGB } from './phases';
import type {
  AvatarThemeColors,
  ColorPaletteId,
  ColorPalettePreset,
  CustomPaletteHex,
  NebulaPhase,
  PhaseParameters,
  RGB,
} from './types';

export const DEFAULT_PALETTE_ID: ColorPaletteId = 'classic';

export const CLASSIC_CUSTOM_HEX: CustomPaletteHex = {
  primary: '#1C58D2',
  secondary: '#F88A2A',
  core: '#40B8FC',
};

export const PALETTE_ORDER: Exclude<ColorPaletteId, 'custom'>[] = [
  'classic',
  'supernova',
  'deep-space',
  'aurora',
];

export const PALETTE_PRESETS: Record<Exclude<ColorPaletteId, 'custom'>, ColorPalettePreset> = {
  classic: {
    id: 'classic',
    label: 'Classic',
    description: 'Deep blue & fiery orange',
    colors: {
      primary: '#1C58D2',
      secondary: '#F88A2A',
      core: '#40B8FC',
    },
  },
  supernova: {
    id: 'supernova',
    label: 'Supernova',
    description: 'Warm reds & solar yellows',
    colors: {
      primary: '#D62839',
      secondary: '#FFC83D',
      core: '#FF7B29',
    },
  },
  'deep-space': {
    id: 'deep-space',
    label: 'Deep Space',
    description: 'Cosmic purples & cyans',
    colors: {
      primary: '#7C3AED',
      secondary: '#22D3EE',
      core: '#C084FC',
    },
  },
  aurora: {
    id: 'aurora',
    label: 'Aurora',
    description: 'Emerald teal & starlight violet',
    colors: {
      primary: '#0D9488',
      secondary: '#D946EF',
      core: '#5EEAD4',
    },
  },
};

export function hexToRgb(hex: string): RGB {
  const cleaned = hex.trim().replace(/^#/, '');
  if (/^[0-9a-fA-F]{6}$/.test(cleaned)) {
    return {
      r: Number.parseInt(cleaned.slice(0, 2), 16),
      g: Number.parseInt(cleaned.slice(2, 4), 16),
      b: Number.parseInt(cleaned.slice(4, 6), 16),
    };
  }
  if (/^[0-9a-fA-F]{3}$/.test(cleaned)) {
    return {
      r: Number.parseInt(cleaned[0] + cleaned[0], 16),
      g: Number.parseInt(cleaned[1] + cleaned[1], 16),
      b: Number.parseInt(cleaned[2] + cleaned[2], 16),
    };
  }
  return { r: 28, g: 88, b: 210 };
}

function scaleRgb(c: RGB, factor: number): RGB {
  return {
    r: clamp(Math.round(c.r * factor), 0, 255),
    g: clamp(Math.round(c.g * factor), 0, 255),
    b: clamp(Math.round(c.b * factor), 0, 255),
  };
}

function liftRgb(c: RGB, amount: number): RGB {
  return lerpRGB(c, { r: 255, g: 255, b: 255 }, clamp(amount, 0, 1));
}

function desaturateRgb(c: RGB, amount: number): RGB {
  const luma = c.r * 0.299 + c.g * 0.587 + c.b * 0.114;
  return lerpRGB(c, { r: luma, g: luma, b: luma }, clamp(amount, 0, 1));
}

export const CLASSIC_AVATAR_THEME: AvatarThemeColors = {
  primaryDeep: { r: 28, g: 112, b: 224 },
  primaryBright: { r: 78, g: 210, b: 255 },
  primaryIdle: { r: 68, g: 178, b: 248 },
  secondaryDeep: { r: 224, g: 102, b: 26 },
  secondaryBright: { r: 255, g: 176, b: 64 },
  secondaryIdle: { r: 244, g: 146, b: 54 },
  coreGlow: { r: 84, g: 222, b: 244 },
};

export function getActivePaletteHex(
  paletteId: ColorPaletteId,
  customHex: CustomPaletteHex,
): CustomPaletteHex {
  if (paletteId === 'custom') {
    return customHex;
  }
  return PALETTE_PRESETS[paletteId].colors;
}

/**
 * Resolves rich multi-tone avatar colors for Sparky, Vesper, and morph vortices
 * from the active palette. Classic returns the exact original deep-blue & orange tones.
 */
export function resolveAvatarTheme(
  paletteId: ColorPaletteId,
  customHex: CustomPaletteHex,
): AvatarThemeColors {
  if (paletteId === 'classic') {
    return {
      primaryDeep: { ...CLASSIC_AVATAR_THEME.primaryDeep },
      primaryBright: { ...CLASSIC_AVATAR_THEME.primaryBright },
      primaryIdle: { ...CLASSIC_AVATAR_THEME.primaryIdle },
      secondaryDeep: { ...CLASSIC_AVATAR_THEME.secondaryDeep },
      secondaryBright: { ...CLASSIC_AVATAR_THEME.secondaryBright },
      secondaryIdle: { ...CLASSIC_AVATAR_THEME.secondaryIdle },
      coreGlow: { ...CLASSIC_AVATAR_THEME.coreGlow },
    };
  }

  const hex = getActivePaletteHex(paletteId, customHex);
  const p = hexToRgb(hex.primary);
  const s = hexToRgb(hex.secondary);
  const c = hexToRgb(hex.core);

  return {
    primaryDeep: scaleRgb(p, 0.85),
    primaryBright: liftRgb(lerpRGB(p, c, 0.45), 0.16),
    primaryIdle: liftRgb(lerpRGB(p, c, 0.3), 0.08),
    secondaryDeep: scaleRgb(s, 0.78),
    secondaryBright: liftRgb(s, 0.18),
    secondaryIdle: liftRgb(s, 0.06),
    coreGlow: liftRgb(c, 0.2),
  };
}

export function lerpAvatarTheme(
  current: AvatarThemeColors,
  target: AvatarThemeColors,
  alpha: number,
): AvatarThemeColors {
  const t = clamp(alpha, 0, 1);
  return {
    primaryDeep: lerpRGB(current.primaryDeep, target.primaryDeep, t),
    primaryBright: lerpRGB(current.primaryBright, target.primaryBright, t),
    primaryIdle: lerpRGB(current.primaryIdle, target.primaryIdle, t),
    secondaryDeep: lerpRGB(current.secondaryDeep, target.secondaryDeep, t),
    secondaryBright: lerpRGB(current.secondaryBright, target.secondaryBright, t),
    secondaryIdle: lerpRGB(current.secondaryIdle, target.secondaryIdle, t),
    coreGlow: lerpRGB(current.coreGlow, target.coreGlow, t),
  };
}

/**
 * Applies the selected color palette onto a mood's PhaseParameters while preserving
 * each emotional phase's distinct mood shifts (calm Idle, bright Excited, muted Sleeping, etc.).
 * When paletteId === 'classic', returns the exact unmodified deep-blue & orange PhaseParameters.
 */
export function applyPaletteToPhaseParams(
  phase: NebulaPhase,
  baseParams: PhaseParameters,
  paletteId: ColorPaletteId,
  customHex: CustomPaletteHex,
): PhaseParameters {
  if (paletteId === 'classic') {
    return clonePhaseParams(baseParams);
  }

  const hex = getActivePaletteHex(paletteId, customHex);
  const primary = hexToRgb(hex.primary);
  const secondary = hexToRgb(hex.secondary);
  const core = hexToRgb(hex.core);

  const next = clonePhaseParams(baseParams);
  const darkBg: RGB = {
    r: clamp(Math.round(4 + primary.r * 0.032), 3, 16),
    g: clamp(Math.round(5 + primary.g * 0.028), 3, 15),
    b: clamp(Math.round(10 + primary.b * 0.036), 5, 20),
  };

  let outerNebula = primary;
  let midSwirl = secondary;
  let iris = core;
  let starCore = liftRgb(lerpRGB(secondary, core, 0.4), 0.72);
  let catchlight = liftRgb(core, 0.9);
  let lidTint = scaleRgb(primary, 0.46);

  if (phase === 'thinking') {
    outerNebula = liftRgb(primary, 0.06);
    midSwirl = secondary;
    iris = liftRgb(core, 0.14);
    starCore = liftRgb(secondary, 0.45);
    lidTint = scaleRgb(lerpRGB(primary, core, 0.2), 0.48);
  } else if (phase === 'wonder') {
    outerNebula = liftRgb(lerpRGB(primary, core, 0.18), 0.08);
    midSwirl = liftRgb(lerpRGB(secondary, core, 0.22), 0.14);
    iris = liftRgb(core, 0.28);
    starCore = { r: 255, g: 252, b: 244 };
    catchlight = { r: 255, g: 255, b: 255 };
    lidTint = scaleRgb(outerNebula, 0.48);
  } else if (phase === 'affection') {
    outerNebula = lerpRGB(primary, { r: 236, g: 108, b: 158 }, 0.34);
    midSwirl = liftRgb(lerpRGB(secondary, { r: 255, g: 162, b: 128 }, 0.35), 0.12);
    iris = liftRgb(lerpRGB(core, { r: 255, g: 214, b: 196 }, 0.35), 0.18);
    starCore = { r: 255, g: 246, b: 236 };
    lidTint = scaleRgb(outerNebula, 0.46);
  } else if (phase === 'melancholy') {
    outerNebula = desaturateRgb(scaleRgb(lerpRGB(primary, { r: 64, g: 82, b: 168 }, 0.35), 0.78), 0.26);
    midSwirl = desaturateRgb(lerpRGB(secondary, { r: 112, g: 152, b: 214 }, 0.5), 0.32);
    iris = liftRgb(desaturateRgb(lerpRGB(core, { r: 146, g: 188, b: 238 }, 0.4), 0.2), 0.12);
    starCore = liftRgb(iris, 0.62);
    lidTint = scaleRgb(outerNebula, 0.46);
  } else if (phase === 'sleeping') {
    // Muted, restful twilight version of the chosen palette
    outerNebula = desaturateRgb(scaleRgb(primary, 0.72), 0.28);
    midSwirl = desaturateRgb(lerpRGB(primary, secondary, 0.45), 0.34);
    iris = liftRgb(desaturateRgb(core, 0.25), 0.18);
    starCore = liftRgb(desaturateRgb(core, 0.35), 0.65);
    catchlight = liftRgb(desaturateRgb(core, 0.35), 0.78);
    lidTint = scaleRgb(outerNebula, 0.45);
  } else if (phase === 'excited') {
    // Radiant, energetic surge across the chosen palette
    outerNebula = liftRgb(lerpRGB(primary, secondary, 0.24), 0.08);
    midSwirl = liftRgb(secondary, 0.14);
    iris = liftRgb(core, 0.22);
    starCore = liftRgb(secondary, 0.78);
    catchlight = { r: 255, g: 254, b: 250 };
    lidTint = scaleRgb(outerNebula, 0.48);
  } else if (phase === 'overheating') {
    // Warm, steamy glow shifted toward the palette's warmer accent tone
    outerNebula = lerpRGB(primary, { r: 224, g: 82, b: 78 }, 0.42);
    midSwirl = lerpRGB(secondary, { r: 255, g: 148, b: 56 }, 0.48);
    iris = liftRgb(lerpRGB(core, { r: 255, g: 214, b: 112 }, 0.5), 0.15);
    starCore = { r: 255, g: 248, b: 228 };
    lidTint = scaleRgb(outerNebula, 0.46);
  }

  next.palette = {
    bg: {
      r: lerp(darkBg.r, 4, phase === 'sleeping' ? 0.35 : 0),
      g: lerp(darkBg.g, 5, phase === 'sleeping' ? 0.35 : 0),
      b: lerp(darkBg.b, 10, phase === 'sleeping' ? 0.25 : 0),
    },
    outerNebula,
    midSwirl,
    iris,
    core: starCore,
    catchlight,
    lidTint,
  };

  return next;
}
