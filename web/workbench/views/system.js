import { SECTION_LABELS } from "../router.js";
import {
  emptyState,
  escapeAttr,
  escapeHtml,
  fmtCount,
  fmtTime,
  icon,
  sectionCard,
  statusBadge,
} from "../ui.js";

// The shop pack adds the site database panels. The page works without it.
const shop = await import("./shop.js").catch(() => null);

const NOT_CONNECTED = {
  agents: "The control service exposes an agent roster, but this workbench view is not wired to it yet. Nothing is shown rather than pretending the roster is live.",
  providers: "Provider health is not connected to this workbench yet. Nothing is shown rather than duplicating a stale provider panel.",
};

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function rowsOf(value) {
  return Array.isArray(value?.rows) ? value.rows : [];
}

function unitRuntime(snapshot) {
  return Array.isArray(snapshot?.units?.runtime) ? snapshot.units.runtime : [];
}

function sectionNote(value, fallback) {
  if (value?.available === false) return value.detail || fallback;
  if (typeof value?.detail === "string" && value.detail && value.available !== true) return value.detail;
  return fallback;
}

function sourceMeta(value) {
  const at = value?.at ? `read ${fmtTime(value.at)}` : "";
  return `${at}${value?.stale ? `${at ? " · " : ""}cached` : ""}`;
}

function cell(value) {
  if (value && typeof value === "object" && Object.hasOwn(value, "html")) return value.html;
  if (value === null || value === undefined || value === "") return "—";
  return escapeHtml(value);
}

