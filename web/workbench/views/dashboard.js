/** The Dashboard: deploying sites and apps, and the behind-the-scenes side of Faraday.
 *
 * The App is for projects and talking to Faraday. Everything here is about what runs
 * around them: devices that host what was built, scheduled jobs, services, helpers and
 * usage. Every number comes from the server; when it has not answered, the page says so.
 */

import { escapeAttr, escapeHtml } from "../ui.js";
import { logUnitNames, renderLogs } from "./system.js";
import { renderMcp } from "./mcp.js";
import { renderPlugins } from "./plugins.js";
import { renderConnectors } from "./connectors.js";
import { renderKnowledge } from "./knowledge.js";
import { renderAutonomy } from "./autonomy.js";
import { renderScreen } from "./screen.js";
import { renderTasks } from "./tasks.js";
import { renderJournal } from "./journal.js";

export const DASHBOARD_SECTIONS = Object.freeze([
  ["overview", "Overview", "display"],
  ["journal", "Journal", "file-lines"],
  ["tasks", "Tasks", "list-check"],
  ["deploy", "Deploy", "globe"],
  ["automations", "Jobs", "clock"],
  ["team", "Team", "network-wired"],
  ["usage", "Usage", "gauge-high"],
  ["system", "System", "server"],
  ["mcp", "MCP", "terminal"],
  ["plugins", "Plugins", "plug"],
  ["connectors", "Connectors", "plug-circle-plus"],
  ["skills", "Skills", "code"],
  ["autonomy", "Autonomy", "bolt"],
  ["screen", "Screen", "eye"],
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

function safeHref(url) {
  const text = String(url || "").trim();
  return /^https?:\/\/[^\s"'<>]+$/i.test(text) ? text : "";
}

function _renderMorningBriefCard(morningBrief) {
  if (!morningBrief || typeof morningBrief !== "object") {
    return "";
  }
  const text = String(morningBrief.text || "").trim();
  const status = String(morningBrief.status || "").trim();
  const draftCount = morningBrief.counts?.drafts ?? 0;
  if (!text && !status && !(draftCount > 0)) {
    return "";
  }
  const draftLabel = draftCount > 0
    ? `Drafts prepared: ${escapeHtml(String(draftCount))} (unsent until approved)`
    : "No drafts generated";
  const summaryHtml = (text || status)
    .split("\n")
    .slice(0, 4)
    .map((line) => escapeHtml(line))
    .join("<br>");
  return `<section class="fa-dash-card">
    <h2>Morning Brief</h2>
    <p class="fa-dash-quiet">${summaryHtml}</p>
    <p class="fa-dash-quiet">${draftLabel}</p>
  </section>`;
}

function formatBytes(raw) {
  const n = Number(raw);
  if (!Number.isFinite(n) || n < 0) return "0 B";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function renderSiteCard(site, rename = null) {
  const serve = site?.serve || {};
  const repo = site?.repo || {};
  const liveHref = safeHref(serve.public_url) || safeHref(serve.local_url);
  const githubHref = safeHref(repo.github_url);
  const statusWord = serve.live
    ? `Live${serve.http_status ? ` · HTTP ${serve.http_status}` : ""}`
    : site.dev_server
      ? "Dev App"
      : site.designable
        ? "Ready to preview"
        : "Workspace";
  const statusTone = serve.live ? "ok" : site.designable ? "warn" : "muted";
  const latency = serve.latency_ms !== null && serve.latency_ms !== undefined ? `${serve.latency_ms} ms` : "";
  const renaming = Boolean(rename && rename.path === site.path);
  const unitInfo = [serve.unit_name, serve.port ? `:${serve.port}` : "", latency].filter(Boolean).join(" · ");
  const repoInfo = repo.is_git
    ? `${repo.branch || "HEAD"}${repo.dirty ? ` · ${repo.changes} changed` : " · clean"}`
    : "no git repo";

  return `<article class="fa-site-card" data-site-path="${escapeAttr(site.path || "")}">
    <div class="fa-site-card-head">
      <div class="fa-site-card-title">
        ${renaming
          ? `<span class="fa-site-rename" role="group" aria-label="Rename ${escapeAttr(site.name || "site")}">
              <input type="text" class="fa-site-rename-input" data-site-rename-input data-site-path="${escapeAttr(site.path || "")}" value="${escapeAttr(rename.value ?? site.name ?? "")}" maxlength="80" autocomplete="off" aria-label="Display name">
              <button type="button" class="fa-app-primary" data-action="site-rename-save" data-site-path="${escapeAttr(site.path || "")}">Save</button>
              <button type="button" class="fa-dash-btn" data-action="site-rename-cancel">Cancel</button>
              <small class="fa-dash-quiet">Only the name shown here changes. The folder is not renamed.</small>
            </span>`
          : `<button type="button" class="fa-site-title-btn" data-action="open-site-studio" data-site-path="${escapeAttr(site.path || "")}"><strong>${escapeHtml(site.name || "Untitled")}</strong></button>
              <button type="button" class="fa-site-rename-btn" data-action="site-rename" data-site-path="${escapeAttr(site.path || "")}" aria-label="Rename ${escapeAttr(site.name || "site")}" title="Rename">Rename</button>`}
        <span class="fa-site-kind">${escapeHtml(site.kind === "hosted-site" ? "Hosted Site" : site.kind === "registered-site" ? "Registered Site" : "App / Site")}</span>
      </div>
      ${stateBadge(statusWord, statusTone)}
    </div>
    <p class="fa-site-path" title="${escapeAttr(site.path || "")}">${escapeHtml(site.path || "")}${site.label && site.folder ? ` <span class="fa-dash-quiet">(folder ${escapeHtml(site.folder)})</span>` : ""}</p>
    <div class="fa-site-meta-grid">
      <span class="fa-site-meta-item"><strong>Live address:</strong> ${escapeHtml(unitInfo || (site.dev_server?.command || "Static HTML preview"))}</span>
      <span class="fa-site-meta-item"><strong>Version:</strong> ${escapeHtml(repoInfo)}</span>
    </div>
    <div class="fa-site-card-actions">
      <button type="button" class="fa-app-primary fa-site-edit-btn" data-action="open-site-studio" data-site-path="${escapeAttr(site.path || "")}">Design &amp; Prompt</button>
      ${githubHref ? `<a href="${escapeAttr(githubHref)}" target="_blank" rel="noopener noreferrer" class="fa-dash-btn fa-site-ext-link">GitHub</a>` : ""}
      ${liveHref ? `<a href="${escapeAttr(liveHref)}" target="_blank" rel="noopener noreferrer" class="fa-dash-btn fa-site-ext-link">Visit Site</a>` : ""}
    </div>
  </article>`;
}

function renderOrdersCard(ordersData) {
  if (!ordersData || !ordersData.available) {
    const detail = ordersData?.detail || "Checking order book…";
    return `<section class="fa-dash-card">
      <h2>Orders</h2>
      <p class="fa-dash-quiet">${escapeHtml(detail)}</p>
    </section>`;
  }
  const counts = Object.entries(ordersData.counts || {})
    .map(([status, count]) => `<span class="fa-site-pill"><strong>${escapeHtml(status)}:</strong> ${escapeHtml(String(count))}</span>`)
    .join("");
  const recent = rows(ordersData.recent);
  const rowsHtml = recent.length
    ? `<table class="fa-dash-table"><thead><tr><th>ID</th><th>Status</th><th>Item</th><th>Channel</th></tr></thead><tbody>${recent.map((row) =>
        `<tr><td>${escapeHtml(row.id || "—")}</td><td>${stateBadge(row.status || "—", row.status === "done" ? "ok" : "warn")}</td><td>${escapeHtml(row.item || "—")}</td><td>${escapeHtml(row.channel || "—")}</td></tr>`,
      ).join("")}</tbody></table>`
    : '<p class="fa-dash-quiet">No orders recorded yet.</p>';
  return `<section class="fa-dash-card">
    <h2>Orders</h2>
    <p class="fa-dash-line"><strong>Open:</strong> ${escapeHtml(String(ordersData.open_count ?? 0))}${ordersData.time_to_ship_hours ? ` · Avg ship ${escapeHtml(String(ordersData.time_to_ship_hours))} h` : ""}</p>
    ${counts ? `<div class="fa-site-pill-row">${counts}</div>` : ""}
    ${rowsHtml}
  </section>`;
}

function renderActivityCard(activity, snapshot, showDevTools = false) {
  const http = activity?.http || snapshot?.site?.http || {};
  const pubHttp = activity?.public_http || snapshot?.site?.public_http || {};
  const unit = activity?.unit || snapshot?.site?.unit || {};
  const ifaces = rows(activity?.netdev?.interfaces || snapshot?.network?.netdev?.interfaces)
    .filter((i) => i?.name && i.name !== "lo")
    .slice(0, 4);
  const logs = rows(activity?.recent_logs).slice(-5);
  const trafficHtml = showDevTools
    ? (ifaces.length
      ? `<table class="fa-dash-table"><thead><tr><th>Interface</th><th>Downloaded</th><th>Uploaded</th></tr></thead><tbody>${ifaces.map((ifc) =>
          `<tr><td>${escapeHtml(ifc.name)}</td><td>${escapeHtml(formatBytes(ifc.rx_bytes))}</td><td>${escapeHtml(formatBytes(ifc.tx_bytes))}</td></tr>`,
        ).join("")}</tbody></table>`
      : '<p class="fa-dash-quiet">Waiting for interface traffic counters…</p>')
    : "";
  return `<section class="fa-dash-card">
    <h2>Site Activity &amp; Serves</h2>
    <div class="fa-site-pill-row">
      <span class="fa-site-pill"><strong>Local:</strong> ${escapeHtml(http.ok ? `HTTP ${http.status} (${http.ms} ms)` : http.error || "offline")}</span>
      <span class="fa-site-pill"><strong>Public:</strong> ${escapeHtml(pubHttp.ok ? `HTTPS ${pubHttp.status} (${pubHttp.ms} ms)` : pubHttp.error || "not verified")}</span>
      <span class="fa-site-pill"><strong>Unit:</strong> ${escapeHtml(unit.active || "—")}${unit.pid ? ` · pid ${unit.pid}` : ""}</span>
    </div>
    ${trafficHtml}
    ${logs.length ? `<pre class="fa-site-log-tail">${escapeHtml(logs.join("\n"))}</pre>` : ""}
  </section>`;
}

function renderVpnNetworkCard(network, snapshot) {
  const ts = network?.tailscale || snapshot?.network?.tailscale || {};
  const tunnel = network?.tunnel || snapshot?.network?.tunnel || {};
  const wg = network?.wireguard || snapshot?.network?.wireguard || {};
  const listeners = rows(network?.listeners || snapshot?.network?.listeners?.rows)
    .filter((l) => l?.port)
    .slice(0, 6);
  const ingress = rows(tunnel?.ingress?.hostnames).join(", ");
  return `<section class="fa-dash-card">
    <h2>VPN &amp; Network</h2>
    <div class="fa-site-kv">
      <div><strong>Tailscale VPN:</strong> ${stateBadge(ts.available ? (ts.online ? "Online" : String(ts.backend_state || "Idle")) : "Unavailable", ts.online ? "ok" : "muted")} ${escapeHtml(ts.self ? `${ts.self}${ts.peers !== undefined ? ` · ${ts.peers} peers` : ""}` : ts.detail || "")}</div>
      <div><strong>Cloudflare Tunnel:</strong> ${stateBadge(tunnel.active ? "Active" : String(tunnel.state || "Off"), tunnel.active ? "ok" : "muted")} ${escapeHtml(ingress || tunnel.public_url || "")}</div>
      <div><strong>WireGuard:</strong> ${escapeHtml(wg.available ? `${rows(wg.interfaces).length} interface(s)` : wg.detail || "Not installed")}</div>
    </div>
    ${listeners.length
      ? `<p class="fa-dash-quiet"><strong>Open ports:</strong> ${escapeHtml(listeners.map((l) => `${l.port}${l.process ? ` (${l.process})` : ""}`).join(" · "))}</p>`
      : ""}
  </section>`;
}

export function renderDashboardOverview({ snapshot = null, snapshotError = "", setup = null, setupError = "", errors = null, automations = null, devices = null, sitesData = null, sitesError = "", timeLeftLabel = "", siteRename = null, morningBrief = null, showDevTools = false } = {}) {
  const effectiveSetupError = String(setupError || errors?.setup || "");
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
    kpi("Helpers ready", setup ? `${ready} / ${helperRows.length}` : effectiveSetupError ? "Unavailable" : checking, !setup && effectiveSetupError ? "Could not check" : ""),
    kpi("Scheduled jobs on", automations ? `${enabledJobs} / ${jobs.length}` : checking),
    kpi("Devices online", devices ? String(onlineDevices) : "Not checked", devices ? "" : "Open Deploy to check"),
    kpi("Computer time left", timeLeftLabel || checking),
  ].join("");
  const needs = snapshot || setup ? attention(snapshot, setup) : [];
  const needsHtml = needs.length
    ? `<ul class="fa-dash-attention">${needs.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
    : snapshot && setup
      ? '<p class="fa-dash-quiet">Nothing needs you right now.</p>'
      : !setup && effectiveSetupError
        ? `<p class="fa-dash-error" role="alert">${escapeHtml(effectiveSetupError)}</p><div class="fa-dash-actions"><button type="button" class="fa-dash-btn" data-action="dashboard-refresh">Retry</button></div>`
        : '<p class="fa-dash-quiet">Checking services and helpers…</p>';

  const sites = rows(sitesData?.sites);
  const telemetry = sitesData?.telemetry || {};
  const orders = telemetry.orders;
  const hasOrders = Boolean(
    orders?.available &&
      (rows(orders.recent).length ||
        Object.values(orders.counts || {}).some((n) => Number(n) > 0)),
  );
  const showOrders = showDevTools === true || hasOrders;
  const showNetwork = showDevTools === true;
  const websitesHtml = sites.length
    ? `<div class="fa-sites-grid">${sites.map((site) => renderSiteCard(site, siteRename)).join("")}</div>`
    : sitesData
      ? '<p class="fa-dash-quiet">No websites or apps found yet. Create a site project from the sidebar to see it here.</p>'
      : '<p class="fa-dash-quiet">Discovering websites, git repos, and live serves…</p>';

  return `<section class="fa-dash-page fa-dash-overview" aria-label="Dashboard overview">
    ${header("Dashboard", "Websites & apps, live serves, jobs and helpers.",
      '<button type="button" class="fa-dash-btn" data-action="dashboard-refresh">Refresh</button>')}
    ${snapshotError ? `<p class="fa-dash-error" role="alert">${escapeHtml(snapshotError)}</p>` : ""}
    ${sitesError ? `<p class="fa-dash-error" role="alert">${escapeHtml(sitesError)}</p>` : ""}
    <div class="fa-dash-kpis">${kpis}</div>
    <section class="fa-dash-card">
      <div class="fa-dash-card-head">
        <h2>Websites &amp; Apps</h2>
        <span class="fa-dash-quiet">Click any box to edit visually with click &amp; drag or modify with a prompt.</span>
      </div>
      ${websitesHtml}
    </section>
    <div class="fa-dash-telemetry-grid">
      ${renderActivityCard(telemetry.activity, snapshot, showNetwork)}
      ${showOrders ? renderOrdersCard(orders) : ""}
      ${showNetwork ? renderVpnNetworkCard(telemetry.network, snapshot) : ""}
    </div>
    <section class="fa-dash-card">
      <h2>Needs attention</h2>
      ${needsHtml}
    </section>
    ${_renderMorningBriefCard(morningBrief)}
  </section>`;
}

export function renderDashboardMcp(props = {}) {
  return `<section class="fa-dash-page fa-dash-mcp fa-dash-workbench" aria-label="MCP">${renderMcp(props)}</section>`;
}

export function renderDashboardPlugins(props = {}) {
  return `<section class="fa-dash-page fa-dash-plugins fa-dash-workbench" aria-label="Plugins">${renderPlugins(props)}</section>`;
}

export function renderDashboardConnectors(props = {}) {
  const catalog = props.connectors || props.catalog || null;
  return `<section class="fa-dash-page fa-dash-connectors fa-dash-workbench" aria-label="Connectors">${renderConnectors({ ...props, catalog })}</section>`;
}

export function renderDashboardSkills(props = {}) {
  return `<section class="fa-dash-page fa-dash-skills fa-dash-workbench" aria-label="Skills">${renderKnowledge(props)}</section>`;
}

export function renderDashboardAutonomy(props = {}) {
  return `<section class="fa-dash-page fa-dash-autonomy fa-dash-workbench" aria-label="Autonomy">${renderAutonomy(props)}</section>`;
}

export function renderDashboardScreen(props = {}) {
  return `<section class="fa-dash-page fa-dash-screen fa-dash-workbench" aria-label="Screen">${renderScreen(props)}</section>`;
}

export function renderDashboardTasks(props = {}) {
  return `<section class="fa-dash-page fa-dash-tasks fa-dash-workbench" aria-label="Tasks">${renderTasks(props)}</section>`;
}

export function renderDashboardJournal(props = {}) {
  return `<section class="fa-dash-page fa-dash-journal fa-dash-workbench" aria-label="Journal">${renderJournal(props)}</section>`;
}

function stateBadge(word, tone) {
  return `<span class="fa-dash-badge fa-dash-badge--${escapeAttr(tone)}">${escapeHtml(word)}</span>`;
}

function fmtChecked(value) {
  const t = Date.parse(value || "");
  return Number.isFinite(t) ? new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
}

/** One warning with a known fix gets a button; one without gets plain how-to text. */
function renderCheckRow(row, fixPlan, busy, fixBusyId) {
  const id = String(row?.id || "");
  const tone = row?.state === "bad" ? "bad" : row?.state === "ok" ? "ok" : "warn";
  const planning = fixPlan && fixPlan.id === id;
  const rowBusy = busy && fixBusyId === id;
  let action = "";
  if (row?.fix) {
    action = planning
      ? ""
      : `<button type="button" class="fa-dash-btn" data-action="system-fix-plan" data-check-id="${escapeAttr(id)}"${busy ? " disabled" : ""}>${rowBusy ? '<span class="fa-spinner" aria-hidden="true"></span> Checking…' : "Fix it"}</button>`;
  } else if (row?.how_to) {
    action = `<p class="fa-check-howto"><strong>How to fix</strong> ${escapeHtml(row.how_to)}</p>`;
  }
  const plan = planning
    ? `<div class="fa-check-plan" role="group" aria-label="What Faraday will do">
        <strong>What Faraday will do</strong>
        <ol>${(Array.isArray(fixPlan.steps) ? fixPlan.steps : []).map((step) => `<li>${escapeHtml(step)}</li>`).join("")}</ol>
        <div class="fa-dash-actions">
          <button type="button" class="fa-app-primary" data-action="system-fix-confirm" data-check-id="${escapeAttr(id)}"${busy ? " disabled" : ""}>${busy ? '<span class="fa-spinner" aria-hidden="true"></span> Working…' : "Do it"}</button>
          <button type="button" class="fa-dash-btn" data-action="system-fix-cancel"${busy ? " disabled" : ""}>Cancel</button>
        </div>
      </div>`
    : "";
  return `<li class="fa-check fa-check--${tone}" data-check-id="${escapeAttr(id)}">
    <div class="fa-check-head">${stateBadge(tone === "bad" ? "Problem" : tone === "ok" ? "Fine" : "Warning", tone)} <strong>${escapeHtml(row?.label || id)}</strong></div>
    <p class="fa-dash-quiet">${escapeHtml(row?.detail || "")}</p>
    ${action}${plan}
  </li>`;
}

function renderChecksCard(checks, fixPlan, busy, error, fixBusyId) {
  const rowsList = rows(checks?.checks);
  const when = checks?.at ? `Checked live at ${fmtChecked(checks.at)}.` : "";
  const body = !checks
    ? '<p class="fa-dash-quiet">Choose Refresh to probe accounts and model lists now.</p>'
    : rowsList.length
      ? `<ul class="fa-checks">${rowsList.map((row) => renderCheckRow(row, fixPlan, busy, fixBusyId)).join("")}</ul>`
      : '<p class="fa-dash-quiet">No warnings. Accounts and model lists look as configured.</p>';
  return `<section class="fa-dash-card">
    <h2>Warnings and fixes</h2>
    ${when ? `<p class="fa-dash-quiet">${escapeHtml(when)} Refresh asks again every time; nothing here is cached.</p>` : ""}
    ${error ? `<p class="fa-dash-error" role="alert">${escapeHtml(error)}</p>` : ""}
    ${body}
  </section>`;
}

export function renderDashboardSystem({
  snapshot = null,
  snapshotError = "",
  setup = null,
  setupError = "",
  errors = null,
  checks = null,
  checksBusy = false,
  checksError = "",
  fixPlan = null,
  fixBusyId = "",
  systemSubtab = "status",
  logs = null,
  logsUnit = "",
  logsLoading = false,
  logsError = "",
} = {}) {
  const effectiveSetupError = String(setupError || errors?.setup || "");
  const subtab = systemSubtab === "logs" ? "logs" : "status";
  const subtabsHtml = `<div class="fa-jobs-subtabs" role="tablist" aria-label="System views">
    <button type="button" role="tab" id="fa-system-tab-status" class="fa-connections-tab${subtab === "status" ? " is-active" : ""}" data-action="system-subtab" data-subtab="status" aria-selected="${subtab === "status"}" aria-controls="fa-system-panel-status">Services &amp; Checks</button>
    <button type="button" role="tab" id="fa-system-tab-logs" class="fa-connections-tab${subtab === "logs" ? " is-active" : ""}" data-action="system-subtab" data-subtab="logs" aria-selected="${subtab === "logs"}" aria-controls="fa-system-panel-logs">Logs</button>
  </div>`;
  if (subtab === "logs") {
    const logsMarkup = renderLogs({
      logs,
      loading: logsLoading,
      error: logsError,
      unit: logsUnit,
      units: logUnitNames(snapshot, logsUnit),
      snapshotError,
    });
    return `<section class="fa-dash-page fa-dash-system" aria-label="System">
      ${header("System", "Faraday's services, helpers, and unit journal logs.",
        `<button type="button" class="fa-dash-btn" data-action="dashboard-refresh"${logsLoading ? " disabled" : ""}>${logsLoading ? "Reading" : "Refresh"}</button>`)}
      ${subtabsHtml}
      <div id="fa-system-panel-logs" class="fa-dash-workbench" role="tabpanel" aria-labelledby="fa-system-tab-logs">${logsMarkup}</div>
    </section>`;
  }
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
      `<button type="button" class="fa-dash-btn" data-action="dashboard-refresh"${checksBusy ? " disabled" : ""}>${checksBusy ? "Checking" : "Refresh"}</button>`)}
    ${subtabsHtml}
    <div id="fa-system-panel-status" role="tabpanel" aria-labelledby="fa-system-tab-status">
    ${snapshotError ? `<p class="fa-dash-error" role="alert">${escapeHtml(snapshotError)}</p>` : ""}
    ${renderChecksCard(checks, fixPlan, checksBusy, checksError, fixBusyId)}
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
        : effectiveSetupError
          ? `<p class="fa-dash-error" role="alert">${escapeHtml(effectiveSetupError)}</p><div class="fa-dash-actions"><button type="button" class="fa-dash-btn" data-action="dashboard-refresh">Retry</button></div>`
          : '<p class="fa-dash-quiet">Checking helpers…</p>'}
    </section>
    </div>
  </section>`;
}

export function renderDashboardDeploy(devicesPanel, remotePanel = "") {
  return `<section class="fa-dash-page fa-dash-deploy fa-dash-workbench" aria-label="Deploy">
    ${header("Deploy", "Put a project on another device as a website or app, and see what each device is hosting.")}
    ${devicesPanel}
    ${remotePanel}
  </section>`;
}

export function renderDashboardUsage(usagePanel) {
  return `<section class="fa-dash-page fa-dash-usage" aria-label="Usage">
    ${header("Usage", "Computer time, quotas and recent activity.")}
    ${usagePanel}
  </section>`;
}

export function renderDashboardTeam(treeMarkup) {
  return `<section class="fa-dash-page fa-dash-team" aria-label="Team">
    ${header("Team", "Who reports to whom, what each role runs on, and who it hands work to.")}
    ${treeMarkup}
  </section>`;
}

const ADVANCED_SECTION_IDS = new Set(["mcp", "connectors", "skills", "autonomy", "screen"]);

export function renderDashboardNav(section, icon, showDevTools = false) {
  const current = dashboardSection(section);
  const devTools = typeof showDevTools === "object" && showDevTools !== null
    ? Boolean(showDevTools.showDevTools)
    : Boolean(showDevTools);
  const renderBtn = ([id, label, glyph]) =>
    `<button type="button" class="fa-sidebar-nav-btn${id === current ? " is-active" : ""}" data-action="dashboard-section" data-section="${id}">${icon(glyph)} <span>${escapeHtml(label)}</span></button>`;
  const primary = DASHBOARD_SECTIONS.filter(([id]) => !ADVANCED_SECTION_IDS.has(id));
  const advanced = DASHBOARD_SECTIONS.filter(([id]) => ADVANCED_SECTION_IDS.has(id));
  const showAdvanced = devTools || ADVANCED_SECTION_IDS.has(current);
  const toggleBtn = `<button type="button" class="fa-sidebar-import-link" data-action="toggle-dev-tools" aria-expanded="${showAdvanced ? "true" : "false"}">${devTools ? "Hide" : "Show"}</button>`;
  const advancedGroup = `<div class="fa-dash-nav-group" data-dash-nav-group="advanced">
    <div class="fa-sidebar-section-label"><span>Advanced</span>${toggleBtn}</div>
    ${showAdvanced ? advanced.map(renderBtn).join("") : ""}
  </div>`;
  return `${primary.map(renderBtn).join("")}${advancedGroup}`;
}
