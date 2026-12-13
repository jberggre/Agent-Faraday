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

/** Build a model <select> from providers for an automation job. */
function modelDropdown(providers, currentValue, name = "") {
  const thisComputer = [];
  const cloud = [];

  for (const p of providers) {
    if (p.hosted) {
      cloud.push(p);
    } else {
      thisComputer.push(p);
    }
  }

  function buildOptions(group) {
    return group.flatMap((p) =>
      p.models.map((m) => {
        const disabled = !m.available ? ' disabled' : '';
        const selected = m.model === currentValue ? ' selected' : '';
        return `<option value="${escapeAttr(m.model)}"${selected}${disabled}>${escapeHtml(m.model)}</option>`;
      })
    );
  }

  const thisComputerOpts = buildOptions(thisComputer).join("\n");
  const cloudOpts = buildOptions(cloud).join("\n");

  // When no model is set, the first option is selected.
  const isEmpty = !currentValue || currentValue === "none";
  const firstOption = isEmpty
    ? `<option value="" selected>Default (routing decides)</option>`
    : `<option value="">Default (routing decides)</option>`;

  return `<select id="auto-model-${escapeAttr(name)}" class="fa-auto-model" data-action="app-automation-model" data-name="${escapeAttr(name)}" aria-label="Model for ${escapeAttr(name)}">
${firstOption}
  <optgroup label="This computer">
${thisComputerOpts}
  </optgroup>
  <optgroup label="Cloud">
${cloudOpts}
  </optgroup>
</select>`;
}

/**
 * Render a single automation row with model dropdown.
 */
