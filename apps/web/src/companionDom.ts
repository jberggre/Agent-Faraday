import type { Box, CompanionLayout } from "./companionLayout.ts";

// Reads the page's rectangles for the companion. The pure geometry lives in
// companionLayout.ts and companionSpace.ts.

/** Controls and icons: what the companion must never cover. Their own boxes only, never their containers. */
export const CONTROL_SELECTOR = [
  "button",
  "a",
  "input",
  "select",
  "textarea",
  "label",
  "[role='button']",
  "[role='link']",
  "[role='tab']",
  "[role='menuitem']",
  "[role='checkbox']",
  "[role='switch']",
  "[role='option']",
  "[contenteditable='true']",
  "svg",
  "img",
].join(", ");

/** Containers that only hold the page. A right-click on one of these, or on bare page, opens the companion menu. */
export const BACKDROP_SELECTOR = [".fa-app", ".fa-main-wrap", ".fa-main", ".fa-work", ".fa-work-main", ".fa-landing"].join(", ");

function boxOf(selector: string): Box | null {
  const element = document.querySelector(selector);
  if (!element) return null;
  const rect = element.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;
  return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
}

/** The box of a pane only while it is on screen; a pane slid off-canvas counts as absent. */
function onScreen(box: Box | null): Box | null {
  if (!box) return null;
  const inside = box.bottom > 0 && box.top < window.innerHeight && box.right > 0 && box.left < window.innerWidth;
  return inside ? box : null;
}

export function readCompanionLayout(): CompanionLayout {
  const topbar = boxOf(".fa-topbar");
  const sidebar = onScreen(boxOf(".fa-sidebar"));
  const panel = onScreen(boxOf(".fa-panel:not(.is-collapsed)"));
  return {
    viewportWidth: window.innerWidth,
    viewportHeight: window.innerHeight,
    topInset: topbar ? topbar.bottom : 0,
    sidebarRight: sidebar ? sidebar.right : 0,
    panelLeft: panel ? panel.left : null,
  };
}

/** True when the element is drawn and not hidden by its styles. */
function isDrawn(element: Element): boolean {
  const style = window.getComputedStyle(element);
  return style.visibility !== "hidden" && style.display !== "none" && style.opacity !== "0";
}

function clipToViewport(rect: DOMRect): Box | null {
  if (rect.width <= 0 || rect.height <= 0) return null;
  const offScreen = rect.right <= 0 || rect.bottom <= 0 || rect.left >= window.innerWidth || rect.top >= window.innerHeight;
  if (offScreen) return null;
  return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
}

/**
 * The line boxes of the visible text. A paragraph contributes only the rectangles
 * its text fills, so the padding and empty width of a card stay free.
 */
function textLineBoxes(root: Element, out: Box[]): void {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      const parent = node.parentElement;
      if (!parent || !node.textContent?.trim()) return NodeFilter.FILTER_REJECT;
      if (parent.closest(".fa-companion, script, style, textarea, input, select")) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  const range = document.createRange();
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!isDrawn(node.parentElement as Element)) continue;
    range.selectNodeContents(node);
    for (const rect of range.getClientRects()) {
      const box = clipToViewport(rect);
      if (box) out.push(box);
    }
  }
  range.detach?.();
}

/**
 * Rectangles of the visible text lines, controls and icons on the page, outside the companion
 * itself, plus the sidebar and top bar. Other panes are not listed: a body may sit over a pane's empty area.
 */
export function readObstacles(): Box[] {
  const boxes: Box[] = [];
  // The sidebar and top bar sit above the front layer, so a body over them would be hidden: they count as obstacles.
  for (const chrome of [".fa-sidebar", ".fa-topbar"]) {
    const box = boxOf(chrome);
    if (box) boxes.push(box);
  }
  const app = document.querySelector(".fa-app") ?? document.body;
  textLineBoxes(app, boxes);
  for (const element of document.querySelectorAll<HTMLElement>(CONTROL_SELECTOR)) {
    if (element.closest(".fa-companion")) continue;
    if (!isDrawn(element)) continue;
    const box = clipToViewport(element.getBoundingClientRect());
    if (box) boxes.push(box);
  }
  return boxes;
}

/** True when the element under a point is page background (or the companion itself), so a right-click there may open its menu. */
export function isPageBackdrop(element: Element | null): boolean {
  if (!element) return true;
  if (element === document.documentElement || element === document.body) return true;
  if (element.closest(".fa-companion")) return true;
  return element.matches(BACKDROP_SELECTOR);
}
