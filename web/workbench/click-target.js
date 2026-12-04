/**
 * Find the element a click acts on.
 *
 * The app shell carries `data-tab` so the stylesheet can theme by the open tab. The click handler
 * also treats `[data-tab]` as a tab button, so every click on an inert part of the page (a
 * checkbox, a card, a row) matched the shell, navigated to its own tab and drew the page again.
 * That reset unsaved form edits and sent Dashboard clicks back to Overview. The shell is never a
 * click target.
 */
export function clickTarget(start, selector) {
  const hit = start?.closest?.(selector) ?? null;
  if (!hit) return null;
  return hit.classList?.contains("fa-app-shell") ? null : hit;
}
