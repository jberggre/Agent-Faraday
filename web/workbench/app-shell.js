import { renderCopyButton, renderCopyPanel, renderDiffLines, renderTreeChoice } from "./components/copy.js";
import { renderReviewPanel } from "./components/review.js";
import { escapeAttr, escapeHtml } from "./ui.js";
import { collectChangedFiles, renderBuildPanel } from "./app-chat.js";
import { renderMarket } from "./views/market.js";

const EMPTY_ROUTE = { tab: "build", project: "" };
const FOUND_KIND_LABELS = {
  git: "Code project",
  node: "Website or app",
  python: "Python project",
  web: "Web page",
  other: "Project",
};

export function parseAppRoute(hash = "") {
  const raw = String(hash || "").replace(/^#/, "");
  if (raw === "/dashboard") return { tab: "dashboard", project: "" };
  if (raw === "/addons") return { tab: "addons", project: "" };
  if (raw === "/build") return { ...EMPTY_ROUTE };
  const match = raw.match(/^\/build\/([^/]+)$/);
  if (!match) return { ...EMPTY_ROUTE };
  try {
    const project = decodeURIComponent(match[1]);
    return project ? { tab: "build", project } : { ...EMPTY_ROUTE };
  } catch {
    return { ...EMPTY_ROUTE };
  }
}

export function appRouteHash({ tab, project } = {}) {
  if (tab === "dashboard") return "#/dashboard";
  if (tab === "addons") return "#/addons";
  const path = String(project || "");
  return path ? `#/build/${encodeURIComponent(path)}` : "#/build";
}

// The state keeps one conversation per project and a chat flag; the render takes the
// selected project's turns and a plain busy flag. Mapping them here keeps the seam testable.
export function shellProps(state = {}) {
  const project = String(state.route?.project || "");
  return {
    ...state,
    turns: state.turnsByProject?.[project] || [],
    activeCopy: state.activeCopy?.project === project ? state.activeCopy : null,
    activeReview: state.activeReview?.project === project ? state.activeReview : null,
    treeChoice: state.treeChoice?.project === project ? state.treeChoice : null,
    attachedImages: state.attachedImagesByProject?.[project] || [],
    contextItems: state.contextItemsByProject?.[project] || [],
    contextMenuOpen: Boolean(state.contextMenuOpen),
    contextEntryMode: state.contextEntryMode || "",
    contextEntryValue: state.contextEntryValue || "",
    contextPickerOpen: Boolean(state.contextPickerOpen),
    contextPickerFiles: state.contextPickerFilesByProject?.[project] || [],
    contextPickerQuery: state.contextPickerQuery || "",
    contextPickerSelected: state.contextPickerSelected || 0,
    contextMention: Number.isInteger(state.contextMentionStart),
    busy: Boolean(state.chatBusy),
    listening: Boolean(state.activeRun && state.activeRun.project === state.route?.project),
    until: state.untilByProject?.[project] || "",
    untilOpen: Boolean(state.untilOpen),
    error: state.errors?.chat || "",
    routeChoice: state.routeChoice || "auto",
  };
}

/** What is left to spend, as short phrases. Only measured figures appear; an unmeasured pool says nothing. */
export function quotaParts(quotas) {
  if (!quotas || quotas.ok === false) return [];
  const parts = [];
  const left = Number(quotas.gpu?.remaining_minutes);
  if (Number.isFinite(left)) parts.push(`Computer time: ${Math.round(left)} min left today`);
  const spend = quotas.spend;
  if (spend && Number(spend.cap) > 0) {
    parts.push(`Spent $${Number(spend.usd || 0).toFixed(2)} of $${Number(spend.cap).toFixed(2)} this month`);
  }
  for (const pool of Array.isArray(quotas.pools) ? quotas.pools : []) {
    if (pool?.measured && Number.isFinite(Number(pool.remaining_pct))) {
      parts.push(`${String(pool.id).split("_").join(" ")}: ${Math.round(Number(pool.remaining_pct))}% left`);
    }
  }
  return parts;
}

/** The project's page in a sandboxed frame: scripts may run, but the frame has no access to the App. */
export const TEMPLATES = [
  { id: "", label: "Empty" },
  { id: "website", label: "Website" },
  { id: "webapp", label: "Web app" },
  { id: "python", label: "Python automation" },
];

export function renderTemplateChips(selected = "") {
  return `<div class="fa-app-templates" role="radiogroup" aria-label="Start from">${TEMPLATES.map((item) =>
    `<button type="button" role="radio" class="fa-app-template${item.id === selected ? " is-active" : ""}" data-action="pick-template" data-template="${escapeAttr(item.id)}" aria-checked="${item.id === selected}">${escapeHtml(item.label)}</button>`,
  ).join("")}</div>`;
}

export function renderPreview(preview, hasProject) {
  if (!hasProject) return "<p>Open a project to preview its page.</p>";
  if (!preview) return "<p>Loading the preview…</p>";
  const previewError = preview.error || (preview.ok === false ? "The preview is unavailable." : "");
  if (previewError) {
    const devServer = preview.dev_server;
    const devNote = devServer
      ? `<span class="fa-app-preview-dev-badge">Dev server detected: ${escapeHtml(devServer.kind === "node" ? "package.json" : String(devServer.entry || "Python entrypoint"))}</span>`
      : "";
    return `${devNote}<p>${escapeHtml(previewError)}</p>
      <button type="button" class="fa-app-secondary" data-action="fix-preview-error">Ask Faraday to fix this</button>`;
  }
  if (!preview.found) {
    const devServer = preview.dev_server;
    if (devServer) {
      const source = devServer.kind === "node" ? "package.json" : String(devServer.entry || "Python entrypoint");
      const command = String(devServer.command || "");
      const note = preview.note || `Detected ${source}. Run ${command} to start the dev server.`;
      return `<span class="fa-app-preview-dev-badge">Dev server detected: ${escapeHtml(source)}</span>
        <p class="fa-app-preview-note">${escapeHtml(note)}</p>`;
    }
    return "<p>No web page yet. Ask Faraday to build one and it will show up here.</p>";
  }
  const skipped = Array.isArray(preview.skipped) && preview.skipped.length
    ? `<p class="fa-app-preview-note">Not shown: ${escapeHtml(preview.skipped.join(", "))}</p>`
    : "";
  return `<div class="fa-app-preview-bar"><span>${escapeHtml(preview.entry)}</span><button type="button" class="fa-app-secondary" data-action="refresh-preview">Refresh</button></div>
    <iframe class="fa-app-preview" title="Preview of ${escapeAttr(preview.entry)}" sandbox="allow-scripts" referrerpolicy="no-referrer" srcdoc="${escapeAttr(preview.html)}"></iframe>${skipped}`;
}

/** What the owner's own allowance widget said; nothing when it is off. */
function allowanceParts(quotas) {
  const rows = quotas?.allowance?.ok && Array.isArray(quotas.allowance.rows) ? quotas.allowance.rows : [];
  return rows.map((row) => {
    const name = String(row?.name || row?.id || "");
    if (row?.problem) return `${name}: ${String(row.problem)}`;
    if (typeof row?.used_percent !== "number") return row?.unlimited ? `${name}: no limit` : `${name}: not known`;
    const when = row.resets_at ? `, resets ${String(row.resets_at).slice(0, 10)}` : "";
    return `${name}: ${Math.round(row.used_percent)}% used${row.window ? ` (${String(row.window)})` : ""}${when}${row.old ? ", older reading" : ""}`;
  });
}

function renderQuotaChip(quotas) {
  const parts = quotaParts(quotas);
  if (!parts.length) return "";
  const text = parts.join(" · ");
  return `<span class="fa-app-quotas" title="${escapeAttr(text)}">${escapeHtml(text)}</span>`;
}

function renderSetupChecklist(setup) {
  if (!setup) return "";
  const steps = Array.isArray(setup?.steps) ? setup.steps : [];
  const rows = steps.map((step) => {
    const done = step?.done === true;
    const hint = String(step?.hint ?? "");
    return `<li class="fa-app-setup-step${done ? " is-done" : ""}">
      <span class="fa-app-setup-mark" aria-hidden="true">${done ? "✓" : "○"}</span>
      <span><strong>${escapeHtml(step?.label ?? "")}</strong>${!done && hint ? `<small class="fa-app-setup-hint">${escapeHtml(hint)}</small>` : ""}</span>
    </li>`;
  }).join("");
  const experienceLevels = [
    ["never_coded", "Never coded"],
    ["know_a_little", "Know a little"],
    ["developer", "Developer"],
  ];
  const selectedLevel = experienceLevels.some(([level]) => level === setup.experience_level)
    ? setup.experience_level
    : "know_a_little";
  return `<section class="fa-app-setup" aria-label="Get started">
    <h2>Get started</h2>
    ${rows ? `<ol>${rows}</ol>` : ""}
    <div class="fa-app-experience">
      <span class="fa-app-experience-label">How much should Faraday handle?</span>
      <div class="fa-app-experience-choices" role="radiogroup" aria-label="How much should Faraday handle?">${experienceLevels.map(([level, label]) =>
        `<button type="button" class="fa-app-experience-choice${selectedLevel === level ? " is-active" : ""}" role="radio" aria-checked="${selectedLevel === level}" data-action="set-experience" data-level="${level}">${label}</button>`,
      ).join("")}</div>
    </div>
  </section>`;
}

function renderSetupNeeds(setup, strip = false) {
  const needs = Array.isArray(setup?.needs) ? setup.needs : [];
  if (!needs.length) return "";
  const rows = needs.map((need) => `<li>
    <strong>${escapeHtml(need?.label ?? "")}</strong>
    <span>${escapeHtml(need?.how ?? "")}</span>
  </li>`).join("");
  return `<section class="fa-app-needs${strip ? " fa-app-needs--strip" : ""}" aria-label="Needs you">
    <h2>Needs you</h2>
    <ul>${rows}</ul>
  </section>`;
}

const DASH_SECTIONS = [["overview", "Overview"], ["settings", "Settings"]];
const SECRET_KEY = /secret|token|password|passwd|credential|api_?key|private/i;

function dashCard(title, inner) {
  return `<article class="fa-app-dash-card"><h3>${escapeHtml(title)}</h3>${inner}</article>`;
}

function dashList(items, empty) {
  return items.length
    ? `<ul class="fa-app-dash-list">${items.map((item) => `<li>${item}</li>`).join("")}</ul>`
    : `<p class="fa-app-dash-empty">${escapeHtml(empty)}</p>`;
}

function readSettingPath(obj, dotPath) {
  let cur = obj;
  for (const part of String(dotPath || "").split(".")) {
    if (!cur || typeof cur !== "object") return undefined;
    cur = cur[part];
  }
  return cur;
}

function renderSettingControl(field, value) {
  const path = String(field?.path || "");
  if (!path || SECRET_KEY.test(path)) return "";
  const kind = String(field?.type || field?.kind || "string");
  const label = escapeHtml(field?.label || path);
  const desc = field?.description ? `<small>${escapeHtml(field.description)}</small>` : "";
  const shown = value === undefined || value === null ? "" : String(value);
  const attrs = `data-dash-setting="${escapeAttr(path)}" data-dash-kind="${escapeAttr(kind)}" data-dash-was="${escapeAttr(shown)}"`;
  if (kind === "boolean") {
    return `<label class="fa-app-dash-field fa-app-dash-check">
      <input type="checkbox" ${attrs}${value === true ? " checked" : ""}>
      <span><strong>${label}</strong>${desc}</span>
    </label>`;
  }
  if (kind === "enum") {
    const opts = (Array.isArray(field?.options) ? field.options : []).map((opt) =>
      `<option value="${escapeAttr(opt)}"${String(value ?? "") === String(opt) ? " selected" : ""}>${escapeHtml(opt)}</option>`
    ).join("");
    return `<label class="fa-app-dash-field">
      <span><strong>${label}</strong>${desc}</span>
      <select ${attrs}>${opts}</select>
    </label>`;
  }
  if (kind === "list") return "";
  const inputType = kind === "integer" || kind === "number" ? "number" : "text";
  return `<label class="fa-app-dash-field">
    <span><strong>${label}</strong>${desc}</span>
    <input type="${inputType}" ${attrs} value="${escapeAttr(value ?? "")}">
  </label>`;
}

function renderDashboardSettings(d) {
  const raw = d.settings && typeof d.settings === "object" ? (d.settings.settings ?? d.settings.values ?? d.settings) : {};
  const sections = Array.isArray(d.settingsSchema?.sections)
    ? d.settingsSchema.sections
    : Array.isArray(d.settingsSchema?.schema)
      ? d.settingsSchema.schema
      : [];
  const notice = d.settingsNotice ? `<p class="fa-app-dash-notice" role="status">${escapeHtml(d.settingsNotice)}</p>` : "";
  const error = d.settingsError ? `<p class="fa-app-dash-error" role="alert">${escapeHtml(d.settingsError)}</p>` : "";
  if (d.settingsPreview) {
    const pid = String(d.settingsPreview.preview_id || "");
    const summary = String(d.settingsPreview.diff || d.settingsPreview.summary || "Ready to apply changes.");
    const word = String(d.settingsPreview.confirm || "APPLY SETTINGS");
    const warnings = (Array.isArray(d.settingsPreview.warnings) ? d.settingsPreview.warnings : [])
      .map((text) => `<p class="fa-app-dash-error" role="alert">${escapeHtml(String(text))}</p>`).join("");
    // The owner types the word: a page or a stray click must not change how Faraday guards this computer.
    return dashCard("Review settings changes", `${notice}${error}${warnings}
      <pre class="fa-app-diff">${escapeHtml(summary)}</pre>
      <label class="fa-app-dash-confirm">Type <code>${escapeHtml(word)}</code> to apply
        <input id="dash-settings-confirm" autocomplete="off" spellcheck="false" value="${escapeAttr(d.settingsConfirm || "")}"></label>
      <div class="fa-app-dash-actions">
        <button type="button" class="fa-app-primary" data-action="dash-apply-settings" data-preview-id="${escapeAttr(pid)}"${d.settingsBusy ? " disabled" : ""}>Apply changes</button>
        <button type="button" class="fa-app-secondary" data-action="dash-cancel-settings"${d.settingsBusy ? " disabled" : ""}>Cancel</button>
      </div>`);
  }
  if (!sections.length) {
    const rows = Object.entries(raw || {})
      .filter(([key, value]) => !SECRET_KEY.test(key) && ["string", "number", "boolean"].includes(typeof value))
      .slice(0, 40)
      .map(([key, value]) => `${escapeHtml(key)} <small>${escapeHtml(String(value))}</small>`);
    return dashCard("Settings", dashList(rows, "No settings to show."));
  }
  const blocks = sections.map((sec) => {
    const fields = (Array.isArray(sec?.fields) ? sec.fields : [])
      // The service keys values by their whole dotted path; a nested lookup found nothing and left every field blank.
      .map((f) => renderSettingControl(f, Object.hasOwn(raw || {}, String(f?.path || "")) ? raw[f.path] : readSettingPath(raw, f?.path)))
      .filter(Boolean)
      .join("");
    if (!fields) return "";
    return `<fieldset class="fa-app-dash-fieldset"><legend>${escapeHtml(sec?.title || sec?.name || "General")}</legend>${fields}</fieldset>`;
  }).filter(Boolean).join("");
  return dashCard("Settings", `${notice}${error}<form class="fa-app-dash-settings" data-action="dash-save-settings">${blocks}
    <div class="fa-app-dash-actions">
      <button type="submit" class="fa-app-primary"${d.settingsBusy ? " disabled" : ""}>${d.settingsBusy ? "Checking…" : "Save changes"}</button>
    </div></form>`);
}

/** Native Dashboard: calm summary cards, no nested page. Only what was measured is shown. */
function renderDashboard(data, section, quotas, status) {
  const active = DASH_SECTIONS.some(([id]) => id === section) ? section : "overview";
  const d = data && typeof data === "object" ? data : null;
  const nav = `<nav class="fa-app-dash-nav" aria-label="Dashboard sections">${DASH_SECTIONS.map(([id, label]) =>
    `<button type="button" class="fa-app-dash-link${id === active ? " is-active" : ""}" data-dash-section="${id}"${id === active ? ' aria-current="true"' : ""}>${label}</button>`
  ).join("")}</nav>`;
  let panel;
  if (!d) {
    panel = '<p class="fa-app-dash-empty">Loading the dashboard…</p>';
  } else if (active === "settings") {
    panel = renderDashboardSettings(d);
  } else {
    const counts = d.bootstrap?.counts || {};
    const gpu = status && typeof status === "object" ? status : null;
    const services = [];
    if (d.bootstrap?.version) services.push(`Control <small>v${escapeHtml(d.bootstrap.version)}</small>`);
    if (gpu && Number.isFinite(Number(gpu.remaining))) services.push(`Computer time <small>${escapeHtml(Math.round(Number(gpu.remaining)))} min left</small>`);
    const approvals = Number(counts.open_approvals);
    const recentRuns = Array.isArray(d.bootstrap?.recent_runs) ? d.bootstrap.recent_runs : [];
    const runRows = recentRuns.slice(0, 5).map((run) => {
      const st = String(run?.status || "unknown");
      const tone = st === "succeeded" ? "ok" : st === "failed" ? "bad" : st === "waiting" ? "warn" : "muted";
      const label = String(run?.prompt || run?.workspace || run?.id || "Run").slice(0, 56);
      const ws = String(run?.workspace || "");
      const openBtn = ws ? `<button type="button" class="fa-app-dash-open" data-project-path="${escapeAttr(ws)}">Open</button>` : "";
      return `<div class="fa-app-dash-run"><span class="fa-app-pill fa-app-pill--${tone}">${escapeHtml(st)}</span><span class="fa-app-dash-run-text">${escapeHtml(label)}</span>${openBtn}</div>`;
    });
    const sysActions = `<div class="fa-app-dash-actions">
      <button type="button" class="fa-app-secondary" data-action="build-extend">Add 30 min</button>
      <button type="button" class="fa-app-secondary" data-tab="addons">Open Add-ons</button>
    </div>`;
    const freeToolsHtml = `<p>Helpers that may take work: see which are ready, resting or out of quota on the Add-ons page.</p>
      <div class="fa-app-dash-actions">
        <button type="button" class="fa-app-secondary" data-tab="addons">Manage Add-ons</button>
      </div>`;
    const quickPrompts = [
      "Build me a clean personal website",
      "Show me what models or prints you made",
      "Check what free coding tools and add-ons are ready",
      "Find what needs my attention and explain it",
    ].map((p) => `<button type="button" class="fa-app-starter-chip" data-action="starter-prompt" data-prompt="${escapeAttr(p)}">${escapeHtml(p)}</button>`).join("");
    panel = `<div class="fa-app-dash-grid">
      ${dashCard("System & services", dashList(services, "Nothing reported yet.") + sysActions)}
      ${dashCard("Quotas & spend", dashList([...quotaParts(quotas), ...allowanceParts(quotas)].map(escapeHtml), "No measured quotas yet."))}
      ${dashCard("Needs you", Number.isFinite(approvals) && approvals > 0
        ? `<p><strong>${approvals}</strong> ${approvals === 1 ? "approval is" : "approvals are"} waiting.</p><div class="fa-app-dash-actions"><button type="button" class="fa-app-primary" data-tab="build">Review in Build</button></div>`
        : '<p class="fa-app-dash-empty">Nothing is waiting for you.</p>')}
      ${dashCard("Activity", `<p>${escapeHtml(Number(counts.runs) || 0)} runs · ${escapeHtml(Number(counts.conversations) || 0)} conversations</p>`)}
      ${dashCard("Recent runs", runRows.length ? `<div class="fa-app-dash-runs">${runRows.join("")}</div>` : '<p class="fa-app-dash-empty">No recent runs yet.</p>')}
      ${dashCard("Free coding assistants", freeToolsHtml)}
      ${dashCard("Quick actions — ask Faraday", `<div class="fa-app-starter-chips">${quickPrompts}</div>`)}
    </div><div id="fa-app-lessons"></div>`;
  }
  return `<section class="fa-app-dashboard-native" aria-label="Dashboard">${nav}${panel}<div id="fa-app-dashboard-mount"></div></section>`;
}

function renderAddons(marketState) {
  return `<section class="fa-app-addons-page" aria-label="Add-ons">
    <div id="fa-app-addons"></div>
    <div id="fa-app-directories"></div>
    <details class="fa-app-addons-advanced">
      <summary>Advanced</summary>
      <div class="fa-app-addons-advanced-body">
        ${renderMarket(marketState || {})}
        <div id="fa-app-services-mount"></div>
      </div>
    </details>
  </section>`;
}

export function renderShell({
  route = EMPTY_ROUTE,
  projects = [],
  status = null,
  setup = null,
  quotas = null,
  activeDiff = null,
  activeCopy = null,
  activeReview = null,
  until = "",
  untilOpen = false,
  treeChoice = null,
  attachedImages = [],
  contextItems = [],
  contextMenuOpen = false,
  contextEntryMode = "",
  contextEntryValue = "",
  contextPickerOpen = false,
  contextPickerFiles = [],
  contextPickerQuery = "",
  contextPickerSelected = 0,
  contextMention = false,
  newTemplate = "",
  sideTab = "changes",
  preview = null,
  addPath = "",
  addingProject = false,
  found = [],
  finding = false,
  creating = false,
  newName = "",
  findNote = "",
  turns = [],
  draft = "",
  routeChoice = "auto",
  busy = false,
  listening = false,
  error = "",
  approvals = [],
  experienceError = "",
  dashboardData = null,
  dashboardSection = "overview",
  marketState = null,
} = {}) {
  const tab = route?.tab === "dashboard" ? "dashboard" : route?.tab === "addons" ? "addons" : "build";
  const projectPath = String(route?.project || "");
  const project = projects.find((item) => item?.path === projectPath);
  const projectName = project ? String(project.name ?? "") : projectPath;
  const selectedTurns = Array.isArray(turns) ? turns : [];
  const selectedProjectName = projectPath
    ? escapeHtml(projectName || projectPath)
    : projects.length
      ? "Choose a project"
      : "No project selected";
  const projectRows = projects.length
    ? projects.map((item) => {
        const path = String(item?.path ?? "");
        const name = String(item?.name ?? "");
        const active = path === projectPath;
        return `<div class="fa-app-project-row">
          <button type="button" class="fa-app-project${active ? " is-active" : ""}" data-project-path="${escapeAttr(path)}" title="${escapeAttr(path)}">
            <span class="fa-app-project-name">${escapeHtml(name)}</span>
            ${item?.exists === false ? '<span class="fa-app-project-missing">folder missing</span>' : ""}
          </button>
          <button type="button" class="fa-app-project-remove" data-action="remove-project" data-path="${escapeAttr(path)}" aria-label="Remove ${escapeAttr(name)}">Remove</button>
        </div>`;
      }).join("")
    : '<p class="fa-app-project-empty">No projects yet.</p>';
  const discovered = Array.isArray(found) ? found : [];
  const foundCards = discovered.length
    ? discovered.map((item) => {
        const path = String(item?.path ?? "");
        const name = String(item?.name ?? "");
        const kind = FOUND_KIND_LABELS[String(item?.kind ?? "")] || "Project";
        return `<article class="fa-app-found-card">
          <strong class="fa-app-found-name">${escapeHtml(name)}</strong>
          <span class="fa-app-found-kind">${escapeHtml(kind)}</span>
          <small class="fa-app-found-path">${escapeHtml(path)}</small>
          <button type="button" class="fa-app-found-add" data-action="add-found" data-path="${escapeAttr(path)}">Add</button>
        </article>`;
      }).join("")
    : "";
  const noteText = String(findNote ?? "");
  const note = foundCards || !noteText
    ? ""
    : `<p class="fa-app-find-note">${escapeHtml(noteText)}</p>`;
  const setupChecklist = renderSetupChecklist(setup);
  const setupExperienceError = experienceError
    ? `<p class="fa-app-experience-error" role="alert">${escapeHtml(experienceError)}</p>`
    : "";
  const setupNeeds = renderSetupNeeds(setup);
  const setupNeedsStrip = renderSetupNeeds(setup, true);
  const buildMessage = projectPath
    ? renderBuildPanel({
        project: project
          ? { ...project, name: projectName || projectPath, path: projectPath }
          : { name: projectName || projectPath, path: projectPath },
        turns: selectedTurns,
        draft,
        busy,
        listening,
        error: "",
        approvals,
        routeChoice,
        attachedImages,
        contextItems,
        contextMenuOpen,
        contextEntryMode,
        contextEntryValue,
        contextPickerOpen,
        contextPickerFiles,
        contextPickerQuery,
        contextPickerSelected,
        contextMention,
        until,
        untilOpen,
      })
    : `<div class="fa-app-start">
         <h1>Start something</h1>
       ${setupChecklist}
       ${setupExperienceError}
       ${setupNeeds}
         <form class="fa-app-create" data-action="create-project">
           <label class="fa-app-start-label" for="new-project-name">What are you building?</label>
           <input id="new-project-name" type="text" name="name" placeholder="Name your project, for example My bakery site" autocomplete="off" aria-label="Project name" value="${escapeAttr(newName)}">
           ${renderTemplateChips(newTemplate)}
           <button type="submit" class="fa-app-primary"${creating ? " disabled" : ""}>Create project</button>
         </form>
         <button type="button" class="fa-app-secondary" data-action="find-projects"${finding ? " disabled" : ""}>${finding ? "Looking..." : "Find projects already on this computer"}</button>
         <p class="fa-app-find-help">Looks in your Desktop, Documents, Projects, code and similar folders. It only reads folder names, and nothing is added until you click Add.</p>
         ${foundCards}
         ${note}
       </div>`;
  const remaining = status && status.remaining !== undefined && status.remaining !== null
    ? Number(status.remaining)
    : Number.NaN;
  const statusText = Number.isFinite(remaining)
    ? `${escapeHtml(Math.max(0, Math.floor(remaining)))} min left today`
    : "GPU budget unavailable";
  const changedFiles = collectChangedFiles(selectedTurns);
  const changeList = changedFiles.length
    ? `<ul class="fa-app-changes-list">${changedFiles.map((path) =>
        `<li><button type="button" class="fa-app-change" data-action="inspect-diff" data-file="${escapeAttr(path)}">${escapeHtml(path)}</button></li>`
      ).join("")}</ul>`
    : '<p>Files Faraday changes will show up here.</p>';
  const diffValue = activeDiff && typeof activeDiff === "object" ? activeDiff : {};
  const diffText = String(diffValue.diff || "");
  const diffFile = String(diffValue.file || "");
  const diffPanel = diffFile
    ? `<section class="fa-app-inline-diff" aria-label="Diff for ${escapeAttr(diffFile)}">
        <div class="fa-app-inline-diff-head">
          <strong>${escapeHtml(diffFile)}</strong>
          <button type="button" class="fa-app-secondary" data-action="close-diff">Close</button>
        </div>
        <pre class="fa-app-diff">${renderDiffLines(diffText)}</pre>
      </section>`
    : "";
  const copyPanel = renderCopyButton(selectedTurns, busy) + renderCopyPanel(activeCopy);
  const body = tab === "dashboard"
    ? renderDashboard(dashboardData, dashboardSection, quotas, status)
    : tab === "addons"
      ? renderAddons(marketState)
      : `<div class="fa-app-build">
        <nav class="fa-app-projects" aria-label="Projects">
          <h2>Projects</h2>
          <button type="button" class="fa-app-new-project" data-action="focus-new-project">New project</button>
          <details class="fa-app-advanced">
            <summary>Add a folder by path (advanced)</summary>
            <form class="fa-app-add" data-action="add-project">
              <input type="text" name="path" placeholder="/path/to/your/project" autocomplete="off" aria-label="Project folder path" value="${escapeAttr(addPath)}">
              <button type="submit"${addingProject ? " disabled" : ""}>Add</button>
            </form>
          </details>
          ${projectRows}
        </nav>
        <main class="fa-app-workspace">
          <section class="${projectPath ? "fa-app-build-pane" : "fa-app-build-empty"}" aria-label="Build">
            ${projectPath ? setupNeedsStrip : ""}${buildMessage}${projectPath ? renderTreeChoice(treeChoice) : ""}
          </section>
        </main>
        <aside class="fa-app-changes" aria-label="Changes and preview">
          <div class="fa-app-side-tabs" role="tablist">
            <button type="button" role="tab" class="fa-app-side-tab${sideTab === "changes" ? " is-active" : ""}" data-action="side-tab" data-side="changes" aria-selected="${sideTab === "changes"}">Changes</button>
            <button type="button" role="tab" class="fa-app-side-tab${sideTab === "preview" ? " is-active" : ""}" data-action="side-tab" data-side="preview" aria-selected="${sideTab === "preview"}">Preview</button>
          </div>
          ${sideTab === "preview" ? renderPreview(preview, Boolean(projectPath)) : `${changeList}${diffPanel}${copyPanel}${renderReviewPanel(activeReview)}`}
        </aside>
      </div>`;
  return `<div class="fa-app-shell">
    <header class="fa-app-topbar">
      <span class="fa-app-brand" aria-hidden="true">Faraday</span>
      <nav class="fa-app-tabs" aria-label="App sections">
        <button type="button" class="fa-app-tab${tab === "build" ? " is-active" : ""}" data-tab="build"${tab === "build" ? ' aria-current="page"' : ""}>Build</button>
        <button type="button" class="fa-app-tab${tab === "dashboard" ? " is-active" : ""}" data-tab="dashboard"${tab === "dashboard" ? ' aria-current="page"' : ""}>Dashboard</button>
        <a class="fa-app-tab" href="/faraday/live.html">Live</a>
        <button type="button" class="fa-app-tab${tab === "addons" ? " is-active" : ""}" data-tab="addons"${tab === "addons" ? ' aria-current="page"' : ""}>Add-ons</button>
      </nav>
      <strong class="fa-app-project-title">${selectedProjectName}</strong>
      ${renderQuotaChip(quotas)}
    </header>
    <div class="fa-app-status" role="status">${statusText}</div>
    <div id="fa-app-trust"></div>
    <p class="fa-app-error" id="app-error" role="alert"${error ? `>${escapeHtml(error)}` : " hidden"}></p>
    <section class="fa-app-body">${body}</section>
  </div>`;
}
