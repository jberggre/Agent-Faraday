import { escapeAttr, escapeHtml, fmtTime, icon, sectionCard } from "../ui.js";

function remaining(grant) {
  const value = Number(grant?.remaining_s);
  if (!Number.isFinite(value) || value <= 0) return "expired";
  if (value < 60) return `${Math.round(value)} s left`;
  return `${Math.round(value / 60)} min left`;
}

function scopeLine(grant) {
  const scopes = Array.isArray(grant?.scopes) ? grant.scopes : [];
  const windows = Array.isArray(grant?.windows) ? grant.windows : [];
  if (!scopes.length && !windows.length) return "unscoped";
  return [scopes.length ? scopes.join(", ") : "all actions", windows.length ? `windows: ${windows.join(", ")}` : ""]
    .filter(Boolean)
    .join(" · ");
}

function grantPanel(status, watching) {
  if (!status) return `<p class="fw-muted">Reading the grant…</p>`;
  if (status.enabled === false) {
    return `<div class="fw-inline-alert fw-inline-alert--bad" role="alert"><strong>Desktop control is disabled.</strong> <span><code>desktop.enabled</code> is false in the configuration, so every capture is refused.</span></div>`;
  }
  const grant = status.grant;
  if (!grant) {
    return `<div class="fw-inline-alert fw-inline-alert--warn" role="status"><strong>No grant — capture is refused.</strong> <span>The panel cannot take a frame until you issue one in your terminal:
      <span class="fw-inline-actions"><code>faraday desktop grant --minutes 10 --reason "watch Faraday work"</code><button type="button" class="fw-btn fw-btn--small" data-action="copy-code">Copy grant command</button></span></span></div>`;
  }
  const expired = !(Number(grant.remaining_s) > 0);
  return `<div class="fw-inline-alert fw-inline-alert--${expired ? "warn" : "ok"}" role="status"><strong>${
    expired ? "Grant expired — capture is refused" : `Grant active · ${escapeHtml(remaining(grant))}`
  }</strong> <span>${escapeHtml(grant.reason || "")} · <code>${escapeHtml(grant.id || "")}</code> · ${escapeHtml(
    scopeLine(grant)
  )} · ${escapeHtml(String(grant.actions ?? 0))} actions used</span></div>
  <dl class="fw-kv">
    <dt>Issued</dt><dd>${escapeHtml(fmtTime(grant.issued_at))}</dd>
    <dt>Expires</dt><dd>${escapeHtml(fmtTime(grant.expires_at))}</dd>
    <dt>Watching</dt><dd>${watching ? '<span class="fw-badge fw-badge--ok">live</span>' : '<span class="fw-badge fw-badge--muted">stopped</span>'}</dd>
  </dl>`;
}

/* A transport interruption is not a refusal: the grant still stands, so the
 * panel keeps its frame and retries on its own. The two states never share a
 * banner. */
function transportBanner(transport, retries) {
  if (!transport) return "";
  return `<div class="fw-inline-alert fw-inline-alert--warn" id="fw-screen-transport" role="status">
    <strong>Temporarily unreachable — retrying automatically.</strong>
    <span>${escapeHtml(transport)}. The grant is unchanged, the last frame stays until a new one arrives, and frames resume without pressing Start (attempt ${escapeHtml(
      String(Math.max(1, Number(retries) || 1))
    )}).</span>
  </div>`;
}

function capturePanel(frame, watching, error, transport) {
  const meta = frame
    ? `Captured ${escapeHtml(fmtTime(frame.captured_at || frame.at))} · ${escapeHtml(String(frame.bytes ?? 0))} bytes · ${
        Array.isArray(frame.size) ? `${escapeHtml(String(frame.size[0]))}×${escapeHtml(String(frame.size[1]))}` : "size unread"
      } · sha256 ${escapeHtml(String(frame.sha256 || ""))}`
    : error || (watching ? "Waiting for the first frame…" : "Nothing is being watched.");
  const placeholder = transport
    ? "Temporarily unreachable — the panel keeps trying."
    : error || (watching ? "Waiting for the first frame…" : "The panel takes a frame only while a grant is active.");
  return `<div class="fw-screen-stage">
      <img id="fw-screen-frame" class="fw-screen-frame${transport ? " is-stale" : ""}" alt="Live capture of the owner's screen"${
        frame?.image ? "" : " hidden"
      }>
      <div class="fw-screen-empty" id="fw-screen-empty"${frame?.image ? " hidden" : ""}>
        <p>${escapeHtml(placeholder)}</p>
      </div>
    </div>
    <p class="fw-muted" id="fw-screen-meta">${meta}</p>
    <p class="fw-muted">Frames are written to one rolling file under the data directory's capture folder and sent only to this loopback page. They never enter the repository and are not logged.</p>`;
}

