import { emptyState, escapeAttr, escapeHtml, fmtTime, icon } from "../ui.js";

const SCHEDULE_OPTIONS = [
  ["on_demand", "On demand (manual)"],
  ["hourly", "Every hour"],
  ["daily 09:00", "Daily at 09:00"],
  ["weekly", "Weekly"],
  ["every 4h", "Every 4 hours"],
  ["every 30m", "Every 30 minutes"],
];

function list(value) {
  return Array.isArray(value) ? value : [];
}

function allJobsOf(jobs) {
  const day = list(jobs?.day_jobs).map((j) => ({ ...j, kind: j?.kind || "day" }));
  const side = list(jobs?.side_jobs).map((j) => ({ ...j, kind: j?.kind || "side" }));
  return [...day, ...side];
}

function stateDot(tone = "muted", label = "") {
  const cleanTone = tone === "ok" || tone === "warn" || tone === "bad" ? tone : "muted";
  return `<span class="fa-plug-status"><span class="fa-plug-dot fa-plug-dot--${cleanTone}" aria-hidden="true"></span>${escapeHtml(label)}</span>`;
}

function runStatusMeta(status) {
  const s = String(status || "unknown").toLowerCase();
  if (s === "done" || s === "succeeded" || s === "completed") return { tone: "ok", label: "Completed" };
  if (s === "running" || s === "pending" || s === "queued") return { tone: "warn", label: s === "running" ? "Running" : "Pending" };
  if (s === "failed" || s === "error") return { tone: "bad", label: "Failed" };
  return { tone: "muted", label: s };
}

