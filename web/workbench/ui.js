export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export const escapeAttr = escapeHtml;

const ICON_PATHS = {
  lock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.5"/><path d="M5.5 7V5a2.5 2.5 0 015 0v2"/>',
  check: '<path d="M3 8.5l3.2 3.2L13 4.8"/>',
  xmark: '<path d="M4 4l8 8M12 4l-8 8"/>',
  "triangle-exclamation":
    '<path d="M8 2.2l6 10.6H2z"/><path d="M8 6v3.2"/><circle cx="8" cy="11.4" r="0.7" fill="currentColor" stroke="none"/>',
  "circle-info":
    '<circle cx="8" cy="8" r="6"/><path d="M8 7.2v4"/><circle cx="8" cy="4.8" r="0.7" fill="currentColor" stroke="none"/>',
  gear:
    '<circle cx="8" cy="8" r="2.2"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M12.6 3.4l-1.4 1.4M4.8 11.2l-1.4 1.4"/>',
  robot:
    '<rect x="3" y="5" width="10" height="8" rx="2"/><path d="M8 5V2.8"/><circle cx="8" cy="2" r="0.7" fill="currentColor" stroke="none"/><path d="M6 9h.01M10 9h.01M6.5 11.5h3"/>',
  bolt: '<path d="M9 1.5L3.5 9H7l-1 5.5L12.5 7H9z"/>',
  folder: '<path d="M2 4.5h4l1.2 1.5H14v6.5H2z"/>',
  chat: '<path d="M3 3.5h10v7H7.5L4.5 13v-2.5H3z"/>',
  "arrow-up": '<path d="M8 13V3M4 7l4-4 4 4"/>',
  "arrow-down": '<path d="M8 3v10M4 9l4 4 4-4"/>',
  bars: '<path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/>',
  crosshairs:
    '<circle cx="8" cy="8" r="5"/><path d="M8 1v3M8 12v3M1 8h3M12 8h3"/>',
  pause: '<path d="M5.5 3.5v9M10.5 3.5v9"/>',
  play: '<path d="M5 3.5l7 4.5-7 4.5z"/>',
  rotate:
    '<path d="M13 8a5 5 0 1 1-1.6-3.7"/><path d="M13 2.5V5h-2.5"/>',
  stop: '<rect x="4" y="4" width="8" height="8" rx="1"/>',
  "table-columns":
    '<rect x="2" y="3" width="12" height="10" rx="1"/><path d="M6.5 3v10M10 3v10"/>',
  terminal:
    '<rect x="2" y="3" width="12" height="10" rx="1"/><path d="M4.5 6.5l2 1.8-2 1.8M8.5 10.5h3"/>',
  "chevron-right": '<path d="M6 3.5l4.5 4.5L6 12.5"/>',
  "chevron-left": '<path d="M10 3.5L5.5 8l4.5 4.5"/>',
  "chevron-up": '<path d="M3.5 10L8 5.5l4.5 4.5"/>',
  "chevron-down": '<path d="M3.5 6L8 10.5 12.5 6"/>',
  clock: '<circle cx="8" cy="8" r="6"/><path d="M8 4.5v3.8l2.5 1.5"/>',
  display: '<rect x="2" y="2.5" width="12" height="8.5" rx="1"/><path d="M5.5 13.5h5M8 11v2.5"/>',
  "file-lines": '<path d="M4 2h5.5L13 5.5V14H4z"/><path d="M6 8h4M6 10.5h4"/>',
  "gauge-high": '<path d="M2.5 11.5a6 6 0 1 1 11 0"/><path d="M8 8l3-3"/>',
  globe: '<circle cx="8" cy="8" r="6"/><path d="M2.5 8h11M8 2a9 9 0 0 1 0 12M8 2a9 9 0 0 0 0 12"/>',
  house: '<path d="M2.5 8L8 3l5.5 5"/><path d="M4 7.5V13.5h8V7.5"/>',
  "network-wired": '<rect x="6" y="2" width="4" height="3" rx="0.5"/><rect x="2" y="11" width="4" height="3" rx="0.5"/><rect x="10" y="11" width="4" height="3" rx="0.5"/><path d="M8 5v3M4 11V8h8v3"/>',
  palette: '<circle cx="8" cy="8" r="6"/><circle cx="6" cy="6" r="0.8" fill="currentColor" stroke="none"/><circle cx="10" cy="6" r="0.8" fill="currentColor" stroke="none"/><circle cx="6" cy="10" r="0.8" fill="currentColor" stroke="none"/>',
  plug: '<path d="M6 2.5v3M10 2.5v3M4.5 5.5h7v2.5a3.5 3.5 0 0 1-7 0zM8 11.5v2.5"/>',
  "plug-circle-plus": '<path d="M5.5 2.5v3M9.5 2.5v3M4 5.5h7v2a3.5 3.5 0 0 1-7 0zM12 10.5v3M10.5 12h3"/>',
  server: '<rect x="2.5" y="2.5" width="11" height="4.5" rx="1"/><rect x="2.5" y="9" width="11" height="4.5" rx="1"/><circle cx="5" cy="4.7" r="0.6" fill="currentColor" stroke="none"/><circle cx="5" cy="11.2" r="0.6" fill="currentColor" stroke="none"/>',
  sliders: '<path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/><circle cx="6" cy="4.5" r="1.2" fill="currentColor"/><circle cx="10.5" cy="8" r="1.2" fill="currentColor"/><circle cx="5" cy="11.5" r="1.2" fill="currentColor"/>',
  plus: '<path d="M8 3v10M3 8h10"/>',
  sidebar: '<rect x="2" y="2.5" width="12" height="11" rx="2"/><path d="M6 2.5v11"/>',
  eye: '<path d="M1.5 8s2.4-4 6.5-4 6.5 4 6.5 4-2.4 4-6.5 4-6.5-4-6.5-4z"/><circle cx="8" cy="8" r="1.8"/>',
  mic: '<rect x="5.5" y="2" width="5" height="7" rx="2.5"/><path d="M3.5 7.5a4.5 4.5 0 0 0 9 0M8 12v2.5M6 14.5h4"/>',
  paperclip: '<path d="M11.5 5.5l-5 5a2 2 0 0 1-2.8-2.8l5.4-5.4a3.2 3.2 0 0 1 4.5 4.5l-5.4 5.4a4.4 4.4 0 0 1-6.2-6.2l5-5"/>',
  link: '<path d="M6.5 9.5l3-3M5 7.5L3.8 8.7a2.5 2.5 0 0 0 3.5 3.5L8.5 11M11 8.5l1.2-1.2a2.5 2.5 0 0 0-3.5-3.5L7.5 5"/>',
  sparkles: '<path d="M8 1.8l1.3 3.7L13 6.8l-3.7 1.3L8 11.8 6.7 8.1 3 6.8l3.7-1.3zM12.5 10.5l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z"/>',
  copy: '<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5V3.8A1.3 1.3 0 0 0 9.2 2.5H3.8A1.3 1.3 0 0 0 2.5 3.8v5.4a1.3 1.3 0 0 0 1.3 1.3h1.7"/>',
  undo: '<path d="M3.5 6.5H10a3.5 3.5 0 1 1 0 7H7"/><path d="M6 4L3.5 6.5 6 9"/>',
  shield: '<path d="M8 2l5 2v4c0 3.2-2.1 5.4-5 6.3C5.1 13.4 3 11.2 3 8V4z"/>',
  sun: '<circle cx="8" cy="8" r="2.8"/><path d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.6 3.6l1 1M11.4 11.4l1 1M12.4 3.6l-1 1M4.6 11.4l-1 1"/>',
  moon: '<path d="M12.6 10.2A5.5 5.5 0 0 1 5.8 3.4a5.5 5.5 0 1 0 6.8 6.8z"/>',
  code: '<path d="M5.5 4.5L2 8l3.5 3.5M10.5 4.5L14 8l-3.5 3.5M9 3l-2 10"/>',
};