function kv(rows) {
  return `<dl class="fw-kv">${rows
    .filter((row) => Array.isArray(row) && row.length >= 2 && row[1] !== null && row[1] !== undefined)
    .map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd>${cell(value)}</dd>`)
    .join("")}</dl>`;
}

function table(headers, rows, empty) {
  if (!rows.length) return `<p class="fw-empty-inline">${escapeHtml(empty)}</p>`;
  return `<div class="fw-table-wrap"><table class="fw-table"><thead><tr>${headers
    .map((header) => `<th scope="col">${escapeHtml(header)}</th>`)
    .join("")}</tr></thead><tbody>${rows
    .map((row) => `<tr>${row.map((value) => `<td>${cell(value)}</td>`).join("")}</tr>`)
    .join("")}</tbody></table></div>`;
}

function link(url, label = url) {
  if (!url) return "not configured";
  const target = String(url);
  if (!/^https?:\/\//i.test(target)) return escapeHtml(target);
  return `<a href="${escapeAttr(target)}" target="_blank" rel="noopener">${escapeHtml(label)}</a>`;
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner read-only view</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(error) {
  return error
    ? `<div class="fw-inline-alert" role="alert"><strong>Read failed.</strong> <span>${escapeHtml(
        error
      )}</span><button type="button" class="fw-btn fw-btn--small" data-action="refresh">Try again</button></div>`
    : "";
}

function staleSnapshot(snapshot) {
  return snapshot?.site?.stale || snapshot?.network?.stale || snapshot?.units?.stale || false;
}

function fallbackState({ title, detail, snapshot, loading, error, body }) {
  if (snapshot) return `${alertBox(error)}${body}`;
  if (loading) {
    return emptyState("Reading the host…", "The control service is returning the same read-only snapshot the owner sees in the terminal.");
  }
  return `${alertBox(error)}${emptyState(
    error ? "The host snapshot is unavailable" : `No ${title.toLowerCase()} snapshot yet`,
    error ? "The read failed; no values are being guessed. Try again when the control service is reachable." : detail
  )}`;
}

function statusForUnit(unit) {
  if (!unit) return statusBadge("unknown");
  return statusBadge(unit.active || "unknown");
}

function httpCell(http) {
  if (!http || typeof http !== "object") return "not checked";
  if (http.ok) return { html: statusBadge(http.status ? `HTTP ${http.status}` : "answering") };
  return { html: `<span class="fw-badge fw-badge--bad">${escapeHtml(http.error || "not answering")}</span>` };
}

function tlsCell(tls) {
  if (!tls || typeof tls !== "object") return "not checked";
  if (tls.ok === null || tls.ok === undefined) return tls.detail || "not applicable";
  if (tls.ok) return { html: statusBadge(tls.detail || "valid") };
  return { html: `<span class="fw-badge fw-badge--bad">${escapeHtml(tls.detail || "check failed")}</span>` };
}

function fmtBytes(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = number;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return `${size >= 10 || index === 0 ? Math.round(size) : size.toFixed(1)} ${units[index]}`;
}

function scheduleLabel(declared) {
  const cadence = object(declared?.cadence);
  const tier = typeof declared?.cadence === "string" ? declared.cadence : cadence.tier;
  const timed = ["daily_light", "weekly_heavy", "on_demand"].includes(tier);
  const when = declared?.schedule || (tier === "cron" ? cadence.on_calendar : timed ? cadence.at : cadence.interval) || cadence.at;
  if (!tier && !when) return "schedule not reported";
  return [tier, when].filter(Boolean).join(" · ");
}

export function logUnitNames(snapshot, selected = "") {
  const names = [];
  const add = (name) => {
    if (name && !names.includes(name)) names.push(name);
  };
  const declared = Array.isArray(snapshot?.units?.declared) ? snapshot.units.declared : [];
  for (const row of declared) add(row.name);
  for (const row of unitRuntime(snapshot)) add(row.name);
  if (selected) add(selected);
  return names;
}

export function resolveLogUnit(snapshot, selected = "") {
  const units = logUnitNames(snapshot);
  if (!units.length) return "";
  return selected && units.includes(selected) ? selected : units[0];
}

export function syncLogsSelection(state) {
  const next = resolveLogUnit(state.snapshot, state.logsUnit);
  if (next !== state.logsUnit) {
    state.logsUnit = next;
    state.logs = null;
    state.logsError = "";
  }
  return next;
}

export function ensureLogsSelection(state, { load, render, force = false }) {
  if (state.logsLoading || !state.snapshot) return false;
  const unit = syncLogsSelection(state);
  if (!unit) {
    render();
    return false;
  }
  if (!force && state.logs?.requested_unit === unit && !state.logsError) {
    render();
    return false;
  }
  load(unit, force);
  return true;
}

export function renderWebsite({ snapshot = null, loading = false, error = "", sub = "" }) {
  const site = object(snapshot?.site);
  const unit = object(site.unit);
  const process = object(site.process);
  const declared = object(site.declared);
  const extra = shop
    ? shop.websitePanels(site, { kv, table, sectionNote, sectionCard, fmtCount, escapeHtml })
    : null;
  const alignment = Array.isArray(site.alignment) ? site.alignment : [];
  const data = snapshot && Object.keys(site).length ? snapshot : null;
  const isStore = sub === "store";
  const storeMissingCard = isStore && !extra
    ? sectionCard("Store", '<p class="fw-muted">No store add-on is enabled for this workspace.</p>')
    : "";
  const cards = data
    ? (isStore
      ? `${extra?.dataCard || storeMissingCard}${sectionCard(
          extra?.healthTitle || "Site health",
          `${kv([
            ["Public URL", { html: link(site.public_url) }],
            ["Local URL", { html: link(site.url) }],
            ["Unit", unit.name || "—"],
            ["Unit state", { html: statusForUnit(unit) }],
            ["PID", unit.pid || process.pid || null],
            ["Listener", `${process.bind || "—"}:${process.port ?? "—"}`],
            ["Socket", { html: process.listening ? statusBadge("listening") : statusBadge("not listening") }],
            ["HTTP", httpCell(site.http)],
            ["TLS", tlsCell(site.public_tls)],
            ["Unit file", unit.file_state || null],
          ])}${extra?.healthNote || ""}`,
          { meta: sourceMeta(snapshot.site) }
        )}`
      : `${sectionCard(
          extra?.healthTitle || "Site health",
          `${kv([
            ["Public URL", { html: link(site.public_url) }],
            ["Local URL", { html: link(site.url) }],
            ["Unit", unit.name || "—"],
            ["Unit state", { html: statusForUnit(unit) }],
            ["PID", unit.pid || process.pid || null],
            ["Listener", `${process.bind || "—"}:${process.port ?? "—"}`],
            ["Socket", { html: process.listening ? statusBadge("listening") : statusBadge("not listening") }],
            ["HTTP", httpCell(site.http)],
            ["TLS", tlsCell(site.public_tls)],
            ["Unit file", unit.file_state || null],
          ])}${extra?.healthNote || ""}`,
          { meta: sourceMeta(snapshot.site) }
        )}${extra?.dataCard || ""}${sectionCard(
          "Declared site",
          declared.name
            ? `${kv([
                ["Description", declared.description || null],
                ["Working directory", declared.cwd || null],
                ["Command", Array.isArray(declared.command) ? declared.command.join(" ") : null],
                ["Schedule", scheduleLabel(declared)],
                ["Environment keys", Array.isArray(declared.env_keys) ? declared.env_keys.join(", ") : null],
                ["Template override", declared.template_dir || null],
              ])}<p class="fw-muted">Environment values are not requested by this view.</p>`
            : `<p class="fw-empty-inline">The snapshot did not include a declared site unit.</p>`
        )}${sectionCard(
          "Alignment",
          alignment.length
            ? `<ul class="fw-alert-list">${alignment.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
            : `<p class="fw-muted">${declared.name ? "No config/unit alignment warnings were reported." : "Alignment cannot be checked without a declared site unit."}</p>`
        )}`)
    : "";
  const body = data
    ? `<div class="fw-page-grid">${cards}</div>`
    : "";
  return `<div class="fw-page">${pageHeader(
    isStore ? "Store" : "Website",
    shop?.WEBSITE_DETAIL || "The live site process and the unit declaration, read from the host.",
    data ? sourceMeta(data.site) : ""
  )}<nav class="fw-inline-actions" aria-label="Website views"><button type="button" class="fw-btn fw-btn--small${!isStore ? " is-active" : ""}" data-action="navigate" data-hash="#/website"${!isStore ? ' aria-current="page"' : ""}>Website</button><button type="button" class="fw-btn fw-btn--small${isStore ? " is-active" : ""}" data-action="navigate" data-hash="#/website/store"${isStore ? ' aria-current="page"' : ""}>Store</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/website/knowledge">Knowledge</button></nav>${fallbackState({
    title: isStore ? "Store" : "Website",
    detail: "The control service did not return a site section. Nothing is being invented.",
    snapshot: data,
    loading,
    error,
    body,
  })}</div>`;
}

