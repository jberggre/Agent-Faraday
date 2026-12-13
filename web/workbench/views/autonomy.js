import { escapeAttr, escapeHtml, fmtCount, fmtTime, icon, sectionCard } from "../ui.js";

// The facets core knows; a status that lists more (a pack adds its own) wins.
const FACETS = ["code", "finance", "marketing", "infra", "general"];
const PAUSE_CHOICES = ["30m", "2h", "8h"];

function minutes(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "—";
  if (value < 3600) return `${Math.round(value / 60)} min`;
  return `${(value / 3600).toFixed(value % 3600 === 0 ? 0 : 1)} h`;
}

function gateLabel(status) {
  if (!status) return "unknown";
  if (status.paused) return "paused by owner";
  if (status.allowed === true) return "ready";
  return String(status.reason || "held");
}

function gateTone(status) {
  if (!status) return "muted";
  if (status.paused) return "warn";
  return status.allowed === true ? "ok" : "warn";
}

function facetRows(facets = []) {
  const rows = Array.isArray(facets) ? facets : [];
  if (!rows.length) return `<p class="fw-empty-inline">No facet coverage was reported.</p>`;
  return `<div class="fw-table-wrap"><table class="fw-table"><thead><tr>
      <th scope="col">Facet</th><th scope="col">Covered</th><th scope="col">Goals</th>
      <th scope="col">Weight</th><th scope="col">Scorable</th>
    </tr></thead><tbody>${rows
      .map(
        (row) => `<tr>
          <td><strong>${escapeHtml(row.facet)}</strong>${row.facet === row.focus ? " · focused" : ""}</td>
          <td><span class="fw-badge fw-badge--${row.covered ? "ok" : "muted"}">${row.covered ? "yes" : "none"}</span></td>
          <td>${(row.goals || []).map((id) => `<code>${escapeHtml(id)}</code>`).join(" ") || "—"}</td>
          <td>${escapeHtml(String(row.weight ?? 0))}</td>
          <td>${fmtCount(row.scorable ?? 0)}</td>
        </tr>`
      )
      .join("")}</tbody></table></div>`;
}

function lastRun(status) {
  const run = status?.last_run;
  if (!run || typeof run !== "object") return `<p class="fw-muted">No autonomous run has been recorded yet.</p>`;
  return `<dl class="fw-kv">
    <dt>At</dt><dd>${escapeHtml(fmtTime(run.at))}</dd>
    <dt>Duration</dt><dd>${escapeHtml(String(run.duration_s ?? "—"))} s</dd>
    <dt>GPU temperature</dt><dd>${run.temp_c === null || run.temp_c === undefined ? "not measured" : `${escapeHtml(String(run.temp_c))} °C`}</dd>
    <dt>Over budget</dt><dd>${run.over_budget ? "yes" : "no"}</dd>
    <dt>Counted as a break</dt><dd>${run.bad ? "yes" : "no"}</dd>
  </dl>`;
}