const ICON_FALLBACK = '<circle cx="8" cy="8" r="2.5"/>';

export function icon(name) {
  const body = ICON_PATHS[String(name)] || ICON_FALLBACK;
  return `<svg class="fw-icon" width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
}

export function fmtTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return escapeHtml(value);
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function fmtCount(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toLocaleString() : "unknown";
}

export function statusTone(status) {
  const value = String(status || "").toLowerCase();
  if (["ok", "succeeded", "active", "approved", "live"].includes(value)) return "ok";
  if (["failed", "error", "offline"].includes(value)) return "bad";
  if (["running", "awaiting_approval", "pending", "reconnecting", "expired"].includes(value)) return "warn";
  return "muted";
}

export function statusBadge(status) {
  const value = String(status || "unknown");
  return `<span class="fw-badge fw-badge--${statusTone(value)}">${escapeHtml(value.replaceAll("_", " "))}</span>`;
}

export function emptyState(title, detail, action = "") {
  return `<div class="fw-empty"><h3>${escapeHtml(title)}</h3><p>${escapeHtml(detail)}</p>${action}</div>`;
}

// `meta` is text and is escaped; a caller that needs markup passes `metaHtml`.
export function sectionCard(title, body, { meta = "", metaHtml = "", wide = false, className = "" } = {}) {
  const metaMarkup = metaHtml || (meta ? escapeHtml(meta) : "");
  return `<section class="fw-card${wide ? " fw-card--wide" : ""}${className ? ` ${className}` : ""}">
    <header class="fw-card-head"><h3>${escapeHtml(title)}</h3>${metaMarkup ? `<span class="fw-card-meta">${metaMarkup}</span>` : ""}</header>
    <div class="fw-card-body">${body}</div>
  </section>`;
}

export function truncate(value, limit = 180) {
  const text = String(value ?? "");
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

export function downloadText(filename, text, mediaType = "text/plain") {
  const blob = new Blob([text], { type: mediaType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename || "conversation.txt";
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
