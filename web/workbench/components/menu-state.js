/**
 * An outside click closes the composer's route menu and model menu, except the one the click was in.
 * `path` is event.composedPath(), read before the page is drawn again (the clicked button is replaced).
 * Returns true when a menu was closed, so the caller draws the page again.
 */
export function closeComposerMenusOnOutsideClick(state, path) {
  const elements = Array.isArray(path) ? path : [];
  const within = (selector) => elements.some((el) => typeof el?.closest === "function" && el.closest(selector));
  let changed = false;
  if (state.modelBoxOpen && !within(".fa-mp-anchor")) {
    state.modelBoxOpen = false;
    changed = true;
  }
  if (state.routeMenuOpen && !within(".fa-route-anchor")) {
    state.routeMenuOpen = false;
    changed = true;
  }
  return changed;
}
