/** The Dashboard: deploying sites and apps, and the behind-the-scenes side of Faraday.
 *
 * The App is for projects and talking to Faraday. Everything here is about what runs
 * around them: devices that host what was built, scheduled jobs, services, helpers and
 * usage. Every number comes from the server; when it has not answered, the page says so.
 */

import { escapeAttr, escapeHtml } from "../ui.js";

export const DASHBOARD_SECTIONS = Object.freeze([
  ["overview", "Overview", "display"],
  ["deploy", "Deploy", "globe"],
  ["automations", "Automations", "clock"],
  ["system", "System", "server"],
  ["usage", "Usage", "gauge-high"],
]);

const SECTION_IDS = DASHBOARD_SECTIONS.map(([id]) => id);

export function dashboardSection(value) {
  return SECTION_IDS.includes(value) ? value : "overview";
}

function rows(value) {
  return Array.isArray(value) ? value : [];
}

function services(snapshot) {
  return rows(snapshot?.units?.runtime);
}

function helpers(setup) {
  return rows(setup?.helpers);
}

function kpi(label, value, detail = "") {
  return `<div class="fa-dash-kpi">
    <span class="fa-dash-kpi-label">${escapeHtml(label)}</span>
    <strong class="fa-dash-kpi-value">${escapeHtml(value)}</strong>
    ${detail ? `<span class="fa-dash-kpi-detail">${escapeHtml(detail)}</span>` : ""}
  </div>`;
}

function header(title, subtitle, actions = "") {
  return `<header class="fa-dash-header">
    <div>
      <h1>${escapeHtml(title)}</h1>
      <p class="fa-dash-subtitle">${escapeHtml(subtitle)}</p>
    </div>
    ${actions ? `<div class="fa-dash-actions">${actions}</div>` : ""}
  </header>`;
}

const STATE_WORDS = Object.freeze({
  ready: "Ready",
  resting: "Resting",
  needs_sign_in: "Needs sign-in",
  not_installed: "Not installed",
  not_scriptable: "Unavailable",
  blocked: "Unavailable",
});

/** What needs the owner: stopped services and helpers that cannot work right now. */
function attention(snapshot, setup) {
  const items = [];
  for (const row of services(snapshot)) {
    if (row?.active && row.active !== "active") {
      items.push(`${row.name}: ${row.active}`);
    }
  }
  for (const row of helpers(setup)) {
    if (row?.state === "resting" || row?.state === "needs_sign_in") {
      items.push(`${row.name}: ${row.reason || STATE_WORDS[row.state]}`);
    }
  }
  return items;
}

