import {
  emptyState,
  escapeAttr,
  escapeHtml,
  fmtTime,
  icon,
  sectionCard,
} from "../ui.js";

function unitRuntime(snapshot) {
  return Array.isArray(snapshot?.units?.runtime) ? snapshot.units.runtime : [];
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
