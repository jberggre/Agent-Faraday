// The four-line FARADAY block wordmark from the old console. Each line has its
// own colour: ice blue, electric blue, ember, hot orange.

import { PALETTE, paint } from "./theme.ts";
import type { ColorDepth } from "./theme.ts";

export const WORDMARK: readonly string[] = [
  String.raw` ___   _   ___    _   ___    _  __   __`,
  String.raw`| __| /_\ | _ \  /_\ |   \  /_\ \ \ / /`,
  String.raw`| _| / _ \|   / / _ \| |) |/ _ \ \ V / `,
  String.raw`|_| /_/ \_\_|_\/_/ \_\___//_/ \_\ |_|  `,
];

export const WORDMARK_COLORS: readonly string[] = [
  PALETTE.accentLight,
  PALETTE.blueElectric,
  PALETTE.ember,
  PALETTE.orangeHot,
];

export const COMPACT_MIN_WIDTH = 73;

export function renderWordmark(depth: ColorDepth): string[] {
  return WORDMARK.map((line, index) => paint(line, WORDMARK_COLORS[index] ?? PALETTE.accent, depth, { bold: true }));
}

export function renderCompactBrand(depth: ColorDepth): string[] {
  return [
    paint("FARADAY", PALETTE.accentLight, depth, { bold: true }),
    paint("// Local Command Center", PALETTE.muted, depth),
    "",
    "",
  ];
}