export function renderNetwork({ snapshot = null, loading = false, error = "" }) {
  const network = object(snapshot?.network);
  const tunnel = object(network.tunnel);
  const ingress = object(tunnel.ingress);
  const listeners = object(network.listeners);
  const interfaces = object(network.interfaces);
  const routes = object(network.routes);
  const dns = object(network.dns);
  const netdev = object(network.netdev);
  const tailscale = object(network.tailscale);
  const listenerRows = rowsOf(listeners).map((row) => [
    row.port,
    row.bind,
    row.exposure,
    row.process,
    row.pid,
  ]);
  const interfaceRows = rowsOf(interfaces).map((row) => {
    const addresses = Array.isArray(row.addresses) ? row.addresses.join(", ") : row.addresses;
    const noLink = String(row.state || "").toLowerCase() === "down" && !String(addresses || "").trim();
    return [
      row.name,
      { html: statusBadge(noLink ? "no link" : row.state || "unknown") },
      addresses,
    ];
  });
  const trafficRows = (Array.isArray(netdev.interfaces) ? netdev.interfaces : []).map((row) => [
    row.name,
    fmtBytes(row.rx_bytes),
    row.rx_bps === null || row.rx_bps === undefined ? "—" : `${fmtBytes(row.rx_bps)}/s`,
    fmtBytes(row.tx_bytes),
    row.tx_bps === null || row.tx_bps === undefined ? "—" : `${fmtBytes(row.tx_bps)}/s`,
  ]);
  const data = snapshot && Object.keys(network).length ? snapshot : null;
  const body = data
    ? `<div class="fw-page-grid">
        ${sectionCard(
          "Tunnel",
          `${sectionNote(network, "") ? `<p class="fw-inline-alert">${escapeHtml(sectionNote(network, ""))}</p>` : ""}${kv([
            ["Unit", tunnel.unit || null],
            ["State", { html: statusBadge(tunnel.active ? tunnel.state || "active" : tunnel.state || "inactive") }],
            ["Public URL", { html: link(tunnel.public_url) }],
            ["Public HTTP", httpCell(tunnel.public_http)],
            [
              "Ingress",
              ingress.available
                ? (Array.isArray(ingress.hostnames) ? ingress.hostnames.join(", ") : null)
                : ingress.detail || "no config",
            ],
            ["Detail", tunnel.detail || null],
          ])}`,
          { meta: sourceMeta(snapshot.network) }
        )}
        ${sectionCard(
          "VPN · Tailscale",
          kv([
            ["Installed", tailscale.available ? { html: statusBadge("yes") } : { html: statusBadge("no") }],
            ["Backend", tailscale.backend_state || null],
            ["This node", tailscale.self || null],
            ["Peers", tailscale.peers],
            ["MagicDNS", tailscale.magic_dns || null],
            ["Detail", tailscale.detail || null],
          ]),
          { meta: tailscale.available ? "reported by tailscale" : "unavailable" }
        )}
        ${sectionCard(
          "Listening ports",
          `${sectionNote(listeners, "") ? `<p class="fw-muted">${escapeHtml(sectionNote(listeners, ""))}</p>` : ""}${table(
            ["Port", "Bind", "Exposure", "Process", "PID"],
            listenerRows,
            "No listening sockets were reported."
          )}`
        )}
        ${sectionCard(
          "Interfaces",
          `${sectionNote(interfaces, "") ? `<p class="fw-muted">${escapeHtml(sectionNote(interfaces, ""))}</p>` : ""}${table(
            ["Name", "State", "Addresses"],
            interfaceRows,
            "No network interfaces were reported."
          )}`
        )}
        ${sectionCard(
          "Routes & DNS",
          `${routes.default ? `<p class="fw-code">${escapeHtml(routes.default)}</p>` : ""}${kv([
            ["Nameservers", Array.isArray(dns.nameservers) ? dns.nameservers.join(", ") : null],
            ["Search", Array.isArray(dns.search) ? dns.search.join(", ") : null],
          ])}${sectionNote(routes, "") ? `<p class="fw-muted">${escapeHtml(sectionNote(routes, ""))}</p>` : ""}`
        )}
        ${sectionCard(
          "Traffic",
          `${sectionNote(netdev, "") ? `<p class="fw-muted">${escapeHtml(sectionNote(netdev, ""))}</p>` : ""}${table(
            ["Interface", "RX", "RX rate", "TX", "TX rate"],
            trafficRows,
            "No interface counters were reported."
          )}`
        )}
      </div>`
    : "";
  return `<div class="fw-page">${pageHeader(
    "Network",
    "Tunnel, bind addresses, VPN state and the interfaces the host actually reports.",
    data ? sourceMeta(data.network) : ""
  )}${fallbackState({
    title: "Network",
    detail: "The control service did not return a network section. Nothing is being invented.",
    snapshot: data,
    loading,
    error,
    body,
  })}</div>`;
}

