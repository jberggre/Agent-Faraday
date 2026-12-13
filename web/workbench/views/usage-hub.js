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
  const paidState = row.state === "ready"
    ? "Ready"
    : row.state === "problem"
      ? "Needs attention"
      : row.state === "unknown"
        ? "Not checked"
        : row.state || "Not checked";
  return `<tr data-usage-id="${escapeAttr(id)}">
    <td><strong>${escapeHtml(row.label || id)}</strong>${row.window ? ` <small>${escapeHtml(row.window)}</small>` : ""}</td>
    <td>${escapeHtml(paid ? paidState : remaining(row))}</td>
    <td>${reset}</td>
    <td><small>${how}</small>${detail}</td>
    <td>${button}</td>
  </tr>`;
}

const REASONS = {
  startup: "when Faraday started",
  timer: "on the timer",
  asked: "when you pressed Check now",
  "stalling and running low and pacing": "because a helper looked stalled, low or due for a pacing read",
};
const VERDICTS = { push: "use more", keep: "on pace", hold: "ease off", spent: "used up" };

function renderMonitor(monitor, busy) {
  if (!monitor) return "";
  if (!monitor.enabled) {
    return '<section class="fa-usage-monitor" data-usage-monitor><p class="fa-app-dash-empty">The usage monitor is off. Turn it on in Settings, Usage monitor.</p></section>';
  }
  const s = monitor.settings || {};
  const reason = REASONS[monitor.last_reason] || monitor.last_reason || "";
  const last = monitor.last_check
    ? `Last check ${escapeHtml(when(monitor.last_check))}${reason ? `, ${escapeHtml(reason)}` : ""}.`
    : "Not checked yet.";
  const checked = Array.isArray(monitor.checked) && monitor.checked.length
    ? ` It reads ${escapeHtml(monitor.checked.join(", "))}.`
    : " No helper it can read is connected yet.";
  const smart = s.check_when_stalled_or_low
    ? `While a helper is running, it checks again if one looks stalled or low, at most once every ${escapeHtml(String(s.min_minutes_between_checks))} min.`
    : "It does not check again on its own while helpers run.";
  const timer = s.auto_ping ? `Timer checks are on, every ${escapeHtml(String(s.auto_ping_every_min))} min.` : "Timer checks are off.";
  const pace = monitor.pace && Object.keys(monitor.pace).length
    ? `<ul>${Object.entries(monitor.pace).map(([name, p]) => `<li><strong>${escapeHtml(name)}</strong> ${escapeHtml(VERDICTS[p.verdict] || p.verdict)}: ${escapeHtml(p.reason || "")}</li>`).join("")}</ul>`
    : "";
  const pacing = s.use_all_paid_usage
    ? `<p>Use all paid usage is on, so Faraday picks paid cloud helpers more often when their allowance would otherwise go unused before it resets.</p>${pace}`
    : "<p>Use all paid usage is off.</p>";
  const button = `<button type="button" class="fa-app-secondary" data-action="usage-check"${busy === "monitor" ? " disabled" : ""}>${busy === "monitor" ? "Checking" : "Check now"}</button>`;
  return `<section class="fa-usage-monitor" data-usage-monitor>
    <p><strong>Usage monitor</strong> is built in and starts with Faraday. A check reads each provider's usage page and spends no tokens. ${button}</p>
    <p><small>${last}${checked} ${smart} ${timer}</small></p>
    ${pacing}
  </section>`;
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
    ? `<p class="fa-app-dash-error" role="status"><strong>CodeMode monitor:</strong> ${escapeHtml(hub.codemode.reason)}. ${escapeHtml(hub.codemode.how_to || "")}</p>`
    : "";
  const table = rows.length
    ? `<div class="fa-table-wrap"><table class="fa-dash-table"><thead><tr><th scope="col">Provider</th><th scope="col">Remaining</th><th scope="col">Resets</th><th scope="col">Status &amp; updates</th><th scope="col"><span class="fa-sr-only">Action</span></th></tr></thead><tbody>${rows.map((row) => renderRow(row, busy)).join("")}</tbody></table></div>`
    : '<p class="fa-app-dash-empty">No providers are connected yet.</p>';
  return `${error ? `<p class="fa-app-dash-error" role="alert">${escapeHtml(error)}</p>` : ""}${renderMonitor(hub.monitor, busy)}${widget}${table}`;
}