export function renderAutonomy({ status = null, loading = false, error = "", busy = false, notice = "" } = {}) {
  const facets = Array.isArray(status?.facets) ? status.facets : [];
  const facetNames = facets.length ? facets.map((row) => String(row.facet)) : FACETS;
  const focus = String(status?.focus || "");
  const covered = facets.filter((row) => row.covered).length;
  const stats = `<div class="fw-stat-grid">
      <div class="fw-stat"><strong>${escapeHtml(minutes(status?.cadence_s))}</strong><span>planning cadence</span></div>
      <div class="fw-stat"><strong><span class="fw-badge fw-badge--${gateTone(status)}">${escapeHtml(gateLabel(status))}</span></strong><span>gate</span></div>
      <div class="fw-stat"><strong>${fmtCount(status?.streak ?? 0)}</strong><span>break streak</span></div>
      <div class="fw-stat"><strong>${fmtCount(status?.runs ?? 0)}</strong><span>recorded runs</span></div>
      <div class="fw-stat"><strong>${escapeHtml(covered)} / ${escapeHtml(facets.length || 0)}</strong><span>facets covered</span></div>
    </div>
    <p class="fw-muted">Next plan: ${escapeHtml(fmtTime(status?.next_plan_at))} · last run: ${escapeHtml(
      fmtTime(status?.last_run?.at)
    )} · goals mode: ${escapeHtml(status?.goals_mode || "—")} · owner asks: ${fmtCount(status?.owner_open ?? 0)}</p>`;

  const controls = `<form id="fw-autonomy-controls" class="fw-form-grid">
      <label>Focus facet
        <select name="facet" id="fw-focus-facet">
          <option value="">least attended (automatic)</option>
          ${facetNames.map((name) => `<option value="${escapeAttr(name)}"${name === focus ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}
        </select>
      </label>
      <label>Pause duration
        <select name="duration" id="fw-pause-duration">
          ${PAUSE_CHOICES.map((value) => `<option value="${value}"${value === "2h" ? " selected" : ""}>${escapeHtml(value)}</option>`).join("")}
        </select>
      </label>
      <div class="fw-form-actions fw-form-wide fw-inline-actions">
        <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="autonomy-focus"${busy ? " disabled" : ""}>${icon("crosshairs")} Set focus</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="autonomy-pause"${busy ? " disabled" : ""}>${icon("pause")} Pause planning</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="autonomy-resume"${busy ? " disabled" : ""}>${icon("play")} Resume</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="autonomy-plan"${busy ? " disabled" : ""}>${icon("bolt")} Force a plan</button>
      </div>
      <p class="fw-muted fw-form-wide">A forced plan runs the same gated path as the daemon: quiet hours, an active break or an owner pause still hold it. Facet coverage rotates work across the business instead of re-reading one shelf.</p>
    </form>`;

  let content;
  if (!status && loading) {
    content = `<p class="fw-muted">Reading the cadence…</p>`;
  } else {
    content = `${
      error ? `<div class="fw-inline-alert fw-inline-alert--bad" role="alert"><strong>Request failed.</strong> <span>${escapeHtml(error)}</span></div>` : ""
    }${notice ? `<div class="fw-inline-alert fw-inline-alert--ok" role="status"><strong>Done.</strong> <span>${escapeHtml(notice)}</span></div>` : ""}
      ${status ? sectionCard("Cadence", stats, { meta: status.at ? `read ${fmtTime(status.at)}` : "" }) : ""}
      ${sectionCard("Steer", controls, { meta: status?.paused ? "paused" : "owner controls" })}
      ${sectionCard(
        "Break ladder",
        `${lastRun(status)}<p class="fw-muted">Backoff after an overspent or hot run: ${(status?.backoff_s || [])
          .map((value) => escapeHtml(minutes(value)))
          .join(" → ") || "—"}. One clean run clears the streak.</p>
        <p class="fw-muted">Quiet hours: ${(status?.quiet_hours || []).map((value) => `<code>${escapeHtml(value)}</code>`).join(" ") || "none declared"}</p>`,
        { meta: `streak ${fmtCount(status?.streak ?? 0)}` }
      )}
      ${sectionCard("Facet coverage", facetRows(facets), { wide: true, meta: `${covered} covered` })}`;
  }

  return `<div class="fw-page">
    <header class="fw-page-head">
      <div><p class="fw-eyebrow">Scheduled background work</p><h1>Autonomy</h1><p class="fw-muted">Control how often Faraday runs background planning rounds, when it pauses to save budget or cool down, and which area it focuses on next.</p></div>
      <div class="fw-page-actions"><button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div>
    </header>
    <p class="fw-muted">Faraday can check in on your goals on a schedule without prompting. Safety gates pause background runs during quiet hours, when your GPU gets warm, or when a run goes over budget.</p>
    ${content}
  </div>`;
}