export function renderDashboardOverview({ snapshot = null, snapshotError = "", setup = null, automations = null, devices = null, timeLeftLabel = "" } = {}) {
  const units = services(snapshot);
  const running = units.filter((row) => row?.active === "active").length;
  const helperRows = helpers(setup);
  const ready = helperRows.filter((row) => row?.state === "ready").length;
  const jobs = rows(automations?.rows);
  const enabledJobs = jobs.filter((row) => row?.enabled === true).length;
  const onlineDevices = rows(devices?.devices).filter((row) => row?.online).length;
  const checking = "Checking";
  const kpis = [
    kpi("Services running", snapshot ? `${running} / ${units.length}` : checking),
    kpi("Helpers ready", setup ? `${ready} / ${helperRows.length}` : checking),
    kpi("Scheduled jobs on", automations ? `${enabledJobs} / ${jobs.length}` : checking),
    kpi("Devices online", devices ? String(onlineDevices) : "Not checked", devices ? "" : "Open Deploy to check"),
    kpi("Computer time left", timeLeftLabel || checking),
  ].join("");
  const needs = snapshot || setup ? attention(snapshot, setup) : [];
  const needsHtml = needs.length
    ? `<ul class="fa-dash-attention">${needs.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
    : snapshot && setup
      ? '<p class="fa-dash-quiet">Nothing needs you right now.</p>'
      : '<p class="fa-dash-quiet">Checking services and helpers…</p>';
  return `<section class="fa-dash-page fa-dash-overview" aria-label="Dashboard overview">
    ${header("Dashboard", "What runs around your projects: hosting, scheduled jobs, services and helpers.")}
    ${snapshotError ? `<p class="fa-dash-error" role="alert">${escapeHtml(snapshotError)}</p>` : ""}
    <div class="fa-dash-kpis">${kpis}</div>
    <section class="fa-dash-card">
      <h2>Needs attention</h2>
      ${needsHtml}
    </section>
  </section>`;
}

function stateBadge(word, tone) {
  return `<span class="fa-dash-badge fa-dash-badge--${escapeAttr(tone)}">${escapeHtml(word)}</span>`;
}

export function renderDashboardSystem({ snapshot = null, snapshotError = "", setup = null } = {}) {
  const units = services(snapshot);
  const daemon = snapshot?.daemon && typeof snapshot.daemon === "object" ? snapshot.daemon : null;
  const serviceRows = units.map((row) => {
    const active = String(row?.active || "not reported");
    const tone = active === "active" ? "ok" : active === "failed" ? "bad" : "muted";
    return `<tr>
      <td>${escapeHtml(row?.name || "")}</td>
      <td>${stateBadge(active, tone)}</td>
      <td>${escapeHtml(row?.next_run || "—")}</td>
      <td>${escapeHtml(row?.service_result || "—")}</td>
    </tr>`;
  }).join("");
  const helperRows = helpers(setup).map((row) => {
    const word = STATE_WORDS[row?.state] || "Unavailable";
    const tone = row?.state === "ready" ? "ok" : row?.state === "resting" || row?.state === "needs_sign_in" ? "warn" : "muted";
    return `<tr>
      <td>${escapeHtml(row?.name || "")}</td>
      <td>${stateBadge(word, tone)}</td>
      <td>${escapeHtml(row?.state === "ready" ? "" : row?.reason || "")}</td>
    </tr>`;
  }).join("");
  const worker = daemon
    ? `<p class="fa-dash-line">Background worker: ${stateBadge(String(daemon.state || "not reported"), daemon.state === "running" ? "ok" : "muted")}${
        daemon.last_tick_at ? ` <span class="fa-dash-quiet">last checked in ${escapeHtml(daemon.last_tick_at)}</span>` : ""
      }${daemon.last_error ? ` <span class="fa-dash-error">${escapeHtml(daemon.last_error)}</span>` : ""}</p>`
    : "";
  return `<section class="fa-dash-page fa-dash-system" aria-label="System">
    ${header("System", "Faraday's services and the helpers it hands work to, as they are right now.",
      '<button type="button" class="fa-dash-btn" data-action="dashboard-refresh">Refresh</button>')}
    ${snapshotError ? `<p class="fa-dash-error" role="alert">${escapeHtml(snapshotError)}</p>` : ""}
    <section class="fa-dash-card">
      <h2>Services</h2>
      ${worker}
      ${snapshot
        ? units.length
          ? `<table class="fa-dash-table"><thead><tr><th>Service</th><th>State</th><th>Next run</th><th>Last result</th></tr></thead><tbody>${serviceRows}</tbody></table>`
          : '<p class="fa-dash-quiet">No services reported.</p>'
        : '<p class="fa-dash-quiet">Checking services…</p>'}
    </section>
    <section class="fa-dash-card">
      <h2>Helpers</h2>
      ${setup
        ? helperRows
          ? `<table class="fa-dash-table"><thead><tr><th>Helper</th><th>State</th><th>Why</th></tr></thead><tbody>${helperRows}</tbody></table>`
          : '<p class="fa-dash-quiet">No helpers configured.</p>'
        : '<p class="fa-dash-quiet">Checking helpers…</p>'}
    </section>
  </section>`;
}

export function renderDashboardDeploy(devicesPanel) {
  return `<section class="fa-dash-page fa-dash-deploy" aria-label="Deploy">
    ${header("Deploy", "Put a project on another device as a website or app, and see what each device is hosting.")}
    ${devicesPanel}
  </section>`;
}

export function renderDashboardUsage(usagePanel) {
  return `<section class="fa-dash-page fa-dash-usage" aria-label="Usage">
    ${header("Usage", "Computer time, quotas and recent activity.")}
    ${usagePanel}
  </section>`;
}

export function renderDashboardNav(section, icon) {
  const current = dashboardSection(section);
  return DASHBOARD_SECTIONS.map(([id, label, glyph]) =>
    `<button type="button" class="fa-sidebar-nav-btn${id === current ? " is-active" : ""}" data-action="dashboard-section" data-section="${id}">${icon(glyph)} <span>${escapeHtml(label)}</span></button>`,
  ).join("");
}
