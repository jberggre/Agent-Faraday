/** The Automations page: Faraday's scheduled jobs, with Run now and run history. Read-only apart from Run now. */

import { escapeAttr, escapeHtml, fmtTime, icon } from "../ui.js";

export function formatAutomationSchedule(row) {
  const cadence = row?.cadence && typeof row.cadence === "object" ? row.cadence : {};
  const tier = typeof row?.cadence === "string" ? row.cadence : String(cadence.tier || "");
  if (tier === "continuous") return "Continuous service";
  if (tier === "daily_light") return `Daily${cadence.at ? ` · ${cadence.at}` : ""}`;
  if (tier === "weekly_heavy") return `Weekly${cadence.at ? ` · ${cadence.at}` : ""}`;
  if (tier === "interval") return `Every ${cadence.interval || "15min"}`;
  if (tier === "cron") return `Cron · ${cadence.on_calendar || "custom"}`;
  if (tier === "on_demand") return "On demand";
  return tier || "Scheduled";
}

function renderHistory(history) {
  const name = String(history?.name || "");
  if (!name) return "";
  let body = "";
  if (history.loading) {
    body = `<p class="fa-auto-muted">Loading run history for ${escapeHtml(name)}…</p>`;
  } else if (history.error) {
    body = `<p class="fa-cmd-error" role="alert">${escapeHtml(history.error)}</p>`;
  } else if (history.data?.available === false) {
    body = `<p class="fa-auto-muted">${escapeHtml(history.data.detail || "Run history is not available.")}</p>`;
  } else {
    const entries = Array.isArray(history.data?.entries) ? history.data.entries : [];
    body = entries.length
      ? `<div class="fa-cmd-logs">${entries.map((entry) => `<div class="fa-cmd-log-row">
          <span class="fa-cmd-log-time">${fmtTime(entry?.at)}</span>
          <span class="fa-cmd-log-msg">${escapeHtml(entry?.message || "Completed")}</span>
        </div>`).join("")}</div>`
      : '<p class="fa-auto-muted">No run history recorded yet.</p>';
  }
  return `<section class="fa-auto-history-card" aria-label="Automation history">
    <div class="fa-auto-create-head">
      <h2>Run history · ${escapeHtml(name)}</h2>
      <button type="button" class="fa-icon-btn" data-action="app-automation-close-history" aria-label="Close history">${icon("xmark")}</button>
    </div>
    ${body}
  </section>`;
}

function renderRow(row, busyName, historyName) {
  const name = String(row?.name || "");
  const enabled = row?.enabled === true;
  const tier = String(row?.cadence?.tier || "");
  // A continuous service is never run from here: starting it again would restart the service the App talks through.
  const runnable = enabled && tier !== "continuous";
  const unit = String(row?.unit || "");
  // What the service manager reported; never inferred from the job being switched on.
  const activeState = String(row?.runtime?.active || "not reported");
  const live = activeState === "active";
  const busy = Boolean(busyName);
  const running = busyName === name;
  const nextRun = row?.next_run ? `<span class="fa-auto-muted">Next run ${fmtTime(row.next_run)}</span>` : "";
  return `<article class="fa-auto-card${enabled ? " is-enabled" : " is-paused"}" data-automation-name="${escapeAttr(name)}">
    <div class="fa-auto-card-main">
      <div class="fa-auto-card-head">
        <div class="fa-auto-title-wrap">
          <span class="fa-cmd-status-dot${live ? " is-running" : ""}" aria-hidden="true"></span>
          <h3>${escapeHtml(name)}</h3>
          <span class="fa-cmd-kind-badge">${escapeHtml(formatAutomationSchedule(row))}</span>
        </div>
        <span class="fa-auto-state-label">${escapeHtml(enabled ? activeState : "off")}</span>
      </div>
      <p class="fa-auto-desc">${escapeHtml(row?.description || "Scheduled Faraday task.")}</p>
      ${unit ? `<code class="fa-auto-unit">${escapeHtml(unit)}</code>` : ""}
      ${nextRun}
    </div>
    <div class="fa-auto-card-actions">
      ${runnable
        ? `<button type="button" class="fa-cmd-btn fa-cmd-btn--primary" data-action="app-automation-run" data-name="${escapeAttr(name)}"${busy ? " disabled" : ""}>${icon("play")} ${running ? "Running…" : "Run now"}</button>`
        : ""}
      <button type="button" class="fa-cmd-btn fa-cmd-btn--ghost${historyName === name ? " is-active" : ""}" data-action="app-automation-history" data-name="${escapeAttr(name)}">${icon("file-lines")} History</button>
    </div>
  </article>`;
}

/**
 * data: the GET /workbench/automations answer ({ rows }); error: why it could not be read.
 * busyName: the automation being run right now; history: { name, loading, error, data }.
 */
export function renderAppAutomations({ data = null, loading = false, error = "", busyName = "", notice = "", history = null } = {}) {
  const rows = Array.isArray(data?.rows) ? data.rows : [];
  const enabledCount = rows.filter((row) => row?.enabled === true).length;
  const failed = Boolean(error) && !rows.length;

  let list = "";
  if (rows.length) {
    list = `<div class="fa-auto-list">${rows.map((row) => renderRow(row, busyName, String(history?.name || ""))).join("")}</div>`;
  } else if (loading) {
    list = '<div class="fa-cmd-empty"><p>Loading automations…</p></div>';
  } else if (!failed) {
    list = `<div class="fa-cmd-empty">
      <h3>No automations configured</h3>
      <p>Scheduled jobs that Faraday declares will be listed here.</p>
    </div>`;
  }

  const kpis = failed
    ? ""
    : `<div class="fa-cmd-kpi-strip fa-auto-kpi-strip">
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Total</span><strong class="fa-cmd-kpi-value">${rows.length}</strong></div>
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Active</span><strong class="fa-cmd-kpi-value">${enabledCount}</strong></div>
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Paused</span><strong class="fa-cmd-kpi-value">${rows.length - enabledCount}</strong></div>
    </div>`;

  return `<section class="fa-auto-page" aria-label="Automations">
    <header class="fa-cmd-header">
      <div class="fa-cmd-heading">
        <h1>Automations</h1>
        <p class="fa-cmd-subtitle">Faraday's scheduled jobs: when they run, run one now, and see what happened.</p>
      </div>
      <div class="fa-cmd-header-actions">
        <button type="button" class="fa-app-secondary" data-action="app-automation-refresh"${loading ? " disabled" : ""}>${icon("rotate")} Refresh</button>
      </div>
    </header>
    ${notice ? `<p class="fa-cmd-notice" role="status">${escapeHtml(notice)}</p>` : ""}
    ${error ? `<p class="fa-cmd-error" role="alert">${escapeHtml(error)}</p>` : ""}
    ${kpis}
    ${list}
    ${renderHistory(history)}
  </section>`;
}
