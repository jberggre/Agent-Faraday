import type { Box } from "./companionLayout.ts";

// True when the viewport point lies inside the rectangle (left and top edges
// included, right and bottom edges excluded, the way element boxes are laid out).
export function pointInRect(x: number, y: number, box: Box): boolean {
  return x >= box.left && x < box.right && y >= box.top && y < box.bottom;
}

/** Pointer checks against the companion run at most this often (the body is click-through, so no DOM event reaches it). */
export const HOVER_THROTTLE_MS = 60;

/** True when the pointer is over the companion: on its body or on its grab handle. */
export function pointOverCompanion(x: number, y: number, boxes: readonly Box[]): boolean {
  return boxes.some((box) => pointInRect(x, y, box));
}

/** True when a hover check should run now, given when the last one ran (null before the first). */
export function shouldCheckHover(now: number, lastAt: number | null): boolean {
  return lastAt === null || now - lastAt >= HOVER_THROTTLE_MS;
}