function capabilityRows(capabilities = {}) {
  const rows = [
    ["Session", capabilities.session || "—"],
    ["Display", capabilities.display || "—"],
    ["Screen size", Array.isArray(capabilities.size) ? `${capabilities.size[0]}×${capabilities.size[1]}` : "—"],
    ["Xlib", capabilities.xlib ? `available${capabilities.python ? ` (${capabilities.python})` : ""}` : "missing"],
    ["XTEST input", capabilities.xtest ? "available" : "missing"],
    ["scrot", capabilities.scrot || "not found"],
    ["Session locked", capabilities.locked === true ? "yes" : capabilities.locked === false ? "no" : "unknown"],
  ];
  const notes = Array.isArray(capabilities.notes) ? capabilities.notes : [];
  return `<dl class="fw-kv">${rows
    .map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd>${escapeHtml(String(value))}</dd>`)
    .join("")}</dl>${
    notes.length ? `<ul class="fw-list">${notes.map((note) => `<li class="fw-muted">${escapeHtml(note)}</li>`).join("")}</ul>` : ""
  }`;
}

function recentGrants(grants = []) {
  const rows = Array.isArray(grants) ? grants : [];
  if (!rows.length) return `<p class="fw-muted">No grant has been issued from this machine yet.</p>`;
  return `<div class="fw-table-wrap"><table class="fw-table"><thead><tr>
      <th scope="col">Grant</th><th scope="col">Reason</th><th scope="col">Expires</th>
      <th scope="col">Revoked</th><th scope="col">Actions</th>
    </tr></thead><tbody>${rows
      .map(
        (row) => `<tr>
          <td><code>${escapeHtml(row.id || "")}</code></td>
          <td>${escapeHtml(row.reason || "—")}</td>
          <td>${escapeHtml(fmtTime(row.expires_at))}</td>
          <td>${row.revoked_at ? escapeHtml(fmtTime(row.revoked_at)) : "—"}</td>
          <td>${escapeHtml(String(row.actions ?? 0))}</td>
        </tr>`
      )
      .join("")}</tbody></table></div>`;
}

export function renderScreen({
  status = null,
  frame = null,
  watching = false,
  loading = false,
  error = "",
  busy = false,
  transport = "",
  retries = 0,
} = {}) {
  const hasGrant = Boolean(status?.grant);
  const content = `${grantPanel(status, watching)}
    ${sectionCard(
      "Live capture",
      `${transportBanner(transport, retries)}${capturePanel(frame, watching, error, transport)}
      <div class="fw-inline-actions">
        <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="screen-start"${
          hasGrant && !watching && !busy ? "" : " disabled"
        }>${icon("play")} Start watching</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="screen-stop"${watching ? "" : " disabled"}>${icon("stop")} Stop</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Re-read grant</button>
      </div>`,
      { meta: loading ? "reading" : transport ? `retrying · attempt ${retries || 1}` : watching ? "polling while the grant lives" : "idle" }
    )}
    ${sectionCard("What this session can do", capabilityRows(status?.capabilities), { meta: "measured" })}
    ${sectionCard("Recent grants", recentGrants(status?.recent_grants), { wide: true, meta: "last five" })}`;
  return `<div class="fw-page">
    <header class="fw-page-head">
      <div><p class="fw-eyebrow">Screen access &amp; live view</p><h1>Screen</h1><p class="fw-muted">Faraday can only see or drive this desktop inside a time-limited grant you issue, and this panel shows exactly what it sees.</p></div>
      <div class="fw-page-actions"><span class="fw-card-meta">${hasGrant ? "grant active" : "no grant"}</span></div>
    </header>
    <p class="fw-muted">Screen watching is locked off by default. To let Faraday inspect or interact with your desktop, issue a temporary grant from your terminal and click Start watching below.</p>
    ${content}
  </div>`;
}