function matchesSearch(parts, query) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return true;
  const text = parts.filter(Boolean).join(" ").toLowerCase();
  return q.split(/\s+/).every((word) => text.includes(word));
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Task request failed."
  }</strong> <span>${escapeHtml(message)}</span></div>`;
}

function renderCreateCard(createOpen, busy) {
  if (!createOpen) return "";
  return `<section class="fa-tasks-create-card" aria-label="Create new task">
    <div class="fa-plug-section-head">
      <div><h2>New Task</h2><p class="fw-muted">Describe what Faraday should do and how often it should run.</p></div>
      <button type="button" class="fw-btn fw-btn--small" data-action="tasks-toggle-create">Cancel</button>
    </div>
    <form id="fw-tasks-create-form" class="fw-form-grid">
      <label>Title <input type="text" name="title" maxlength="100" placeholder="e.g., Daily repo health check"></label>
      <label>Schedule <select name="schedule">${SCHEDULE_OPTIONS.map(
        ([val, label]) => `<option value="${escapeAttr(val)}">${escapeHtml(label)}</option>`
      ).join("")}</select></label>
      <label>Kind <select name="kind"><option value="side">Side task (runs when scheduled)</option><option value="day">Day task (routine)</option></select></label>
      <label>Website URL (optional) <input type="url" name="website_url" placeholder="https://..."></label>
      <label class="fw-form-wide">Instructions <textarea name="prompt" rows="3" maxlength="8000" required placeholder="Describe the task steps, checks, or output you want…"></textarea></label>
      <div class="fw-form-actions fw-form-wide">
        <button type="submit" class="fw-btn fw-btn--primary" data-action="tasks-create-submit"${busy ? " disabled" : ""}>Create task</button>
      </div>
    </form>
  </section>`;
}

function renderJobCard(job, selectedId, busy) {
  const id = String(job?.id || "");
  const isSelected = selectedId === id;
  const countGpu = job?.count_gpu !== false;
  const isBusy = busy === id;
  return `<article class="fa-plug-card${isSelected ? " is-selected" : ""}">
    <div class="fa-plug-card-head">
      <div>
        <h3 class="fa-plug-card-title">${escapeHtml(job?.title || id || "Untitled task")}</h3>
        <span class="fa-plug-card-pub">${escapeHtml(job?.kind === "day" ? "Day task" : "Side task")} · ${escapeHtml(job?.schedule || "on_demand")}</span>
      </div>
      ${stateDot(job?.enabled === false ? "muted" : "ok", job?.enabled === false ? "Paused" : "Ready")}
    </div>
    <p class="fa-plug-card-summary">${escapeHtml(job?.prompt || "No prompt recorded.")}</p>
    <div class="fa-plug-tags">
      <span class="fa-plug-tag">${escapeHtml(job?.schedule || "on_demand")}</span>
      <span class="fa-plug-tag">${countGpu ? "GPU counted" : "GPU exempt"}</span>
      ${job?.website_url ? `<span class="fa-plug-tag">${escapeHtml(job.website_url)}</span>` : ""}
    </div>
    <div class="fa-plug-card-foot">
      <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="tasks-run-now" data-job-id="${escapeAttr(id)}"${isBusy ? " disabled" : ""}>${isBusy ? "Starting…" : "Run now"}</button>
      <button type="button" class="fw-btn fw-btn--small" data-action="tasks-toggle-gpu" data-job-id="${escapeAttr(id)}" data-count-gpu="${countGpu ? "false" : "true"}"${isBusy ? " disabled" : ""}>${countGpu ? "Exempt GPU" : "Count GPU"}</button>
      <button type="button" class="fw-btn fw-btn--small" data-action="tasks-inspect" data-job-id="${escapeAttr(id)}">History</button>
    </div>
  </article>`;
}

function renderRunCard(run, busy) {
  const runId = String(run?.run_id || run?.id || "");
  const status = String(run?.status || "unknown");
  const meta = runStatusMeta(status);
  const isDone = status.toLowerCase() === "done" || status.toLowerCase() === "succeeded";
  return `<article class="fa-plug-card">
    <div class="fa-plug-card-head">
      <div>
        <h3 class="fa-plug-card-title">${escapeHtml(run?.title || run?.job_title || runId || "Task run")}</h3>
        <span class="fa-plug-card-pub"><code>${escapeHtml(runId)}</code>${run?.started_at ? ` · ${escapeHtml(fmtTime(run.started_at))}` : ""}</span>
      </div>
      ${stateDot(meta.tone, meta.label)}
    </div>
    <p class="fa-plug-card-summary">${escapeHtml(run?.summary || run?.detail || run?.error || "Task execution record.")}</p>
    <div class="fa-plug-card-foot">
      ${
        !isDone && runId
          ? `<button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="tasks-mark-done" data-run-id="${escapeAttr(runId)}"${busy === runId ? " disabled" : ""}>Mark done</button>`
          : ""
      }
    </div>
  </article>`;
}

function renderInspector(selectedId, allJobs, runs, busy) {
  if (!selectedId) return "";
  const job = allJobs.find((j) => String(j?.id || "") === selectedId) || null;
  if (!job) return "";
  const jobRuns = runs.filter((r) => String(r?.job_id || "") === selectedId);
  return `<aside class="fa-plug-inspector" aria-label="Task history inspector">
    <div class="fa-plug-inspector-head">
      <div><span class="fw-eyebrow">Task detail</span><h2>${escapeHtml(job.title || selectedId)}</h2></div>
      <button type="button" class="fw-btn fw-btn--small" data-action="tasks-close-inspector">Close</button>
    </div>
    <p>${escapeHtml(job.prompt || "")}</p>
    <dl class="fw-kv">
      <dt>ID</dt><dd><code>${escapeHtml(selectedId)}</code></dd>
      <dt>Schedule</dt><dd>${escapeHtml(job.schedule || "on_demand")}</dd>
      <dt>Kind</dt><dd>${escapeHtml(job.kind || "side")}</dd>
    </dl>
    <div class="fa-tasks-runs-list">
      <h4>Recent runs (${jobRuns.length})</h4>
      ${
        jobRuns.length
          ? jobRuns
              .map((r) => {
                const rid = String(r.run_id || r.id || "");
                const meta = runStatusMeta(r.status);
                const isDone = String(r.status || "").toLowerCase() === "done";
                return `<div class="fa-tasks-run-row">
                  <div><strong>${escapeHtml(rid)}</strong>${r.started_at ? `<small>${escapeHtml(fmtTime(r.started_at))}</small>` : ""}</div>
                  ${stateDot(meta.tone, meta.label)}
                  ${!isDone && rid ? `<button type="button" class="fw-btn fw-btn--small" data-action="tasks-mark-done" data-run-id="${escapeAttr(rid)}"${busy ? " disabled" : ""}>Mark done</button>` : ""}
                </div>`;
              })
              .join("")
          : `<p class="fw-empty-inline">No runs recorded for this task yet.</p>`
      }
    </div>
  </aside>`;
}

export function renderTasks({
  jobs = null,
  loading = false,
  error = "",
  busy = "",
  notice = "",
  tab = "scheduled",
  search = "",
  createOpen = false,
  selected = "",
} = {}) {
  const allJobs = allJobsOf(jobs);
  const runs = list(jobs?.runs);
  const activeTab = tab === "active" || tab === "history" ? tab : "scheduled";
  const activeRuns = runs.filter((r) => ["running", "pending", "queued"].includes(String(r?.status || "").toLowerCase()));
  const completedRuns = runs.filter((r) => ["done", "succeeded", "completed"].includes(String(r?.status || "").toLowerCase()));

  let body;
  if (!jobs && loading) {
    body = emptyState("Loading tasks…", "Reading scheduled tasks and recent run records.");
  } else if (!jobs && error) {
    body = `${alertBox(error)}${emptyState("Tasks are unavailable", "Check that the Faraday control service is running.")}`;
  } else {
    const filteredJobs = allJobs.filter((j) => matchesSearch([j.title, j.prompt, j.schedule, j.kind, j.id], search));
    const filteredActive = activeRuns.filter((r) => matchesSearch([r.title, r.job_title, r.run_id, r.id, r.status], search));
    const filteredHistory = runs.filter((r) => matchesSearch([r.title, r.job_title, r.run_id, r.id, r.status, r.summary], search));
    const inspectorHtml = renderInspector(selected, allJobs, runs, busy);

    const listMarkup =
      activeTab === "scheduled"
        ? filteredJobs.length
          ? `<div class="fa-plug-grid">${filteredJobs.map((j) => renderJobCard(j, selected, busy)).join("")}</div>`
          : `<div class="fw-empty"><h3>${allJobs.length ? "No matching tasks" : "No scheduled tasks yet"}</h3><p>Click <strong>+ New task</strong> to schedule a recurring check or on-demand task.</p></div>`
        : activeTab === "active"
          ? filteredActive.length
            ? `<div class="fa-plug-grid">${filteredActive.map((r) => renderRunCard(r, busy)).join("")}</div>`
            : `<div class="fw-empty"><h3>No active runs right now</h3><p>Trigger any task from Scheduled to see live execution here.</p></div>`
          : filteredHistory.length
            ? `<div class="fa-plug-grid">${filteredHistory.map((r) => renderRunCard(r, busy)).join("")}</div>`
            : `<div class="fw-empty"><h3>No task history yet</h3><p>Completed and past runs appear here once tasks execute.</p></div>`;

    body = `${alertBox(error)}${notice ? alertBox(notice, "ok") : ""}
      <div class="fa-plug-kpis" aria-label="Tasks summary">
        <div class="fa-plug-kpi"><span>Scheduled</span><strong>${allJobs.length}</strong><small>custom tasks</small></div>
        <div class="fa-plug-kpi"><span>Active</span><strong>${activeRuns.length}</strong><small>running now</small></div>
        <div class="fa-plug-kpi"><span>Completed</span><strong>${completedRuns.length}</strong><small>marked done</small></div>
        <div class="fa-plug-kpi"><span>Runs</span><strong>${runs.length}</strong><small>total recorded</small></div>
      </div>
      ${renderCreateCard(createOpen, Boolean(busy))}
      <div class="fa-plug-toolbar">
        <div class="fa-plug-tabs" role="tablist" aria-label="Task views">
          <button type="button" role="tab" aria-selected="${activeTab === "scheduled"}" class="fa-plug-tab${activeTab === "scheduled" ? " is-active" : ""}" data-action="tasks-tab" data-tab="scheduled">Scheduled <span class="fa-plug-tab-count">${allJobs.length}</span></button>
          <button type="button" role="tab" aria-selected="${activeTab === "active"}" class="fa-plug-tab${activeTab === "active" ? " is-active" : ""}" data-action="tasks-tab" data-tab="active">Active <span class="fa-plug-tab-count">${activeRuns.length}</span></button>
          <button type="button" role="tab" aria-selected="${activeTab === "history"}" class="fa-plug-tab${activeTab === "history" ? " is-active" : ""}" data-action="tasks-tab" data-tab="history">History <span class="fa-plug-tab-count">${runs.length}</span></button>
        </div>
        <div class="fa-plug-search-wrap">
          <input type="search" id="fw-tasks-search" class="fa-plug-search" placeholder="Search tasks, schedules, runs…" value="${escapeAttr(search)}" autocomplete="off">
        </div>
      </div>
      <div class="fa-plug-workspace${inspectorHtml ? " has-inspector" : ""}">
        <div class="fa-plug-catalog">${listMarkup}</div>
        ${inspectorHtml}
      </div>`;
  }

  return `<div class="fw-page fa-tasks-page">
    <header class="fw-page-head">
      <div>
        <p class="fw-eyebrow">Autonomous &amp; Scheduled</p>
        <h1>Tasks</h1>
        <p class="fw-muted">Create scheduled or on-demand tasks, run them immediately, and track completion.</p>
      </div>
      <div class="fw-page-actions">
        <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="tasks-toggle-create">${icon("plus")} New task</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button>
      </div>
    </header>
    ${body}
  </div>`;
}
