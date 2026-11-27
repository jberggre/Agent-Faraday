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

const DEFAULT_TIERS = ["continuous", "daily_light", "weekly_heavy", "interval", "on_demand", "cron"];
const TIMED_TIERS = new Set(["daily_light", "weekly_heavy", "on_demand"]);

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function rowsOf(value) {
  return Array.isArray(value?.rows) ? value.rows : [];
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

function table(headers, rows, empty) {
  if (!rows.length) return `<p class="fw-empty-inline">${escapeHtml(empty)}</p>`;
  return `<div class="fw-table-wrap"><table class="fw-table"><thead><tr>${headers
    .map((header) => `<th scope="col">${escapeHtml(header)}</th>`)
    .join("")}</tr></thead><tbody>${rows
    .map((row) => `<tr>${row.map((value) => `<td>${cell(value)}</td>`).join("")}</tr>`)
    .join("")}</tbody></table></div>`;
}

function kv(rows) {
  return `<dl class="fw-kv">${rows
    .filter((row) => Array.isArray(row) && row.length >= 2 && row[1] !== null && row[1] !== undefined)
    .map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd>${cell(value)}</dd>`)
    .join("")}</dl>`;
}

function scheduleLabel(row) {
  const cadence = object(row?.cadence);
  const tier = typeof row?.cadence === "string" ? row.cadence : cadence.tier;
  const when = tier === "cron" ? cadence.on_calendar : TIMED_TIERS.has(tier) ? cadence.at : cadence.interval;
  if (!tier && !when) return "schedule not reported";
  return [tier, when].filter(Boolean).join(" · ");
}

function enabledCell(enabled) {
  return { html: enabled ? statusBadge("enabled") : statusBadge("disabled") };
}

function journalStatus(entry) {
  if (entry.dashboard_state) return entry.dashboard_state;
  const outcome = String(entry.outcome || "").toLowerCase();
  const reason = String(entry.reason || "");
  if (
    entry.refused === true ||
    outcome === "blocked" ||
    outcome === "refused" ||
    /^desk busy:/i.test(reason)
  ) {
    return "waiting";
  }
  if (entry.ok === false) return "failed";
  if (entry.dry_run === true) return "dry";
  return entry.ok === true ? "ok" : "—";
}

export function automationRows(snapshot) {
  const runtime = Array.isArray(snapshot?.units?.runtime) ? snapshot.units.runtime : [];
  const byName = new Map(runtime.map((row) => [row.name, row]));
  const declared = Array.isArray(snapshot?.units?.declared) ? snapshot.units.declared : [];
  if (declared.length) {
    return declared.map((row) => ({ ...row, runtime: byName.get(row.name) || null }));
  }
  return runtime.map((row) => ({
    name: row.name,
    unit: row.unit,
    description: "",
    enabled: row.installed,
    cadence: "",
    runtime: row,
  }));
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner automation editor</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Automation request failed."
  }</strong> <span>${escapeHtml(message)}</span></div>`;
}

function actionButtons(row, editable, busy) {
  if (!editable) return "";
  const name = escapeAttr(row.name);
  const tier = object(row.cadence).tier;
  const runnable = row.enabled !== false && tier !== "continuous";
  return `<span class="fw-inline-actions">
    <button type="button" class="fw-btn fw-btn--small" data-action="automation-edit" data-name="${name}"${busy ? " disabled" : ""}>Edit</button>
    ${runnable ? `<button type="button" class="fw-btn fw-btn--small" data-action="automation-run" data-name="${name}"${busy ? " disabled" : ""}>Run now</button>` : ""}
    <button type="button" class="fw-btn fw-btn--small" data-action="automation-history" data-name="${name}"${busy ? " disabled" : ""}>History</button>
  </span>`;
}

