export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export const escapeAttr = escapeHtml;

export function icon(name) {
  return `<i class="fa-solid fa-${escapeAttr(name)}" aria-hidden="true"></i>`;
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
