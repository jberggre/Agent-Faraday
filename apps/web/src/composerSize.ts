// Pure sizing rules for the message box. The top-edge handle and the Composer use these.
// Heights are CSS pixels of the textarea. Dragging up makes the box taller.

export const COMPOSER_STORAGE_KEY = "faraday.composerHeight";
export const COMPOSER_MIN_HEIGHT = 64;
export const COMPOSER_MAX_HEIGHT_CAP = 520;
export const COMPOSER_MAX_VIEWPORT_SHARE = 0.6;
export const COMPOSER_STEP = 16;
export const COMPOSER_STEP_LARGE = 64;
// Window height kept for everything that is not the box: app bar, session header, dock chrome (about 320 px)
// plus a 200 px transcript minimum. The box can never squeeze the transcript below that.
export const TRANSCRIPT_RESERVE = 520;

export interface ComposerStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export function composerMaxHeight(viewportHeight: number): number {
  const vh = Number.isFinite(viewportHeight) ? viewportHeight : 0;
  const share = Math.floor(vh * COMPOSER_MAX_VIEWPORT_SHARE);
  return Math.max(COMPOSER_MIN_HEIGHT, Math.min(share, COMPOSER_MAX_HEIGHT_CAP, vh - TRANSCRIPT_RESERVE));
}

export function clampComposerHeight(height: number, viewportHeight: number): number {
  if (!Number.isFinite(height)) return COMPOSER_MIN_HEIGHT;
  return Math.round(Math.min(Math.max(height, COMPOSER_MIN_HEIGHT), composerMaxHeight(viewportHeight)));
}

// The box follows the pointer: moving up by N pixels adds N pixels of height.
export function dragComposerHeight(startHeight: number, startY: number, pointerY: number, viewportHeight: number): number {
  return clampComposerHeight(startHeight + (startY - pointerY), viewportHeight);
}

export function stepComposerHeight(
  current: number,
  direction: "taller" | "shorter",
  large: boolean,
  viewportHeight: number,
): number {
  const step = large ? COMPOSER_STEP_LARGE : COMPOSER_STEP;
  return clampComposerHeight(current + (direction === "taller" ? step : -step), viewportHeight);
}

export function parseComposerHeight(raw: string | null | undefined, viewportHeight: number): number | null {
  if (raw == null || raw.trim() === "") return null;
  const value = Number(raw);
  if (!Number.isFinite(value)) return null;
  return clampComposerHeight(value, viewportHeight);
}

// The browser's localStorage, or null when the page has none or access is blocked.
export function browserComposerStorage(): ComposerStorage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

// Storage can be missing or throw (private mode, blocked cookies). Sizing then simply does not persist.
export function readStoredComposerHeight(storage: ComposerStorage | null, viewportHeight: number): number | null {
  if (!storage) return null;
  try {
    return parseComposerHeight(storage.getItem(COMPOSER_STORAGE_KEY), viewportHeight);
  } catch {
    return null;
  }
}

export function writeStoredComposerHeight(storage: ComposerStorage | null, height: number | null): void {
  if (!storage) return;
  try {
    if (height == null) storage.removeItem(COMPOSER_STORAGE_KEY);
    else storage.setItem(COMPOSER_STORAGE_KEY, String(height));
  } catch {
    // Ignore: the height still applies for this page view.
  }
}
