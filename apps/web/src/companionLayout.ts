// Pure geometry for the roaming companion. Every value is in CSS pixels of the
// viewport. The DOM is read elsewhere (companionDom.ts) and passed in here.
// Free-space checks (which spots are clear of the page) live in companionSpace.ts.

export const COMPANION_EDGE = 10;
// A peeking companion shows this share of its body from behind a pane edge.
export const PEEK_VISIBLE_SHARE = 0.35;
// A perched companion tucks this share of its body behind the sidebar or the top bar.
export const PERCH_HIDDEN_SHARE = 0.4;

export type PerchAnchor = "bottom-left" | "bottom-right" | "top-right";
export type PeekSide = "left" | "right";

export interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface Spot {
  x: number;
  y: number;
}

export interface BodySize {
  width: number;
  height: number;
}

/** Top-left positions the body may take: the viewport below the top bar, less the body's own size. */
export interface Bounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
}

export interface CompanionLayout {
  viewportWidth: number;
  viewportHeight: number;
  /** Bottom edge of the top bar; 0 when there is none. */
  topInset: number;
  /** Right edge of the sidebar while it is on screen; 0 when it is off-canvas or absent. */
  sidebarRight: number;
  /** Left edge of the open utility panel while it is on screen; null when there is none. */
  panelLeft: number | null;
}

function clamp(value: number, lo: number, hi: number): number {
  return value < lo ? lo : value > hi ? hi : value;
}

/** The whole viewport below the top bar, inset by the edge margin. */
export function roamBounds(layout: CompanionLayout, body: BodySize): Bounds {
  const minY = layout.topInset + COMPANION_EDGE;
  return {
    minX: COMPANION_EDGE,
    maxX: Math.max(COMPANION_EDGE, layout.viewportWidth - body.width - COMPANION_EDGE),
    minY,
    maxY: Math.max(minY, layout.viewportHeight - body.height - COMPANION_EDGE),
  };
}

/** Moves a spot inside the bounds. */
export function clampToBounds(spot: Spot, bounds: Bounds): Spot {
  return { x: clamp(spot.x, bounds.minX, bounds.maxX), y: clamp(spot.y, bounds.minY, bounds.maxY) };
}

/**
 * Where a perched companion parks. The bottom-left anchor tucks behind the
 * sidebar's right edge; the top-right anchor tucks behind the top bar. The
 * bottom-right anchor sits in the corner, where a panel may cover it.
 */
export function perchSpot(anchor: PerchAnchor, layout: CompanionLayout, body: BodySize): Spot {
  const edge = COMPANION_EDGE;
  const bounds = roamBounds(layout, body);
  const rightX = clamp(layout.viewportWidth - body.width - edge, bounds.minX, bounds.maxX);
  if (anchor === "top-right") {
    return { x: rightX, y: layout.topInset - PERCH_HIDDEN_SHARE * body.height };
  }
  if (anchor === "bottom-right") return { x: rightX, y: bounds.maxY };
  const x = layout.sidebarRight > 0 ? layout.sidebarRight - PERCH_HIDDEN_SHARE * body.width : edge;
  return { x: clamp(x, bounds.minX, bounds.maxX), y: bounds.maxY };
}

/**
 * Where a peeking companion waits: it slides partly out from behind a pane edge,
 * with its visible share on the open side. The left side is the sidebar edge;
 * the right side is the utility panel's edge, or the window edge without a panel.
 */
export function peekSpot(side: PeekSide, layout: CompanionLayout, body: BodySize, y: number): Spot {
  const visible = PEEK_VISIBLE_SHARE * body.width;
  const x =
    side === "left"
      ? layout.sidebarRight + visible - body.width
      : (layout.panelLeft ?? layout.viewportWidth) - visible;
  const bounds = roamBounds(layout, body);
  return { x, y: clamp(y, bounds.minY, bounds.maxY) };
}

/** The grab handle is a square this size, centred on the top edge of the body. */
export const HANDLE_SIZE = 20;
/** A keyboard nudge moves the companion this far (CSS pixels). */
export const NUDGE_STEP = 16;

/** The handle's box when the body sits at this spot. It lies inside the body's box. */
export function handleBox(spot: Spot, body: BodySize): Box {
  const left = spot.x + (body.width - HANDLE_SIZE) / 2;
  return { left, top: spot.y, right: left + HANDLE_SIZE, bottom: spot.y + HANDLE_SIZE };
}

/** A spot moved by a step, kept inside the roam bounds. */
export function nudgeSpot(spot: Spot, dx: number, dy: number, bounds: Bounds): Spot {
  return clampToBounds({ x: spot.x + dx, y: spot.y + dy }, bounds);
}
