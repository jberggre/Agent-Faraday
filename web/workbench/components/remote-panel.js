/** Remote Control Panel — dashboard widget for pairing phones. */

/**
 * Render a clean HTML string for the remote-control panel.
 * Uses existing fa-dash-* / fa-btn classes; no raw hex inline styles.
 *
 * @param {object} [remote={}] — status object from the manager API
 * @returns {string}
 */
export function renderRemoteControlPanel(remote = {}) {
  const running = !!remote.running;
  const ts = remote.tailscale || {};
  const devices = Array.isArray(remote.devices) ? remote.devices : [];
  const qr = remote.qr || null;
  const pending = remote.pending_attempt || null;

  // Status pill text and class
  const statusText = running ? "Open" : "Closed";
  const statusClass = running ? "fa-dash-badge--ok" : "fa-dash-badge--bad";

  // Remote network readout
  let tsReadout = "";
  if (ts.magicdns) {
    tsReadout = `Remote network: Connected (${esc(ts.magicdns)})`;
  } else if (ts.ip) {
    tsReadout = `Remote network: Connected (${esc(ts.ip)})`;
  } else {
    tsReadout = "Remote network: Off";
  }

  // QR section — rendered strictly via <img> data URI so inline SVG scripts can never execute
  let qrHtml = "";
  if (qr) {
    const expiresAt = formatTimestamp(qr.expires_at);
    const svgUri = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(String(qr.qr_svg || ""));
    qrHtml = `
      <div class="fa-dash-card">
        <div class="fw-card-head"><h3>Pairing QR</h3></div>
        <div class="fw-card-body">
          <div><img src="${svgUri}" alt="Pairing QR code" width="220" height="220"></div>
          <p class="fw-footnote">URL: <code>${esc(qr.qr_url)}</code></p>
          <p class="fw-footnote">Expires: ${esc(expiresAt)}</p>
        </div>
      </div>`;
  }

  // Pending confirmation section
  let pendingHtml = "";
  if (pending) {
    const attNote = "Device passkey saved";
    pendingHtml = `
      <div class="fa-dash-card">
        <div class="fw-card-head"><h3>Confirm pairing</h3></div>
        <div class="fw-card-body">
          <p class="fw-footnote">Device: ${esc(pending.device_name)}</p>
          <p class="fw-footnote">${attNote}</p>
          <p class="fw-footnote">Digits: <code>${esc(pending.confirm_digits)}</code></p>
          <div class="fw-form-actions">
            <button type="button" class="fa-btn fw-choice" data-action="remote-pair-confirm"
                    data-attempt-id="${esc(pending.attempt_id)}"
                    data-digits="${esc(pending.confirm_digits)}">Confirm</button>
          </div>
        </div>
      </div>`;
  }

  // Paired devices list
  let devicesHtml = "";
  if (devices.length > 0) {
    const rows = devices.map(function (d) {
      const name = esc(d.device_name || "");
      const created = esc(formatTimestamp(d.created_at));
      const lastSeen = esc(formatTimestamp(d.last_seen));
      const lastAddr = esc(d.last_address || "");
      const did = esc(d.device_id || "");
      return `
        <tr>
          <td>${name}</td>
          <td>${created}</td>
          <td>${lastSeen}</td>
          <td>${lastAddr}</td>
          <td><button type="button" class="fa-btn fw-choice" data-action="remote-revoke" data-device-id="${did}">Revoke</button></td>
        </tr>`;
    }).join("");

    devicesHtml = `
      <div class="fa-dash-card">
        <div class="fw-card-head"><h3>Paired devices (${devices.length})</h3></div>
        <div class="fw-card-body">
          <div class="fw-table-wrap">
            <table class="fw-table">
              <thead><tr><th>Name</th><th>Paired</th><th>Last seen</th><th>Address</th><th></th></tr></thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
          <div class="fw-form-actions">
            <button type="button" class="fa-btn fw-choice fw-btn--danger" data-action="remote-revoke-all">Remove all phones</button>
          </div>
        </div>
      </div>`;
  }

  // Buttons
  let actionButtons = "";
  if (!running) {
    actionButtons = `
      <div class="fw-form-actions">
        <button type="button" class="fa-btn fw-choice fw-btn--primary" data-action="remote-open">Open for phones</button>
      </div>`;
  } else {
    let browserLink = "";
    if (remote.url) {
      const href = String(remote.url).replace(/\/$/, "") + "/app";
      browserLink = `<a class="fa-btn fw-choice" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open in browser tab</a>`;
    }
    actionButtons = `
      <div class="fw-form-actions">
        ${browserLink}
        <button type="button" class="fa-btn fw-choice" data-action="remote-close">Turn off phone access</button>
        <button type="button" class="fa-btn fw-choice" data-action="remote-pair-qr">New QR code</button>
      </div>`;
  }

  return `
<div class="fa-dash-card">
  <div class="fw-card-head">
    <h3>Pair a phone (Tailscale only)</h3>
    <span class="fa-dash-badge ${statusClass}">${statusText}</span>
  </div>
  <div class="fw-card-body">
    <p class="fw-footnote">${tsReadout}</p>
    ${actionButtons}
    ${qrHtml}
    ${pendingHtml}
    ${devicesHtml}
  </div>
</div>`;
}

/**
 * Format an ISO timestamp into a friendly local date/time string, with safe fallback.
 */
function formatTimestamp(value) {
  const raw = String(value ?? "").trim();
  if (!raw) return "";
  const parsed = Date.parse(raw);
  if (!Number.isFinite(parsed)) return raw;
  try {
    return new Date(parsed).toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return raw;
  }
}

/**
 * Escape a string for safe HTML attribute / text insertion.
 * Works in both browser and Node (jsdom).
 */
function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
