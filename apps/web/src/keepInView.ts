// Keeps a pop-up inside the window: after it opens, and when the window or zoom changes, it is moved back by as
// much as it sticks out. Its own CSS still limits its width and height to the window.

const MARGIN = 8;

/** How far to move a box so it sits inside the window. A box wider or taller than the window keeps its start on screen. */
export function nudge(box: { left: number; right: number; top: number; bottom: number }, width: number, height: number): { dx: number; dy: number } {
  const along = (start: number, end: number, size: number): number => {
    const back = Math.min(0, size - MARGIN - end);
    return Math.max(back, MARGIN - start);
  };
  return { dx: along(box.left, box.right, width), dy: along(box.top, box.bottom, height) };
}

/** A ref for a pop-up. `translate` is used so that it does not disturb a transform the pop-up already has. */
export function keepInView(element: HTMLElement | null): (() => void) | undefined {
  if (!element) return undefined;
  const place = (): void => {
    element.style.translate = "";
    const { dx, dy } = nudge(element.getBoundingClientRect(), document.documentElement.clientWidth, window.innerHeight);
    if (dx || dy) element.style.translate = `${dx}px ${dy}px`;
  };
  place();
  window.addEventListener("resize", place);
  return () => window.removeEventListener("resize", place);
}
