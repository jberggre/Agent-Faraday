/** The Command Center: every project the owner has added, with search, and a few counts Faraday can measure. */

import { escapeAttr, escapeHtml, fmtTime, icon } from "../ui.js";

const KIND_LABELS = {
  website: "Website",
  webapp: "Web App",
  python: "Python App",
  git: "Code Project",
  other: "Project",
};

function normalizeKind(kind) {
  const raw = String(kind || "").toLowerCase();
  if (raw === "web" || raw === "website") return "website";
  if (raw === "node" || raw === "webapp") return "webapp";
  return raw || "other";
}

/** Filter projects by kind chip and search text. A project with no kind only matches "all". */
export function filterDashboardProjects(projects = [], { filter = "all", query = "" } = {}) {
  const list = Array.isArray(projects) ? projects : [];
  const needle = String(query || "").trim().toLowerCase();
  return list.filter((item) => {
    const kind = normalizeKind(item?.kind);
    if (filter === "website" && kind !== "website") return false;
    if (filter === "webapp" && kind !== "webapp") return false;
    if (needle) {
      const hay = `${item?.name || ""} ${item?.path || ""} ${item?.kind || ""}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });
}

/** The counts on the Command Center. Everything here is read from the project list, the automation list or the sidebar's own time-left label. */
export function summarizeCommandCenter({ projects = [], automations = null, timeLeftLabel = "" } = {}) {
  const rows = Array.isArray(automations?.rows) ? automations.rows : null;
  return {
    projects: Array.isArray(projects) ? projects.length : 0,
    activeAutomations: rows ? rows.filter((row) => row?.enabled !== false).length : null,
    totalAutomations: rows ? rows.length : null,
    timeLeftLabel: String(timeLeftLabel || ""),
  };
}

function renderProjectCard(project) {
  const path = String(project?.path || "");
  const name = String(project?.name || path || "Untitled project");
  const missing = project?.exists === false;
  const kind = project?.kind ? KIND_LABELS[normalizeKind(project.kind)] || "Project" : "";
  const opened = project?.last_opened_at || project?.added_at;
  return `<article class="fa-cmd-card${missing ? " is-missing" : ""}" data-app-path="${escapeAttr(path)}">
    <div class="fa-cmd-card-head">
      <div class="fa-cmd-card-title-group">
        <div class="fa-cmd-card-titles">
          <h3>${escapeHtml(name)}</h3>
          <div class="fa-cmd-card-meta">
            ${kind ? `<span class="fa-cmd-kind-badge">${escapeHtml(kind)}</span>` : ""}
            ${missing ? '<span class="fa-cmd-error-text">Folder missing</span>' : ""}
          </div>
        </div>
      </div>
    </div>
    <div class="fa-cmd-card-url-row">
      <code class="fa-cmd-url">${escapeHtml(path)}</code>
      ${opened ? `<span class="fa-cmd-updated">Opened ${fmtTime(opened)}</span>` : ""}
    </div>
    <div class="fa-cmd-card-actions">
      <button type="button" class="fa-cmd-btn fa-cmd-btn--primary" data-action="dashboard-open-builder" data-path="${escapeAttr(path)}">${icon("sparkles")} Builder</button>
    </div>
  </article>`;
}

/** projects: the /workbench/projects rows; automations: the /workbench/automations answer (or null before it loads). */
export function renderCommandDashboard({ projects = [], automations = null, timeLeftLabel = "", filter = "all", query = "" } = {}) {
  const list = Array.isArray(projects) ? projects : [];
  const summary = summarizeCommandCenter({ projects: list, automations, timeLeftLabel });
  const filtered = filterDashboardProjects(list, { filter, query });
  // The kind chips only exist when the project list says what kind each project is.
  const filters = list.some((item) => item?.kind)
    ? [["all", "All"], ["website", "Websites"], ["webapp", "Web Apps"]]
    : [];
  const filterButtons = filters.map(([id, label]) => {
    const active = id === filter;
    return `<button type="button" class="fa-cmd-filter-btn${active ? " is-active" : ""}" data-action="dashboard-filter" data-filter="${escapeAttr(id)}" aria-pressed="${active ? "true" : "false"}">${escapeHtml(label)}</button>`;
  }).join("");

  const cards = filtered.length
    ? `<div class="fa-cmd-grid">${filtered.map(renderProjectCard).join("")}</div>`
    : list.length === 0
      ? `<div class="fa-cmd-empty">
          <h3>No projects yet</h3>
          <p>Add a folder you already have, or let Faraday start a new website or app.</p>
          <button type="button" class="fa-app-primary" data-action="open-import-modal">${icon("plus")} Add project</button>
        </div>`
      : `<div class="fa-cmd-empty">
          <h3>No matching projects</h3>
          <p>No project matches the current search.</p>
          <button type="button" class="fa-app-secondary" data-action="dashboard-filter" data-filter="all">Show all projects</button>
        </div>`;

  const automationValue = summary.totalAutomations === null ? "—" : `${summary.activeAutomations} / ${summary.totalAutomations}`;
  return `<section class="fa-cmd-dashboard" aria-label="Command Center">
    <header class="fa-cmd-header">
      <div class="fa-cmd-heading">
        <h1>Command Center</h1>
        <p class="fa-cmd-subtitle">Every project you have added to Faraday, and how much computer time is left.</p>
      </div>
      <div class="fa-cmd-header-actions">
        <button type="button" class="fa-app-secondary" data-action="open-automations">${icon("clock")} Automations</button>
        <button type="button" class="fa-app-primary" data-action="open-import-modal">${icon("plus")} New App or Site</button>
      </div>
    </header>
    <div class="fa-cmd-kpi-strip" aria-label="Overview">
      <div class="fa-cmd-kpi"><span class="fa-cmd-kpi-label">Projects</span><strong class="fa-cmd-kpi-value">${summary.projects}</strong></div>
      <button type="button" class="fa-cmd-kpi fa-cmd-kpi--interactive" data-action="open-automations"><span class="fa-cmd-kpi-label">Active automations</span><strong class="fa-cmd-kpi-value">${escapeHtml(automationValue)}</strong></button>
      <button type="button" class="fa-cmd-kpi fa-cmd-kpi--interactive" data-action="open-usage"><span class="fa-cmd-kpi-label">Time left</span><strong class="fa-cmd-kpi-value">${escapeHtml(summary.timeLeftLabel || "—")}</strong></button>
    </div>
    <div class="fa-cmd-toolbar">
      <div class="fa-cmd-filters" role="group" aria-label="Filter projects">${filterButtons}</div>
      <label class="fa-cmd-search">
        <span class="fa-sr-only">Search projects</span>
        <input id="fa-dash-search" type="search" placeholder="Search projects…" value="${escapeAttr(query)}" autocomplete="off">
      </label>
    </div>
    ${cards}
  </section>`;
}