export function renderRowWithModel(row, busyName, historyName, catalogue = [], gpuExempt = []) {
  const name = String(row?.name || "");
  const enabled = row?.enabled === true;
  const tier = typeof row?.cadence === "string" ? row.cadence : String(row?.cadence?.tier || "");
  // A continuous service is never run from here: starting it again would restart the service the App talks through.
  const runnable = enabled && tier !== "continuous";
  const unit = String(row?.unit || "");
  // What the service manager reported; never inferred from the job being switched on.
  const activeState = String(row?.runtime?.active || "not reported");
  const live = activeState === "active";
  const busy = Boolean(busyName);
  const running = busyName === name;
  const nextRun = row?.next_run ? `<span class="fa-auto-muted">Next run ${fmtTime(row.next_run)}</span>` : "";
  const model = row?.model || "";
  const countsGpu = !Array.isArray(gpuExempt) || !gpuExempt.includes(name);

  // Model dropdown: only for runnable jobs (not continuous, not disabled).
  let modelMarkup = "";
  if (runnable) {
    modelMarkup = `<div class="fa-auto-model-wrap">
      <label for="auto-model-${escapeAttr(name)}">Model</label>
      ${modelDropdown(catalogue, model, name)}
    </div>`;
  }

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
      <label class="fa-job-gpu-toggle" title="Toggle whether this job counts toward your daily computer time limit">
        <input type="checkbox" data-action="jobs-toggle-gpu" data-job-id="${escapeAttr(name)}"${countsGpu ? " checked" : ""}>
        <span>Count toward daily limit</span>
      </label>
      ${modelMarkup}
      ${runnable
        ? `<button type="button" class="fa-cmd-btn fa-cmd-btn--primary" data-action="app-automation-run" data-name="${escapeAttr(name)}"${busy ? " disabled" : ""}>${icon("play")} ${running ? "Running…" : "Run now"}</button>`
        : ""}
      ${tier !== "continuous"
        ? `<button type="button" class="fa-cmd-btn fa-cmd-btn--ghost" data-action="app-automation-toggle" data-name="${escapeAttr(name)}" data-enabled="${enabled ? "false" : "true"}"${busy ? " disabled" : ""}>${enabled ? "Pause" : "Enable"}</button>`
        : ""}
      <button type="button" class="fa-cmd-btn fa-cmd-btn--ghost${historyName === name ? " is-active" : ""}" data-action="app-automation-history" data-name="${escapeAttr(name)}">${icon("file-lines")} History</button>
    </div>
  </article>`;
}

function renderRow(row, busyName, historyName) {
  return renderRowWithModel(row, busyName, historyName, []);
}

/**
 * data: the GET /workbench/automations answer ({ rows }); error: why it could not be read.
 * busyName: the automation being run right now; history: { name, loading, error, data }.
 * catalogue: the providers array from GET /v1/workbench/models (for model dropdown).
 */
function renderModelPreview(mp) {
  if (!mp || !mp.preview) return mp?.error ? `<p class="fa-cmd-error" role="alert">${escapeHtml(mp.error)}</p>` : "";
  const phrase = String(mp.preview.confirm || "");
  const ready = String(mp.confirm || "").trim() === phrase && !mp.busy;
  return `<section class="fa-auto-preview" aria-label="Model change for ${escapeAttr(mp.name)}">
    <h3>Change the model for ${escapeHtml(mp.name)}</h3>
    <pre class="fa-auto-diff">${escapeHtml(mp.preview.diff || "")}</pre>
    ${mp.error ? `<p class="fa-cmd-error" role="alert">${escapeHtml(mp.error)}</p>` : ""}
    <div class="fa-auto-confirm">
      <input id="auto-confirm" type="text" autocomplete="off" value="${escapeAttr(mp.confirm || "")}" placeholder="Type ${escapeAttr(phrase)}" aria-label="Type ${escapeAttr(phrase)} to apply">
      <button type="button" class="fa-cmd-btn fa-cmd-btn--primary" data-action="app-automation-model-apply"${ready ? "" : " disabled"}>Apply</button>
      <button type="button" class="fa-cmd-btn fa-cmd-btn--ghost" data-action="app-automation-model-cancel">Cancel</button>
    </div>
  </section>`;
}

function renderCustomJobCard(job, jobRuns = []) {
  const id = String(job?.id || "");
  const countsGpu = job?.count_gpu !== false;
  const metaParts = [String(job?.schedule || "on_demand")];
  if (job?.website_url) metaParts.push(job.website_url);
  if (job?.drive_enabled) metaParts.push("Browser control");
  if (job?.walkthrough_mode) metaParts.push("Walkthrough recording");
  if (job?.observer_model) metaParts.push(`Reviewer: ${job.observer_model} (${job.gate_mode || "shadow"})`);

  const jobRunsList = Array.isArray(jobRuns) ? jobRuns : [];
  const runsForJob = jobRunsList.filter((r) => r && r.job_id === id);

  let runHistoryHtml = "";
  if (runsForJob.length) {
    const runRows = runsForJob.map((run) => {
      const statusClass = run.status === "done"
        ? "fa-cmd-status-dot is-running"
        : run.status === "blocked"
          ? "fa-cmd-error"
          : run.status === "awaiting_owner_done"
            ? "fa-auto-muted"
            : "fa-cmd-error";
      let actions = ``;
      if (run.status === "awaiting_owner_done") {
        actions = `<button type="button" class="fa-cmd-btn" data-action="job-mark-done" data-run-id="${escapeAttr(run.run_id)}">Mark done</button>`;
      }
      const statusLabel = run.status === "awaiting_owner_done" ? "Waiting for your sign-off" : (run.status || "");
      return `<div class="fa-auto-run-row">
          <span class="${statusClass}">${escapeHtml(statusLabel)}</span>
          <span>${escapeHtml(run.summary || run.detail || "")}</span>
          ${actions ? `<span class="fa-auto-run-actions">${actions}</span>` : ""}
        </div>`;
    }).join("");
    runHistoryHtml = `<div class="fa-auto-run-history">${runRows}</div>`;
  }

  return `<article class="fa-auto-card is-enabled">
    <div class="fa-auto-card-main">
      <div class="fa-auto-card-head">
        <div class="fa-auto-title-wrap">
          <span class="fa-cmd-status-dot is-running" aria-hidden="true"></span>
          <h3>${escapeHtml(job?.title || "Job")}</h3>
          <span class="fa-cmd-kind-badge">${escapeHtml(job?.kind === "day" ? "Supervised Task" : "Quick Task")}</span>
        </div>
      </div>
      <p class="fa-auto-desc">${escapeHtml(job?.prompt || "")}</p>
      <span class="fa-auto-muted">${escapeHtml(metaParts.join(" · "))}</span>
    </div>
    <div class="fa-auto-card-actions">
      <label class="fa-job-gpu-toggle" title="Toggle whether this job counts toward your daily computer time limit">
        <input type="checkbox" data-action="jobs-toggle-gpu" data-job-id="${escapeAttr(id)}"${countsGpu ? " checked" : ""}>
        <span>Count toward daily limit</span>
      </label>
      <button type="button" class="fa-cmd-btn fa-cmd-btn--primary" data-action="job-run-now" data-job-id="${escapeAttr(id)}">Run</button>
    </div>
    ${runHistoryHtml}
  </article>`;
}

export function renderAppAutomations({
  data = null,
  loading = false,
  error = "",
  busyName = "",
  notice = "",
  history = null,
  catalogue = [],
  jobsSubtab = "automations",
  jobsData = null,
  jobsError = "",
  modelPreview = null,
} = {}) {
  const subtab = ["automations", "side", "day"].includes(jobsSubtab) ? jobsSubtab : "automations";
  const rows = Array.isArray(data?.rows) ? data.rows : [];
  const sideJobs = Array.isArray(jobsData?.side_jobs) ? jobsData.side_jobs : [];
  const dayJobs = Array.isArray(jobsData?.day_jobs) ? jobsData.day_jobs : [];
  const gpuExempt = Array.isArray(jobsData?.gpu_exempt) ? jobsData.gpu_exempt : [];
  const enabledCount = rows.filter((row) => row?.enabled === true).length;
  const failed = Boolean(error) && !rows.length;

  const jobRuns = Array.isArray(jobsData?.runs) ? jobsData.runs : [];

  let list = "";
  if (subtab === "automations") {
    if (rows.length) {
      list = `<div class="fa-auto-list">${rows.map((row) => renderRowWithModel(row, busyName, String(history?.name || ""), catalogue, gpuExempt)).join("")}</div>`;
    } else if (loading) {
      list = '<div class="fa-cmd-empty"><p>Loading automations…</p></div>';
    } else if (!failed) {
      list = `<div class="fa-cmd-empty">
        <h3>No automations configured</h3>
        <p>Single-agent scheduled tasks that Faraday declares will be listed here.</p>
      </div>`;
    }
  } else if (subtab === "side") {
    list = sideJobs.length
      ? `<div class="fa-auto-list">${sideJobs.map((j) => renderCustomJobCard(j, jobRuns)).join("")}</div>`
      : !jobsData && jobsError
        ? `<p class="fa-cmd-error" role="alert">${escapeHtml(jobsError)}</p>`
        : `<div class="fa-cmd-empty"><h3>No Quick Tasks yet</h3><p>Use + New Job below to set up a quick task with a target website, browser control, or a live walkthrough session.</p></div>`;
  } else {
    list = dayJobs.length
      ? `<div class="fa-auto-list">${dayJobs.map((j) => renderCustomJobCard(j, jobRuns)).join("")}</div>`
      : !jobsData && jobsError
        ? `<p class="fa-cmd-error" role="alert">${escapeHtml(jobsError)}</p>`
        : `<div class="fa-cmd-empty"><h3>No Supervised Tasks yet</h3><p>Use + New Job below to map out longer multi-step work checked or approved by a reviewer model.</p></div>`;
  }

  const kpis = failed
    ? ""
    : `<div class="fa-cmd-kpi-strip fa-auto-kpi-strip">
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Total</span><strong class="fa-cmd-kpi-value">${rows.length}</strong></div>
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Active</span><strong class="fa-cmd-kpi-value">${enabledCount}</strong></div>
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Paused</span><strong class="fa-cmd-kpi-value">${rows.length - enabledCount}</strong></div>
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Quick Tasks</span><strong class="fa-cmd-kpi-value">${sideJobs.length}</strong></div>
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Supervised Tasks</span><strong class="fa-cmd-kpi-value">${dayJobs.length}</strong></div>
    </div>`;

  const subtabsHtml = `<div class="fa-jobs-subtabs" role="tablist" aria-label="Job types">
    <button type="button" role="tab" id="fa-jobs-tab-automations" class="fa-connections-tab${subtab === "automations" ? " is-active" : ""}" data-action="jobs-subtab" data-subtab="automations" aria-selected="${subtab === "automations"}" aria-controls="fa-jobs-panel-automations">Automations</button>
    <button type="button" role="tab" id="fa-jobs-tab-side" class="fa-connections-tab${subtab === "side" ? " is-active" : ""}" data-action="jobs-subtab" data-subtab="side" aria-selected="${subtab === "side"}" aria-controls="fa-jobs-panel-side">Quick Tasks</button>
    <button type="button" role="tab" id="fa-jobs-tab-day" class="fa-connections-tab${subtab === "day" ? " is-active" : ""}" data-action="jobs-subtab" data-subtab="day" aria-selected="${subtab === "day"}" aria-controls="fa-jobs-panel-day">Supervised Tasks</button>
  </div>`;

  const observerOpts = (Array.isArray(catalogue) ? catalogue : []).flatMap((p) =>
    (Array.isArray(p?.models) ? p.models : []).map((m) => `<option value="${escapeAttr(String(m.id || m.model))}">${escapeHtml(String(m.label || m.model))}</option>`)
  ).join("");

  const builderHtml = `<form class="fa-jobs-builder" data-action="jobs-build-prompt">
    <div class="fa-jobs-builder-head">
      <strong>Create a job</strong>
      <span>Describe what you want done, pick a task type, and choose whether it counts toward your daily limit.</span>
    </div>
    <textarea name="prompt" rows="2" placeholder="${subtab === "side" ? "e.g. Open supplier portal with browser control, export today's orders CSV, and summarize changes..." : subtab === "day" ? "e.g. Audit the codebase, run tests on a branch, and have a reviewer approve any deploys..." : "e.g. Every weekday at 8am, check my inbox and summarize urgent items..."}" required></textarea>
    <div class="fa-jobs-builder-row">
      <select name="kind" aria-label="Job type">
        <option value="automation"${subtab === "automations" ? " selected" : ""}>Automation (single agent, scheduled)</option>
        <option value="side"${subtab === "side" ? " selected" : ""}>Quick Task (websites / browser / walkthrough)</option>
        <option value="day"${subtab === "day" ? " selected" : ""}>Supervised Task (long-form, reviewer approval)</option>
      </select>
      <select name="schedule" aria-label="Schedule">
        <option value="daily">Daily</option>
        <option value="weekly">Weekly</option>
        <option value="hourly">Hourly</option>
        <option value="on_demand">On demand</option>
      </select>
      ${subtab === "side" ? `<input type="url" name="website_url" placeholder="Target website URL (optional)">
      <label class="fa-job-gpu-toggle"><input type="checkbox" name="drive_enabled"> <span>Allow browser control</span></label>
      <label class="fa-job-gpu-toggle" title="Sit with the agent and perform steps together to train it"><input type="checkbox" name="walkthrough_mode"> <span>Train together</span></label>` : ""}
      ${subtab === "day" ? `<select name="observer_model" aria-label="Reviewer model"><option value="">Reviewer: Architect (default)</option>${observerOpts}</select>
      <select name="gate_mode" aria-label="Approval mode"><option value="shadow">Shadow</option><option value="gate">Approve before applying</option><option value="observe">Observe only</option></select>` : ""}
      <label class="fa-job-gpu-toggle"><input type="checkbox" name="count_gpu" checked> <span>Count toward daily limit</span></label>
      <button type="submit" class="fa-app-primary">Create Job</button>
    </div>
  </form>`;

  return `<section class="fa-auto-page" aria-label="Jobs">
    <header class="fa-cmd-header">
      <div class="fa-cmd-heading">
        <h1>Jobs</h1>
        <p class="fa-cmd-subtitle">Automations, Quick Tasks, and Supervised Tasks — schedule, train, and review work.</p>
      </div>
      <div class="fa-cmd-header-actions">
        <button type="button" class="fa-app-secondary" data-action="app-automation-refresh"${loading ? " disabled" : ""}>${icon("rotate")} Refresh</button>
      </div>
    </header>
    ${notice ? `<p class="fa-cmd-notice" role="status">${escapeHtml(notice)}</p>` : ""}
    ${error ? `<p class="fa-cmd-error" role="alert">${escapeHtml(error)}</p>` : ""}
    ${subtabsHtml}
    ${kpis}
    ${renderModelPreview(modelPreview)}
    <div id="fa-jobs-panel-${escapeAttr(subtab)}" role="tabpanel" aria-labelledby="fa-jobs-tab-${escapeAttr(subtab)}">${list}</div>
    <details class="fa-jobs-builder-toggle"><summary class="fa-app-primary">+ New Job</summary>${builderHtml}</details>
    ${renderHistory(history)}
  </section>`;
}