function editorCard(draft, tiers, busy) {
  if (!draft) return "";
  const cadence = object(draft.cadence);
  const tier = cadence.tier || "daily_light";
  const options = (tiers.length ? tiers : DEFAULT_TIERS)
    .map((item) => `<option value="${escapeAttr(item)}"${item === tier ? " selected" : ""}>${escapeHtml(item)}</option>`)
    .join("");
  return sectionCard(
    `Edit ${draft.name}`,
    `<form id="fw-automation-form" class="fw-form-grid" data-name="${escapeAttr(draft.name)}">
      <label>Description<input name="description" value="${escapeAttr(draft.description || "")}" maxlength="300"></label>
      <label class="fw-check"><input type="checkbox" name="enabled"${draft.enabled ? " checked" : ""}> Enabled</label>
      <label>Cadence<select name="tier" id="fw-automation-tier">${options}</select></label>
      <label>Daily/weekly time<input name="at" value="${escapeAttr(cadence.at || "02:30")}" placeholder="HH:MM" pattern="[0-2][0-9]:[0-5][0-9]"></label>
      <label>Interval<input name="interval" value="${escapeAttr(cadence.interval || "15min")}" placeholder="15min"></label>
      <label>Cron OnCalendar<input name="on_calendar" value="${escapeAttr(cadence.on_calendar || "")}" placeholder="Mon..Fri *-*-* 09:00:00"></label>
      <p class="fw-muted fw-form-wide">Only the description, enabled state and cadence are editable here. Commands, working directories and environment values are never sent to this form.</p>
      <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="automation-preview"${busy ? " disabled" : ""}>Preview change</button><button type="button" class="fw-btn" data-action="automation-cancel">Cancel</button></div>
    </form>`,
    { meta: "declaration only" }
  );
}

function previewCard(preview, busy) {
  if (!preview) return "";
  const warnings = Array.isArray(preview.warnings) ? preview.warnings : [];
  return sectionCard(
    `Preview ${preview.name}`,
    `${preview.next_run ? `<p class="fw-muted">Next run from systemd: <strong>${escapeHtml(preview.next_run)}</strong></p>` : ""}
    ${warnings.map((warning) => `<p class="fw-form-warning">${escapeHtml(warning)}</p>`).join("")}
    <pre class="fw-code fw-code--diff">${escapeHtml(preview.diff || "No rendered diff.")}</pre>
    <form id="fw-automation-apply" class="fw-form-actions">
      <input type="hidden" name="preview_id" value="${escapeAttr(preview.preview_id || "")}">
      <label>Type <code>${escapeHtml(preview.confirm || "APPLY AUTOMATIONS")}</code> to apply<input name="confirm" autocomplete="off" required></label>
      <button type="submit" class="fw-btn fw-btn--danger" data-action="automation-apply"${busy ? " disabled" : ""}>Apply declaration</button>
      <button type="button" class="fw-btn" data-action="automation-cancel">Discard</button>
    </form>`,
    { meta: preview.expires_at ? `expires ${fmtTime(preview.expires_at)}` : "" }
  );
}

function historyCard(history, name, loading, error) {
  if (!name) return "";
  let body;
  if (loading) body = `<p class="fw-muted">Reading journal history for ${escapeHtml(name)}…</p>`;
  else if (error) body = `<p class="fw-form-error">${escapeHtml(error)}</p>`;
  else if (history?.available === false) body = `<p class="fw-empty-inline">${escapeHtml(history.detail || "Journal unavailable.")}</p>`;
  else {
    const rows = (Array.isArray(history?.entries) ? history.entries : []).map((entry) => [
      entry.at ? fmtTime(entry.at) : "—",
      entry.message || "—",
      entry.priority || "—",
    ]);
    body = table(["At", "Message", "Priority"], rows, "No journal entries were returned.");
  }
  return sectionCard(`History · ${name}`, body, { meta: "read-only" });
}