export function renderDaemons({ snapshot = null, loading = false, error = "" }) {
  const daemon = object(snapshot?.daemon);
  const units = object(snapshot?.units);
  const processes = object(snapshot?.processes);
  const holder = object(daemon.lock_holder);
  const drift = object(units.drift);
  const declared = Array.isArray(units.declared) ? units.declared : [];
  const byName = new Map(declared.map((row) => [row.name, row]));
  const runtimeRows = unitRuntime(snapshot).map((row) => [
    row.name,
    row.managed_unit || row.unit,
    { html: statusBadge(row.active) },
    row.pid,
    row.next_run ? fmtTime(row.next_run) : "—",
    row.service_result || "—",
    byName.get(row.name) ? scheduleLabel(byName.get(row.name)) : "not reported",
  ]);
  const processRows = rowsOf(processes)
    .slice(0, 20)
    .map((row) => [row.pid, row.ppid, row.etime, row.comm, row.cwd, row.args]);
  const data = snapshot && (Object.keys(daemon).length || Object.keys(units).length) ? snapshot : null;
  const body = data
    ? `<div class="fw-page-grid">
        ${sectionCard(
          "Daemon",
          kv([
            ["State", { html: statusBadge(daemon.state || "unknown") }],
            ["PID", daemon.pid],
            ["Lock holder", holder.alive ? `pid ${holder.pid}` : "not held"],
            ["Loops / ticks", `${daemon.loops ?? "—"} / ${daemon.ticks ?? "—"}`],
            ["Last tick", daemon.last_tick_at ? fmtTime(daemon.last_tick_at) : null],
            ["Next tick", daemon.next_tick_at ? fmtTime(daemon.next_tick_at) : null],
            ["Paused until", daemon.paused_until ? fmtTime(daemon.paused_until) : null],
            ["Last error", daemon.last_error || null],
            ["Stop marker", daemon.stop_file || null],
          ]),
          { meta: sourceMeta(snapshot.daemon) }
        )}
        ${sectionCard(
          "Declared units",
          `${
            drift.ok === false
              ? `<div class="fw-inline-alert" role="alert"><strong>Unit drift.</strong> ${escapeHtml(
                  drift.detail || "The declaration and installed units differ."
                )}</div>`
              : drift.ok === true
                ? `<p class="fw-muted">Declaration and installed unit files agree.</p>`
                : ""
          }${sectionNote(units, "") ? `<p class="fw-muted">${escapeHtml(sectionNote(units, ""))}</p>` : ""}${table(
            ["Daemon", "Unit", "State", "PID", "Next", "Result", "Schedule"],
            runtimeRows,
            "No declared units were reported."
          )}`,
          { meta: sourceMeta(snapshot.units) }
        )}
        ${sectionCard(
          "Processes",
          `${sectionNote(processes, "") ? `<p class="fw-muted">${escapeHtml(sectionNote(processes, ""))}</p>` : ""}${table(
            ["PID", "PPID", "Age", "Command", "CWD", "Args"],
            processRows,
            "No matching processes were reported."
          )}${
            rowsOf(processes).length > processRows.length
              ? `<p class="fw-muted">Showing ${processRows.length} of ${rowsOf(processes).length} reported processes.</p>`
              : ""
          }`,
          { meta: sourceMeta(snapshot.processes) }
        )}
      </div>`
    : "";
  return `<div class="fw-page">${pageHeader(
    "Daemons",
    "The daemon lock, declared unit states, schedules and host processes.",
    data ? sourceMeta(data.units) : ""
  )}${fallbackState({
    title: "Daemons",
    detail: "The control service did not return a daemon or unit section. Nothing is being invented.",
    snapshot: data,
    loading,
    error,
    body,
  })}</div>`;
}

