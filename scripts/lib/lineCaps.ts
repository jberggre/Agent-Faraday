export interface FileLines {
  path: string;
  lines: number;
}

export interface Violation extends FileLines {
  cap: number;
}

export const DEFAULT_CAP = 2000;

// Ratchet: files that were already over DEFAULT_CAP when this list was written.
// Each cap is that file's line count rounded up to the next 50.
// Caps may only go down. Never raise a number here. The refactor lowers service.ts.
export const RATCHET_CAPS: Readonly<Record<string, number>> = {
  "packages/kernel/src/service.ts": 800,
};

// Number of newline characters, the same count wc -l reports.
export function countLines(content: string): number {
  let n = 0;
  for (let i = 0; i < content.length; i++) if (content.charCodeAt(i) === 10) n++;
  return n;
}

export function capFor(path: string, caps: Readonly<Record<string, number>> = RATCHET_CAPS, defaultCap = DEFAULT_CAP): number {
  return caps[path] ?? defaultCap;
}

export function evaluateCaps(
  files: readonly FileLines[],
  caps: Readonly<Record<string, number>> = RATCHET_CAPS,
  defaultCap = DEFAULT_CAP,
): Violation[] {
  const violations: Violation[] = [];
  for (const file of files) {
    const cap = capFor(file.path, caps, defaultCap);
    if (file.lines > cap) violations.push({ path: file.path, lines: file.lines, cap });
  }
  return violations;
}