function workQueue(snapshot) {
  if (!snapshot) return "";
  const jobs = object(snapshot.jobs);
  const queue = object(jobs.queue);
  const owner = object(jobs.needs_owner);
  const budget = object(jobs.budget);
  const journal = rowsOf(object(snapshot.journal)).slice(-12).reverse();
  if (!Object.keys(jobs).length && !journal.length) return "";
  const queueRows = Object.entries(object(queue.counts)).map(([name, count]) => [name, fmtCount(count)]);
  const ownerRows = (Array.isArray(owner.items) ? owner.items : []).map((item) => [
    item.id || "—",
    item.title || "—",
    item.kind || "—",
    item.created_at ? fmtTime(item.created_at) : "—",
  ]);
  const journalRows = journal.map((entry) => [
    entry.at ? fmtTime(entry.at) : "—",
    entry.action || (entry.picked ? "ran" : "—"),
    entry.job || entry.picked || "—",
    entry.counts ? Object.entries(entry.counts).map(([key, value]) => `${key} ${value}`).join(" · ") : "—",
    { html: statusBadge(journalStatus(entry)) },
  ]);
  return `<div class="fw-page-grid fw-page-grid--secondary">
    ${sectionCard(
      "Work queue",
      jobs.available === false
        ? `<p class="fw-empty-inline">${escapeHtml(jobs.detail || "The work queue is unavailable.")}</p>`
        : `${table(["Class", "Jobs"], queueRows, "No queue classes were reported.")}${kv([
            ["Queue top", queue.top || null],
            ["Needs owner", owner.count ?? 0],
            ["Goal mode", jobs.goals?.mode || null],
          ])}`,
      { meta: sourceMeta(jobs) }
    )}
    ${sectionCard(
      "GPU budget",
      kv([
        ["Day", budget.day || null],
        ["Spent", budget.spent_minutes === undefined ? null : `${budget.spent_minutes} min`],
        ["Cap", budget.cap_minutes === undefined ? null : `${budget.cap_minutes} min`],
        ["Remaining", budget.remaining_minutes === undefined ? null : `${budget.remaining_minutes} min`],
      ]),
      { meta: sourceMeta(jobs) }
    )}
    ${sectionCard("Owner queue", table(["ID", "Item", "Kind", "Created"], ownerRows, "Nothing is waiting for the owner."))}
    ${sectionCard(
      "Recent work journal",
      table(["At", "Action", "Job", "Counts", "Result"], journalRows, "No work journal rows were returned."),
      { meta: sourceMeta(snapshot.journal), wide: true }
    )}
  </div>`;
}

export function renderAutomations({
  automations = null,
  loading = false,
  error = "",
  draft = null,
  preview = null,
  history = null,
  historyName = "",
  historyLoading = false,
  historyError = "",
  busy = false,
  notice = "",
  snapshot = null,
} = {}) {
  const rows = rowsOf(automations).length ? rowsOf(automations) : automationRows(snapshot);
  const editable = Array.isArray(automations?.rows);
  const tiers = Array.isArray(automations?.cadence_options) ? automations.cadence_options : DEFAULT_TIERS;
  const automationTable = table(
    ["Automation", "Schedule", "Enabled", "State", "Next run", "Actions"],
    rows.map((row) => {
      const runtime = object(row.runtime);
      return [
        row.name,
        scheduleLabel(row),
        enabledCell(row.enabled),
        { html: statusBadge(runtime.active || "not reported") },
        runtime.next_run || row.next_run ? fmtTime(runtime.next_run || row.next_run) : "—",
        { html: actionButtons(row, editable, busy) },
      ];
    }),
    editable ? "No automations are declared." : "No declared or observed units were returned."
  );
  let content;
  if (!rows.length && loading) {
    content = emptyState("Reading automations…", "The control service is reading declared units and their systemd state.");
  } else if (!rows.length && error) {
    content = `${alertBox(error)}${emptyState(
      "Automations are unavailable",
      "No values are being guessed. Try again when the control service is reachable."
    )}`;
  } else {
    content = `${alertBox(notice, "ok")}${alertBox(error)}
      ${sectionCard("Declared automations", `${automationTable}<p class="fw-muted">Run now starts the declared service unit. It never accepts a command from the browser.</p>`, {
        meta: automations?.at ? sourceMeta(automations) : "read-only snapshot",
        wide: true,
      })}
      ${editorCard(draft, tiers, busy)}
      ${previewCard(preview, busy)}
      ${historyCard(history, historyName, historyLoading, historyError)}
      ${workQueue(snapshot)}`;
  }
  return `<div class="fw-page">${pageHeader(
    "Automations",
    "Declared systemd schedules, validated calendar changes, run-now and read-only history.",
    automations?.at ? sourceMeta(automations) : sourceMeta(snapshot?.units)
  )}${content}</div>`;
}
