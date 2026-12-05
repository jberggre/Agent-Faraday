/** G5 Preview Canvas — multi-frame viewport preview with pinned comments. */

export const CANVAS_VIEWPORTS = [
  { id: "desktop", label: "Desktop", width: 1440 },
  { id: "tablet", label: "Tablet", width: 834 },
  { id: "phone", label: "Phone", width: 390 },
];

export const MAX_CANVAS_FRAMES = 6;

/** Escape untrusted text for safe HTML embedding. */
function esc(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#x27;");
}

/** Render a preview canvas as an HTML string. */
export function renderPreviewCanvas({ frames = [], comments = [], zoom = 1 } = {}) {
  const limited = frames.slice(0, MAX_CANVAS_FRAMES);
  const viewportMap = {};
  for (const v of CANVAS_VIEWPORTS) {
    viewportMap[v.id] = v;
  }

  let html = '<div class="preview-canvas" style="display:flex;flex-wrap:wrap;gap:16px;padding:16px;">\n';

  for (const frame of limited) {
    const width = frame.width || 1440;
    const label = esc(frame.label || "Frame");
    const url = esc(frame.url || "");
    const scaledWidth = Math.round(width * zoom);

    html += `<div class="preview-frame" style="width:${scaledWidth}px;position:relative;border:1px solid #ccc;border-radius:8px;overflow:hidden;">\n`;
    html += `  <div class="frame-header" style="padding:4px 8px;background:#f0f0f0;font-size:12px;">${label} — ${width}px</div>\n`;
    html += `  <iframe src="${url}" width="${width}" height="${Math.round(900 * zoom)}" style="border:none;transform:scale(${zoom});transform-origin:top left;width:${scaledWidth}px;" sandbox="allow-scripts allow-same-origin"></iframe>\n`;

    // PNG export button
    html += `  <button data-action="canvas-save-png" data-frame="${esc(frame.id || "")}" style="position:absolute;top:4px;right:4px;z-index:10;font-size:11px;">Save PNG</button>\n`;

    // Pinned comments for this frame
    const frameComments = (comments || []).filter((c) => c.frameId === frame.id);
    for (const c of frameComments) {
      const cx = Math.round((c.x / width) * 100);
      const cy = Math.round((c.y / 900) * 100);
      html += `  <div class="comment-pin" style="position:absolute;left:${cx}%;top:${cy}%;transform:translate(-50%,-100%);background:#fffbe6;border:1px solid #f5d858;padding:4px 8px;border-radius:4px;font-size:11px;max-width:200px;z-index:5;">\n`;
      html += `    <div class="comment-text">${esc(c.text)}</div>\n`;
      html += `  </div>\n`;
    }

    html += `</div>\n`;
  }

  // Batch send button
  html += `<button data-action="canvas-send-batch" style="margin:16px;padding:8px 16px;font-size:14px;">Send all comments to chat</button>\n`;
  html += `</div>`;

  return html;
}

/** Build a batch prompt from pinned comments. */
export function buildCommentBatchPrompt(comments = []) {
  const lines = [];
  for (const c of comments) {
    const viewport = c.viewport || "unknown";
    lines.push(`Frame ${c.frameId} (${viewport}) at (${c.x}, ${c.y}): ${c.text}`);
  }
  return lines.join("\n");
}