export function renderLogs({
  logs = null,
  loading = false,
  error = "",
  unit = "",
  units = [],
  snapshotLoading = false,
  snapshotError = "",
} = {}) {
  const options = units.length ? units : logUnitNames(null, unit);
  const meta = logs?.at ? `read ${fmtTime(logs.at)}` : "";
  const selected = unit || options[0] || "";
  const body = !options.length && !loading && !error && !logs
    ? snapshotLoading
      ? emptyState("Reading the host…", "Checking which services are set up on this computer.")
      : snapshotError
        ? `${alertBox(snapshotError)}${emptyState(
            "The host snapshot is unavailable",
            "The read failed; no values are being guessed. Try again when the control service is reachable."
          )}`
        : emptyState("No services", "No services are set up on this computer.")
    : `<div class="fw-log-toolbar">
      <label for="fw-log-unit">Unit</label>
      <select id="fw-log-unit">${options
        .map(
          (name) =>
            `<option value="${escapeAttr(name)}"${name === selected ? " selected" : ""}>${escapeHtml(name)}</option>`
        )
        .join("")}</select>
      <button type="button" id="fw-log-read" class="fw-btn fw-btn--small" data-action="load-logs" ${loading ? "disabled" : ""}>${icon(
        "rotate"
      )} Read journal</button>
      <span class="fw-card-meta">${meta ? escapeHtml(meta) : "not read yet"}</span>
    </div>${
      loading
        ? `<p class="fw-empty-inline">Reading journal lines for ${escapeHtml(selected)}…</p>`
        : error
          ? `<div class="fw-inline-alert" role="alert"><strong>Journal unavailable.</strong> ${escapeHtml(
              error
            )}</div>`
          : logs
            ? `<pre class="fw-code fw-log" aria-label="Journal lines for ${escapeAttr(selected)}">${escapeHtml(
                logs.text || "No journal lines returned for this unit."
              )}</pre>`
            : emptyState("Journal not read yet", "Choose a unit and read the journal. This only runs journalctl; it changes nothing.")
    }`;
  return `<div class="fw-page">${pageHeader(
    "Logs",
    "Recent systemd journal lines for a declared Faraday unit, read on demand.",
    meta
  )}${sectionCard("Journal", body, { wide: true })}</div>`;
}

export function renderNotConnected(name) {
  const label = SECTION_LABELS[name] || "Section";
  return `<div class="fw-page">${pageHeader(
    label,
    "This section is deliberately empty until a real owner-facing data source is wired."
  )}<div class="fw-empty"><span class="fw-badge fw-badge--muted">not connected yet</span><h3>${escapeHtml(
    label
  )} is not connected</h3><p>${escapeHtml(NOT_CONNECTED[name] || "This section has no live view yet. Nothing is faked.")}</p></div></div>`;
}

export function renderSettings({ preferences = null, error = "" }) {
  const prefs = object(preferences);
  return `<div class="fw-page">${pageHeader(
    "Settings",
    "The preferences this owner already saved. Editing remains in Customize."
  )}${alertBox(error)}${sectionCard(
    "Workbench preferences",
    preferences
      ? `${kv([
          ["Wallpaper", prefs.wallpaper || "off"],
          ["Reduced motion", prefs.reduced_motion ? "on" : "off"],
          ["Sidebar sections", Array.isArray(prefs.sidebar) ? prefs.sidebar.length : null],
          ["Home widgets", Array.isArray(prefs.home_widgets) ? prefs.home_widgets.length : null],
        ])}<p class="fw-muted">These values come from the same saved preference document the Customize page edits.</p><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/customize">Open Customize</button>`
      : `<p class="fw-empty-inline">Preferences have not loaded yet.</p>`
  )}</div>`;
}
