import { escapeAttr, escapeHtml } from "../ui.js";

function when(value) {
  const t = Date.parse(value || "");
  if (!Number.isFinite(t)) return "";
  return new Date(t).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function remaining(row) {
  if (row.remaining_text) return row.remaining_text;
  if (typeof row.remaining_percent === "number") return `${Math.round(row.remaining_percent)}% left`;
  return row.state === "problem" ? "problem" : "not known";
}

function renderRow(row, busy) {
  const id = String(row.id || "");
  const paid = row.check_cost === "paid";
  const checked = row.checked_at ? `Checked ${escapeHtml(when(row.checked_at))}` : "Not checked yet";
  const how = paid
    ? `${checked}. Refresh asks it one tiny question, which uses a little of its allowance.`
    : `Updates by itself. ${row.checked_at ? checked : ""}`;
  const button = paid && row.can_refresh
    ? `<button type="button" class="fa-app-secondary" data-action="usage-refresh" data-provider="${escapeAttr(id)}"${busy === id ? " disabled" : ""}>${busy === id ? "Asking" : "Refresh"}</button>`
    : "";
  const reset = row.resets_at ? `resets ${escapeHtml(when(row.resets_at) || row.resets_at)}` : "";
  const detail = row.detail && !(paid && row.state !== "problem") ? `<small class="fa-app-dash-empty">${escapeHtml(row.detail)}</small>` : "";
  return `<tr data-usage-id="${escapeAttr(id)}">
    <td><strong>${escapeHtml(row.label || id)}</strong>${row.window ? ` <small>${escapeHtml(row.window)}</small>` : ""}</td>
    <td>${escapeHtml(paid ? (row.state === "ready" ? "ready" : row.state || "unknown") : remaining(row))}</td>
    <td>${reset}</td>
    <td><small>${how}</small>${detail}</td>
    <td>${button}</td>
  </tr>`;
}

/**
 * Every provider's allowance with its refresh policy. Free sources update by themselves; a check that
 * costs tokens or quota shows the last value and time, and runs only from its Refresh button.
 */
export function renderUsageHub(hub, { busy = "", error = "" } = {}) {
  if (!hub || hub.ok === false) {
    return `<p class="fa-app-dash-empty">${escapeHtml(error || "Provider usage has not loaded yet.")}</p>`;
  }
  const rows = Array.isArray(hub.rows) ? hub.rows : [];
  const widget = hub.codemode && hub.codemode.ok === false && hub.codemode.reason && hub.codemode.reason !== "off"
    ? `<p class="fa-app-dash-error" role="status"><strong>CodeMode:</strong> ${escapeHtml(hub.codemode.reason)}. ${escapeHtml(hub.codemode.how_to || "")}</p>`
    : "";
  const table = rows.length
    ? `<div class="fa-table-wrap"><table class="fa-dash-table"><thead><tr><th scope="col">Provider</th><th scope="col">Left</th><th scope="col">Reset</th><th scope="col">How it is kept fresh</th><th scope="col"><span class="fa-sr-only">Action</span></th></tr></thead><tbody>${rows.map((row) => renderRow(row, busy)).join("")}</tbody></table></div>`
    : '<p class="fa-app-dash-empty">No providers are connected yet.</p>';
  return `${error ? `<p class="fa-app-dash-error" role="alert">${escapeHtml(error)}</p>` : ""}${widget}${table}`;
}
