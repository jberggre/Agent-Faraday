/* Show a project's preview at a real device width, scaled to fit the drawer.
 *
 * The drawer is narrower than a tablet, so capping the frame's width alone made all
 * three sizes look the same. The page is laid out at the chosen width and shrunk to
 * fit, the way a browser's device preview does.
 */

export const PREVIEW_WIDTHS = Object.freeze({ desktop: 1280, tablet: 768, mobile: 390 });

export function previewScale(available, size) {
  const width = PREVIEW_WIDTHS[size] || PREVIEW_WIDTHS.desktop;
  if (!(available > 0)) return 1;
  return Math.min(1, available / width);
}

export function fitPreviewFrames(root) {
  const frames = root?.querySelectorAll ? Array.from(root.querySelectorAll(".fa-app-preview-frame")) : [];
  for (const frame of frames) {
    const size = frame.dataset?.viewport || "desktop";
    const width = PREVIEW_WIDTHS[size] || PREVIEW_WIDTHS.desktop;
    frame.style.setProperty("--fa-preview-width", `${width}px`);
    frame.style.setProperty("--fa-preview-scale", String(previewScale(frame.clientWidth, size)));
  }
}
