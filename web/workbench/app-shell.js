import { renderCopyButton, renderCopyPanel, renderDiffLines, renderTreeChoice } from "./components/copy.js";
import { renderReviewPanel } from "./components/review.js";
import { escapeAttr, escapeHtml, icon } from "./ui.js";
import { chatHash, chatHashId, chatIdOf, chatKey, chatRoute, chatTitle, isChatKey, renderChatRows, renderChatSearch, renderMoveMenu } from "./components/chats.js";
import { PERMS_LABELS, collectChangedFiles, renderBuildPanel, renderComposerBox } from "./app-chat.js";
import { renderConnectionsHub } from "./views/connections-hub.js";
import { renderAppAutomations } from "./views/app-automations.js";
import { renderDevicesPanel } from "./views/devices.js";
import { renderRemoteControlPanel } from "./components/remote-panel.js";
import { renderTeamTree } from "./views/team-tree.js";
import { renderHelpersByJob, renderTeamTabs } from "./views/helpers-by-job.js";
import {
  dashboardSection as dashboardSectionId,
  renderDashboardDeploy,
  renderDashboardNav,
  renderDashboardOverview,
  renderDashboardSystem,
  renderDashboardTeam,
  renderDashboardUsage,
  renderDashboardMcp,
  renderDashboardPlugins,
  renderDashboardConnectors,
  renderDashboardSkills,
  renderDashboardAutonomy,
  renderDashboardScreen,
  renderDashboardTasks,
  renderDashboardJournal,
} from "./views/dashboard.js";
import { renderOnboardingWizard } from "./components/onboarding.js";
import { renderSettingsModal, renderUsageTab } from "./components/settings-modal.js";
import { renderSigninModal } from "./components/helper-signin.js";
import { renderSiteStudioModal } from "./components/site-studio.js";
import { renderWorkspaceBar } from "./components/workspace-bar.js";
import { normalizeExperience, starterPromptsForLevel, uiLevelFlags } from "./components/experience.js";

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
  if (raw === "/dashboard") return { tab: "dashboard", project: "", section: "overview" };
  // The old Automations link now lives inside the Dashboard.
  if (raw === "/automations") return { tab: "dashboard", project: "", section: "automations" };
  if (raw === "/dashboard/logs") return { tab: "dashboard", project: "", section: "system", systemSubtab: "logs" };
  if (raw === "/dashboard/config") return { tab: "dashboard", project: "", section: "overview", settingsTab: "safety" };
  if (raw === "/dashboard/customize") return { tab: "dashboard", project: "", section: "overview", settingsTab: "appearance" };
  const dash = raw.match(/^\/dashboard\/([a-z]+)$/);
  if (dash && dashboardSectionId(dash[1]) === dash[1]) return { tab: "dashboard", project: "", section: dash[1] };
  if (raw.startsWith("/chat/")) {
    const id = chatHashId(`#${raw}`);
    return id ? chatRoute(id) : { ...EMPTY_ROUTE };
  }
  if (raw === "/addons" || raw === "/connections") return { tab: "connections", project: "" };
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

export function appRouteHash({ tab, project, section } = {}) {
  if (tab === "automations") return "#/dashboard/automations";
  if (tab === "dashboard") {
    const part = dashboardSectionId(section);
    return part === "overview" ? "#/dashboard" : `#/dashboard/${part}`;
  }
  if (tab === "addons" || tab === "connections") return "#/connections";
  const path = String(project || "");
  if (isChatKey(path)) return chatHash(path);
  return path ? `#/build/${encodeURIComponent(path)}` : "#/build";
}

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
    setupError: state.errors?.setup || "",
    jobsError: state.errors?.jobs || "",
    dashboardError: state.errors?.dashboard || "",
    quotasError: state.errors?.quotas || "",
    keysBusy: Boolean(state.keysBusy),
    routeChoice: state.routeChoice || "auto",
    permsChoice: state.permsByProject?.[project] || state.permsDefault || "smart",
    permsByProject: state.permsByProject || {},
    permsDefault: state.permsDefault || "smart",
    permsMenuOpen: Boolean(state.permsMenuOpen),
    permsMenuFlip: Boolean(state.permsMenuFlip),
    permsConfirmFor: state.permsConfirmFor || "",
    permsConfirmText: state.permsConfirmText || "",
    permsConfirmError: state.permsConfirmError || "",
    modelCatalogue: state.modelCatalogue || [],
    modelsError: state.modelsError || "",
    modelChoice: state.modelByProject?.[project] || "",
    providerChoice: state.providersByProject?.[project] || [],
    modelBoxOpen: Boolean(state.modelBoxOpen),
    marketViewFilter: state.marketViewFilter || "catalog",
    routeMenuOpen: Boolean(state.routeMenuOpen || false),
    teamEdit: Boolean(state.teamEdit),
    chatProviders: state.chatProviders || [],
    teamDraft: state.teamDraft || { changes: [] },
    teamPreview: state.teamPreview || null,
    teamPreviewError: state.teamPreviewError || "",
    teamConfirm: state.teamConfirm || "",
    teamBusy: Boolean(state.teamBusy),
    wbAutonomy: state.wbAutonomy || null,
    wbAutonomyLoading: Boolean(state.wbAutonomyLoading),
    wbAutonomyError: state.wbAutonomyError || "",
    wbAutonomyBusy: Boolean(state.wbAutonomyBusy),
    wbAutonomyNotice: state.wbAutonomyNotice || "",
    wbScreen: state.wbScreen || null,
    wbScreenFrame: state.wbScreenFrame || null,
    wbScreenWatching: Boolean(state.wbScreenWatching),
    wbScreenLoading: Boolean(state.wbScreenLoading),
    wbScreenError: state.wbScreenError || "",
    wbScreenBusy: Boolean(state.wbScreenBusy),
    wbScreenTransport: state.wbScreenTransport || "",
    wbScreenRetries: Number(state.wbScreenRetries) || 0,
    boxStatus: state.boxStatus || null,
    boxLoading: Boolean(state.boxLoading),
    boxError: state.boxError || "",
    boxBusy: Boolean(state.boxBusy),
    boxNotice: state.boxNotice || "",
    standingGrants: state.standingGrants,
  };
}

/** Format minutes as "X h Y min left" or "X min left" when under an hour. */
export function formatRemaining(minutes) {
  const n = Math.max(0, Math.floor(Number(minutes)));
  if (n < 60) return `${n} min left`;
  const hours = Math.floor(n / 60);
  const mins = n % 60;
  return mins ? `${hours} h ${mins} min left` : `${hours} h left`;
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

export function renderPreview(preview, hasProject, { viewport = "desktop" } = {}) {
  const size = ["desktop", "tablet", "mobile"].includes(viewport) ? viewport : "desktop";
  if (!hasProject) return '<p class="fa-app-preview-note">Start building a website or app to preview it here.</p>';
  if (!preview) return '<p class="fa-app-preview-note">Loading the preview…</p>';
  const previewError = preview.error || (preview.ok === false ? "The preview is unavailable." : "");
  if (previewError) {
    const devServer = preview.dev_server;
    const devNote = devServer
      ? `<span class="fa-app-preview-dev-badge">App server found: ${escapeHtml(devServer.kind === "node" ? "package.json" : String(devServer.entry || "Python entrypoint"))}</span>`
      : "";
    return `${devNote}<p class="fa-app-preview-note">${escapeHtml(previewError)}</p>
      <div><button type="button" class="fa-app-secondary" data-action="fix-preview-error">Ask Faraday to fix this</button></div>`;
  }
  if (!preview.found) {
    const devServer = preview.dev_server;
    if (devServer) {
      const source = devServer.kind === "node" ? "package.json" : String(devServer.entry || "Python entrypoint");
      const command = String(devServer.command || "");
      const note = preview.note || `Detected ${source}. Run ${command} to start the app server.`;
      return `<span class="fa-app-preview-dev-badge">App server found: ${escapeHtml(source)}</span>
        <p class="fa-app-preview-note">${escapeHtml(note)}</p>`;
    }
    return '<p class="fa-app-preview-note">No web page yet. Ask Faraday to build one and it will appear right here.</p>';
  }
  const skipped = Array.isArray(preview.skipped) && preview.skipped.length
    ? `<p class="fa-app-preview-note">Not shown: ${escapeHtml(preview.skipped.join(", "))}</p>`
    : "";
  const sizeButton = (value, label) => `<button type="button" class="fa-viewport-btn${size === value ? " is-active" : ""}" data-action="set-viewport" data-viewport="${value}" aria-pressed="${size === value ? "true" : "false"}">${label}</button>`;
  const viewportControls = `<div class="fa-preview-viewports" role="group" aria-label="Preview size">${sizeButton("desktop", "Desktop")}${sizeButton("tablet", "Tablet")}${sizeButton("mobile", "Phone")}</div>`;
  return `<div class="fa-app-preview-bar"><span>${escapeHtml(preview.entry)}</span>${viewportControls}<button type="button" class="fa-app-secondary" data-action="refresh-preview">Refresh</button></div>
    <div class="fa-app-preview-frame" data-viewport="${size}"><iframe class="fa-app-preview" title="Preview of ${escapeAttr(preview.entry)}" sandbox="allow-scripts" referrerpolicy="no-referrer" srcdoc="${escapeAttr(preview.html)}"></iframe></div>${skipped}`;
}

function renderSetupNeedsBanner(setup, { tab = "" } = {}) {
  if (tab === "connections") return "";
  const needs = Array.isArray(setup?.needs) ? setup.needs : [];
  if (!needs.length) return "";
  const first = needs[0];
  const extra = needs.length > 1 ? ` (+${needs.length - 1} more)` : "";
  return `<div class="fa-app-approval fa-app-trust-card" role="status">
    <p class="fa-app-approval-question">${escapeHtml(String(first?.label || "Action needed"))}${escapeHtml(extra)}</p>
    <p class="fa-app-approval-target">${escapeHtml(String(first?.how || ""))}</p>
    <div class="fa-app-approval-actions">
      <button type="button" class="fa-app-secondary" data-action="open-connections">Open Connections</button>
    </div>
  </div>`;
}

function renderImportModal({
  newName = "",
  newTemplate = "",
  creating = false,
  addPath = "",
  addingProject = false,
  found = [],
  finding = false,
  findNote = "",
  errors = {},
}) {
  const discovered = Array.isArray(found) ? found : [];
  const foundCards = discovered.map((item) => {
    const path = String(item?.path ?? "");
    const name = String(item?.name ?? "");
    const kind = FOUND_KIND_LABELS[String(item?.kind ?? "")] || "Project";
    return `<article class="fa-app-found-card">
      <strong class="fa-app-found-name">${escapeHtml(name)}</strong>
      <span class="fa-app-found-kind">${escapeHtml(kind)}</span>
      <small class="fa-app-found-path">${escapeHtml(path)}</small>
      <button type="button" class="fa-app-secondary" data-action="add-found" data-path="${escapeAttr(path)}">Add</button>
    </article>`;
  }).join("");
  const createErr = errors?.create ? `<p class="fa-app-dash-error">${escapeHtml(errors.create)}</p>` : "";
  const addErr = errors?.add ? `<p class="fa-app-dash-error">${escapeHtml(errors.add)}</p>` : "";
  const findErr = errors?.find || errors?.found ? `<p class="fa-app-dash-error">${escapeHtml(errors.find || errors.found)}</p>` : "";
  const note = !foundCards && findNote ? `<p class="fa-app-find-note">${escapeHtml(findNote)}</p>` : "";

  return `<div class="fa-modal-backdrop" role="dialog" aria-modal="true" aria-label="New or import project">
    <div class="fa-modal-card">
      <header class="fa-modal-head">
        <h2>New or import project</h2>
        <button type="button" class="fa-icon-btn" data-action="close-modal" aria-label="Close">${icon("xmark")}</button>
      </header>
      <div class="fa-modal-body">
        <form class="fa-settings-group" data-action="create-project">
          <label for="new-project-name"><strong>Start a new project</strong></label>
          <input id="new-project-name" type="text" name="name" placeholder="Name your project, e.g. My bakery site" autocomplete="off" value="${escapeAttr(newName)}">
          ${renderTemplateChips(newTemplate)}
          ${createErr}
          <div><button type="submit" class="fa-app-primary"${creating ? " disabled" : ""}>Create project</button></div>
        </form>
        <section class="fa-settings-group">
          <div class="fa-settings-group-head">
            <div>
              <strong>Import projects already on this computer</strong>
              <p class="fa-settings-help">Scans Desktop, Documents, Projects, and code folders. Nothing is added until you click Add.</p>
            </div>
            <button type="button" class="fa-app-secondary" data-action="find-projects"${finding ? " disabled" : ""}>${finding ? "Looking…" : "Scan folders"}</button>
          </div>
          ${findErr}${foundCards ? `<div class="fa-found-grid">${foundCards}</div>` : ""}${note}
        </section>
        <details class="fa-app-advanced">
          <summary>Add a folder by path (advanced)</summary>
          <form class="fa-app-add" data-action="add-project">
            <input type="text" name="path" placeholder="/path/to/your/project" autocomplete="off" aria-label="Project folder path" value="${escapeAttr(addPath)}">
            <button type="submit" class="fa-app-secondary"${addingProject ? " disabled" : ""}>Add</button>
          </form>
          ${addErr}
        </details>
      </div>
    </div>
  </div>`;
}

/**
 * The projects a landing composer can offer, newest first and capped so the menu stays short.
 * Only projects that still exist are offered: a stale entry would focus a folder that is gone.
 */
function landingProjectChoices(projects) {
  const rows = Array.isArray(projects) ? projects : [];
  return rows
    .filter((item) => item && item.exists !== false && String(item.path || ""))
    .slice(0, 5)
    .map((item) => ({ path: String(item.path), name: String(item.name || item.path) }));
}

function renderLandingStage({
  draft = "",
  busy = false,
  listening = false,
  routeChoice = "auto",
  modelCatalogue = [],
  modelsError = "",
  modelChoice = "",
  providerChoice = [],
  modelBoxOpen = false,
  routeMenuOpen = false,
  modelPickerSearch = "",
  modelPickerRail = "favorites",
  modelFavorites = [],
  attachedImages = [],
  contextItems = [],
  contextMenuOpen = false,
  contextEntryMode = "",
  contextEntryValue = "",
  until = "",
  untilOpen = false,
  permsChoice = "smart",
  permsMenuOpen = false,
  permsMenuFlip = false,
  permsConfirmFor = "",
  permsConfirmText = "",
  permsConfirmError = "",
  projects = [],
  experienceLevel = "know_a_little",
  showTechnical = false,
  error = "",
}) {
  const normalizedLevel = normalizeExperience(experienceLevel);
  const starterItems = starterPromptsForLevel(normalizedLevel);
  const starterCards = starterItems.map((item) =>
    `<button type="button" class="fa-starter-card" data-action="starter-prompt" data-prompt="${escapeAttr(item.prompt)}">
      <strong>${icon(item.icon || "sparkles")} ${escapeHtml(item.label)}</strong>
      <span>${escapeHtml(item.prompt)}</span>
    </button>`,
  ).join("");
  const errorHtml = error ? `<p class="fa-app-build-error" role="alert">${escapeHtml(error)}</p>` : "";

  return `<div class="fa-app-chat">
    <div class="fa-hero-wrap">
      <div class="fa-hero-head">
        <img class="fa-hero-emblem" src="/faraday/assets/media/faraday-mark-180.png" alt="">
        <h1>What would you like to build today?</h1>
        <p>Tell Faraday in plain English — no coding needed. You can also connect Claude, Gemini, Antigravity, or free assistants anytime.</p>
      </div>
      <div class="fa-starter-grid">${starterCards}</div>
    </div>
    ${errorHtml}
    ${renderComposerBox({
      project: {},
      turns: [],
      draft,
      busy,
      listening,
      routeChoice,
      modelCatalogue,
      modelsError,
      modelChoice,
      providerChoice,
      modelBoxOpen,
      routeMenuOpen,
      modelPickerSearch,
      modelPickerRail,
      modelFavorites,
      attachedImages,
      contextItems,
      contextMenuOpen,
      contextEntryMode,
      contextEntryValue,
      until,
      untilOpen,
      permsChoice,
      permsMenuOpen,
      permsMenuFlip,
      permsConfirmOpen: Boolean(permsConfirmFor),
      permsConfirmText,
      permsConfirmError,
      projectChoices: landingProjectChoices(projects),
      experienceLevel: normalizedLevel,
      showTechnical,
      hasProject: false,
    })}
  </div>`;
}

function renderContextOverview({
  projectPath = "",
  changedFiles = [],
  preview = null,
  contextItems = [],
  busy = false,
  previewViewport = "desktop",
} = {}) {
  const fileCount = Array.isArray(changedFiles) ? changedFiles.length : 0;
  const ctxCount = Array.isArray(contextItems) ? contextItems.length : 0;
  const artifactRows = (Array.isArray(contextItems) ? contextItems : []).slice(0, 6).map((item) => {
    const label = String(item?.path || item?.url || item?.text || item?.type || "Item").split("/").pop();
    return `<div class="fa-ctx-row fa-ctx-sub"><span>${escapeHtml(label)}</span></div>`;
  }).join("");

  return `<div class="fa-ctx-overview">
    <div class="fa-ctx-card">
      <div class="fa-ctx-head">Overview</div>
      <button type="button" class="fa-ctx-row" data-action="review-open"${projectPath ? "" : " disabled"}>
        ${icon("file-lines")} <span>Review</span>
      </button>
      <button type="button" class="fa-ctx-row" data-action="side-tab" data-side="changes">
        ${icon("folder")} <span>Files</span>
        ${fileCount ? `<span class="fa-ctx-badge">${fileCount}</span>` : ""}
      </button>
      <button type="button" class="fa-ctx-row" data-action="dashboard-section" data-section="plugins">
        ${icon("plug")} <span>Plugins</span>
      </button>
      <div class="fa-ctx-divider"></div>
      <div class="fa-ctx-row is-static">
        <span>Assistant</span>
        <span class="fa-ctx-badge">${busy ? "Working" : "Idle"}</span>
      </div>
      <div class="fa-ctx-row is-static">
        <span>Preview</span>
        <span class="fa-ctx-badge">${preview?.found ? "Ready" : preview?.dev_server ? "Server" : "None"}</span>
      </div>
      <div class="fa-ctx-divider"></div>
      <div class="fa-ctx-head">Artifacts <span class="fa-ctx-badge">${ctxCount}</span></div>
      ${artifactRows || `<div class="fa-ctx-empty">No artifacts or context items yet.</div>`}
    </div>
    <div class="fa-ctx-preview-wrap">${renderPreview(preview, Boolean(projectPath), { viewport: previewViewport })}</div>
  </div>`;
}

export function renderShell({
  route = EMPTY_ROUTE,
  projects = [],
  permsByProject = {},
  permsDefault = "smart",
  status = null,
  setup = null,
  setupError = "",
  quotas = null,
  quotasError = "",
  jobsError = "",
  dashboardError = "",
  activeDiff = null,
  activeCopy = null,
  activeReview = null,
  until = "",
  untilOpen = false,
  permsChoice = "smart",
  permsMenuOpen = false,
  permsMenuFlip = false,
  permsConfirmFor = "",
  permsConfirmText = "",
  permsConfirmError = "",
  modelCatalogue = [],
  modelsError = "",
  modelChoice = "",
  providerChoice = [],
  modelBoxOpen = false,
  routeMenuOpen = false,
  devices = null,
  devicesBusy = false,
  devicesError = "",
  devicesNotice = "",
  deviceJoin = null,
  deviceSites = {},
  roster = null,
  rosterPreview = null,
  rosterBusy = false,
  rosterError = "",
  rosterNotice = "",
  models = [],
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
  sideTab = undefined,
  automationsData = null,
  automationsLoading = false,
  automationsBusyName = "",
  automationsError = "",
  automationsNotice = "",
  automationsHistory = null,
  snapshot = null,
  snapshotError = "",
  systemChecks = null,
  systemChecksBusy = false,
  systemChecksError = "",
  systemFixPlan = null,
  systemFixBusyId = "",
  usageHub = null,
  usageHubBusy = "",
  usageHubError = "",
  siteRename = null,
  sitesData = null,
    wbLogs = null, wbLogsUnit = "", wbLogsLoading = false, wbLogsError = "",
  systemSubtab = "status",
  wbPlugins = null, wbPluginSelected = "", wbPluginsLoading = false, wbPluginsError = "", wbPluginsBusy = "", wbPluginsNotice = "",
  wbPluginsTab = "marketplace", wbPluginsSearch = "", wbPluginsCategory = "all", wbPluginsAddons = null, wbPluginsDirectories = null, wbPluginsTools = null, wbPluginsSelectedItem = null, wbPluginsDirDetail = null, wbPluginsDirTicked = null, wbPluginsDirsLoading = false, wbPluginsDirBusy = "",
  wbConnectors = null, wbConnectorsLoading = false, wbConnectorsError = "", wbConnectorsBusy = "", wbConnectorsNotice = "",
  wbSkills = null, wbSkillSelected = "", wbSkill = null, wbSkillsLoading = false, wbSkillsError = "", wbSkillsBusy = false, wbSkillsNotice = "", wbSkillDraft = "", wbSkillPreview = null, wbSkillRevisions = null,
  wbMcp = null, wbMcpSelected = "", wbMcpHealth = null, wbMcpTools = null, wbMcpToolsLoading = false, wbMcpToolsError = "", wbMcpHealthError = "", wbMcpTool = "", wbMcpArgumentsText = "{}", wbMcpCall = null, wbMcpCallLoading = false, wbMcpCallError = "", wbMcpLoading = false, wbMcpError = "", wbMcpBusy = false,
  wbAutonomy = null, wbAutonomyLoading = false, wbAutonomyError = "", wbAutonomyBusy = false, wbAutonomyNotice = "",
  wbScreen = null, wbScreenFrame = null, wbScreenWatching = false, wbScreenLoading = false, wbScreenError = "", wbScreenBusy = false, wbScreenTransport = "", wbScreenRetries = 0,
  wbTasks = null, wbTasksLoading = false, wbTasksError = "", wbTasksBusy = "", wbTasksNotice = "", wbTasksTab = "scheduled", wbTasksSearch = "", wbTasksCreateOpen = false, wbTasksSelected = "",
  wbJournal = null, wbJournalLoading = false, wbJournalError = "",
  sitesError = "",
  siteStudio = null,
  teamTree = null,
  helperJobs = null,
  teamPick = "",
  teamRoute = "",
  teamError = "",
  teamSelected = "",
  teamDraft = { changes: [] },
  teamPreview = null,
  teamPreviewError = "",
  teamConfirm = "",
  teamBusy = false,
  teamAddRole = "",
  teamNotice = "",
  automationsModelPreview = null,
  teamAdvice = [],
  teamAdviceAll = false,
  chatProviders = [],
  signin = null,
  previewViewport = "desktop",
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
  chats = [],
  chatMoveId = "",
  chatQuery = "",
  chatSearchResults = [],
  chatRenameId = "",
  chatRenameValue = "",
  marketState = null,
  marketViewFilter = "catalog",
  sidebarOpen = true,
  drawerOpen = undefined,
  activeModal = "",
  settingsTab = "",
  dashboardSection = "",
  wizardStep = 1,
  theme = "nebula-dark",
  customTheme = null,
  customDraft = null,
  customSlot = "primary",
  customHsv = null,
  customHsvSlot = "",
  wallpaper = "off",
  reducedMotion = false,
  mascotVisible = true,
  tutorEnabled = true,
  tutorCodingTips = false,
  tutorMascot = "nebula",
  showTechnical = false,
  showDevTools = false,
  connectionsTab = "assistants",
  addonsItems = [],
  memorySync = true,
  memorySyncNotice = "",
  apiKeys = null,
  keysBusy = false,
  keysError = "",
  keyEditing = "",
  keyConfirmRemove = "",
  keysNotice = "",
  projectGitStatus = null,
  projectScripts = [],
  projectScriptOpen = false,
  workspaceBarBusy = false,
  workspaceBarNotice = "",
  modelPickerSearch = "",
  modelPickerRail = "favorites",
  modelFavorites = [],
  modelShopTarget = "",
  jobsSubtab = "automations",
  jobsData = null,
  remoteStatus = null,
  boxStatus = null,
  boxLoading = false,
  boxError = "",
  boxBusy = false,
  boxNotice = "",
  standingGrants = undefined,
  errors = {},
} = {}) {
  const resolvedSetupError = setupError || errors?.setup || "";
  const resolvedJobsError = jobsError || errors?.jobs || "";
  const resolvedDashboardError = dashboardError || errors?.dashboard || "";
  const resolvedQuotasError = quotasError || errors?.quotas || "";
  const experienceLevel = normalizeExperience(setup?.experience_level);
  const flags = uiLevelFlags(experienceLevel, showTechnical);
  // Plain labels: what an action asks, before it happens. Each project row shows the tier it
  // will run with, so a reader never has to open the picker to find out.
  const simpleLabels = flags.simpleLabels;
  const permsLabel = (path) => PERMS_LABELS[String(permsByProject?.[path] || permsDefault || "smart")] || PERMS_LABELS.smart;
  const effectiveShowDevTools = showDevTools || flags.showDevTools;
  const tab = route?.tab === "connections" || route?.tab === "addons"
    ? "connections"
    : route?.tab === "dashboard" || route?.tab === "automations"
      ? "dashboard"
      : "build";
  const section = route?.tab === "automations" ? "automations" : dashboardSectionId(route?.section);
  const projectPath = String(route?.project || "");
  const onChat = isChatKey(projectPath);
  const chat = onChat ? (Array.isArray(chats) ? chats : []).find((item) => chatKey(item?.id) === projectPath) : null;
  // A chat has no folder of its own until it is moved into a project.
  const workspacePath = onChat ? String(chat?.project || "") : projectPath;
  const project = projects.find((item) => item?.path === (onChat ? workspacePath : projectPath));
  const projectName = onChat ? chatTitle(chat) : project ? String(project.name ?? "") : projectPath;
  const selectedTurns = Array.isArray(turns) ? turns : [];
  const selectedProjectName = tab === "dashboard"
    ? "Dashboard"
    : projectPath
      ? escapeHtml(projectName || projectPath)
      : "Faraday";

  const projectRows = projects.length
    ? projects.map((item) => {
        const path = String(item?.path ?? "");
        const name = String(item?.name ?? "");
        const active = (!onChat && path === projectPath && tab === "build") || (onChat && workspacePath === path && tab === "build");
        return `<div class="fa-app-project-row">
          <button type="button" class="fa-app-project${active ? " is-active" : ""}" data-project-path="${escapeAttr(path)}" title="${escapeAttr(path)}">
            ${icon("folder")}
            <span class="fa-app-project-name">${escapeHtml(name)}</span>
            ${item?.exists === false ? '<span class="fa-app-project-missing">missing</span>' : ""}
            ${simpleLabels ? `<span class="fa-app-project-approved">${icon("shield")} ${escapeHtml(permsLabel(path))}</span>` : ""}
          </button>
          <button type="button" class="fa-app-chat-action" data-action="new-project-chat" data-path="${escapeAttr(path)}" aria-label="New chat in ${escapeAttr(name)}" title="New chat in ${escapeAttr(name)}">${icon("plus")}</button>
          <button type="button" class="fa-app-project-remove" data-action="remove-project" data-path="${escapeAttr(path)}" aria-label="Remove ${escapeAttr(name)}">×</button>
        </div>`;
      }).join("")
    : '<p class="fa-app-project-empty">No projects yet. Add a folder, or ask Faraday to start one.</p>';
  const chatRows = renderChatRows(chats, { activeKey: tab === "build" ? projectPath : "", projects, query: chatQuery, renamingId: chatRenameId, renameValue: chatRenameValue, searchResults: chatSearchResults });
  const moveChat = chatMoveId ? (Array.isArray(chats) ? chats : []).find((item) => String(item?.id) === String(chatMoveId)) : null;
  const moveMenu = moveChat ? renderMoveMenu(moveChat, projects) : "";

  const remaining = status && status.remaining !== undefined && status.remaining !== null
    ? Number(status.remaining)
    : Number.NaN;
  const usageLabel = Number.isFinite(remaining) ? formatRemaining(Math.max(0, Math.floor(remaining))) : "";
  const statusTone = busy ? "is-working" : Number.isFinite(remaining) && remaining <= 5 ? "is-warn" : "";
  // Only a measured figure is shown: before the first answer it is checking, after a failed one it says so.
  const statusLabel = busy
    ? "Working"
    : Number.isFinite(remaining)
      ? formatRemaining(Math.max(0, Math.floor(remaining)))
      : errors?.status
        ? "Unavailable"
        : "Checking";

  const changedFiles = collectChangedFiles(selectedTurns);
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

  const changeList = changedFiles.length
    ? `<ul class="fa-app-changes-list">${changedFiles.map((path) =>
        `<li><button type="button" class="fa-app-change" data-action="inspect-diff" data-file="${escapeAttr(path)}">${escapeHtml(path)}</button></li>`,
      ).join("")}</ul>`
    : '<p class="fa-app-preview-note">Files Faraday creates or updates will show up here.</p>';
  const copyPanel = renderCopyButton(selectedTurns, busy) + renderCopyPanel(activeCopy);

  const hasArtifacts = Boolean(preview?.found || changedFiles.length || diffFile || activeCopy || activeReview);
  // "Ready" promises a preview to look at, so it needs one the server found.
  const previewReady = preview?.found === true;
  const effectiveSideTab = sideTab || (diffFile || activeCopy || activeReview ? "changes" : "preview");
  const effectiveDrawerOpen = drawerOpen === undefined
    ? Boolean(diffFile || activeCopy || activeReview || sideTab === "changes" || (effectiveSideTab === "preview" && preview?.found))
    : Boolean(drawerOpen);
  const showDrawer = tab === "build" && Boolean(projectPath) && (!onChat || Boolean(workspacePath)) && effectiveDrawerOpen;

  const buildMain = projectPath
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
        permsChoice,
        permsMenuOpen,
        permsMenuFlip,
        permsConfirmOpen: Boolean(permsConfirmFor),
        permsConfirmText,
        permsConfirmError,
        modelCatalogue,
        modelsError,
        modelChoice,
        providerChoice,
        modelBoxOpen,
        attachedImages,
        routeMenuOpen,
        modelPickerSearch,
        modelPickerRail,
        modelFavorites,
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
        experienceLevel,
        showTechnical,
        hasPreview: Boolean(preview?.found),
      })
    : renderLandingStage({
        draft,
        busy,
        listening,
        routeChoice,
        modelCatalogue,
        modelsError,
        modelChoice,
        providerChoice,
        modelBoxOpen,
        routeMenuOpen,
        modelPickerSearch,
        modelPickerRail,
        modelFavorites,
        attachedImages,
        contextItems,
        contextMenuOpen,
        contextEntryMode,
        contextEntryValue,
        until,
        untilOpen,
        permsChoice,
        permsMenuOpen,
        permsMenuFlip,
        permsConfirmFor,
        permsConfirmText,
        permsConfirmError,
        projects,
        experienceLevel,
        showTechnical,
        error: "",
      });

  const activeSide = effectiveSideTab === "preview" ? "preview" : "changes";
  const drawerHtml = showDrawer
    ? `<aside class="fa-app-changes" aria-label="Context overview and changes">
        <div class="fa-drawer-head">
          <div class="fa-app-side-tabs" role="tablist" aria-label="Context panels">
            <button type="button" role="tab" id="fa-side-tab-preview" class="fa-app-side-tab${activeSide === "preview" ? " is-active" : ""}" data-action="side-tab" data-side="preview" aria-selected="${activeSide === "preview"}" aria-controls="fa-side-panel-preview">Preview</button>
            <button type="button" role="tab" id="fa-side-tab-changes" class="fa-app-side-tab${activeSide === "changes" ? " is-active" : ""}" data-action="side-tab" data-side="changes" aria-selected="${activeSide === "changes"}" aria-controls="fa-side-panel-changes">${flags.simpleLabels ? "Files" : "Changes"}</button>
          </div>
          <button type="button" class="fa-icon-btn" data-action="close-drawer" aria-label="Close panel">${icon("xmark")}</button>
        </div>
        <div id="fa-side-panel-${activeSide}" class="fa-app-side-panel" role="tabpanel" aria-labelledby="fa-side-tab-${activeSide}">
        ${activeSide === "preview"
          ? renderContextOverview({ projectPath, changedFiles, preview, contextItems, busy, previewViewport })
          : `${changeList}${diffPanel}${copyPanel}${renderReviewPanel(activeReview)}`}
        </div>
      </aside>`
    : "";

  const devicesProps = {
    devices,
    devicesBusy,
    devicesError,
    devicesNotice,
    deviceJoin,
    deviceSites,
    projects,
  };
  const dashboardBody = () => {
    if (section === "automations") {
      return renderAppAutomations({
        data: automationsData,
        loading: automationsLoading,
        error: automationsError,
        jobsError: resolvedJobsError,
        busyName: automationsBusyName,
        notice: automationsNotice,
        history: automationsHistory,
        catalogue: modelCatalogue,
        jobsSubtab,
        jobsData,
        modelPreview: automationsModelPreview,
      });
    }
    if (section === "deploy") return renderDashboardDeploy(renderDevicesPanel(devicesProps), renderRemoteControlPanel(remoteStatus || {}));
    if (section === "team") {
      const teamTab = helperJobs?.tab === "jobs" ? "jobs" : "positions";
      const teamPanel = teamTab === "jobs"
        ? renderHelpersByJob(helperJobs || {})
        : renderTeamTree({ tree: teamTree, route: teamRoute, error: teamError, selected: teamSelected, draft: teamDraft, catalogue: modelCatalogue, chatProviders, preview: teamPreview, previewError: teamPreviewError, confirm: teamConfirm, busy: teamBusy, addRole: teamAddRole, notice: teamNotice, advice: teamAdvice, adviceAll: teamAdviceAll });
      return renderDashboardTeam(`${renderTeamTabs(teamTab)}<div id="fa-team-panel-${teamTab}" role="tabpanel" aria-labelledby="fa-team-tab-${teamTab}">${teamPanel}</div>`);
    }
    if (section === "system") {
      return renderDashboardSystem({
        snapshot,
        snapshotError,
        setup,
        setupError: resolvedSetupError,
        checks: systemChecks,
        checksBusy: systemChecksBusy,
        checksError: systemChecksError,
        fixPlan: systemFixPlan,
        fixBusyId: systemFixBusyId,
        systemSubtab,
        logs: wbLogs,
        logsUnit: wbLogsUnit,
        logsLoading: wbLogsLoading,
        logsError: wbLogsError,
      });
    }
    if (section === "usage") return renderDashboardUsage(renderUsageTab({ quotas, quotasError: resolvedQuotasError, dashboardData, dashboardError: resolvedDashboardError, usageHub, usageHubBusy, usageHubError }));
    if (section === "mcp") {
      const server = (wbMcp?.servers || []).find((s) => s.id === wbMcpSelected) || null;
      return renderDashboardMcp({ mcp: wbMcp, selected: wbMcpSelected, server, health: wbMcpHealth, tools: wbMcpTools, toolsLoading: wbMcpToolsLoading, toolsError: wbMcpToolsError, healthError: wbMcpHealthError, tool: wbMcpTool, argumentsText: wbMcpArgumentsText, call: wbMcpCall, callLoading: wbMcpCallLoading, callError: wbMcpCallError, loading: wbMcpLoading, error: wbMcpError, busy: wbMcpBusy });
    }
    if (section === "plugins") {
      return renderDashboardPlugins({
        plugins: wbPlugins,
        selected: wbPluginSelected,
        loading: wbPluginsLoading,
        error: wbPluginsError,
        busy: wbPluginsBusy,
        notice: wbPluginsNotice,
        tab: wbPluginsTab,
        search: wbPluginsSearch,
        category: wbPluginsCategory,
        addons: wbPluginsAddons,
        directories: wbPluginsDirectories,
        tools: wbPluginsTools,
        selectedItem: wbPluginsSelectedItem,
        dirDetail: wbPluginsDirDetail,
        dirTicked: wbPluginsDirTicked,
        dirsLoading: wbPluginsDirsLoading,
        dirBusy: wbPluginsDirBusy,
      });
    }
    if (section === "connectors") {
      return renderDashboardConnectors({ connectors: wbConnectors, loading: wbConnectorsLoading, error: wbConnectorsError, busy: wbConnectorsBusy, notice: wbConnectorsNotice });
    }
    if (section === "skills") {
      return renderDashboardSkills({ skills: wbSkills, selected: wbSkillSelected, skill: wbSkill, loading: wbSkillsLoading, error: wbSkillsError, busy: wbSkillsBusy, notice: wbSkillsNotice, draft: wbSkillDraft, preview: wbSkillPreview, revisions: wbSkillRevisions });
    }
    if (section === "autonomy") {
      return renderDashboardAutonomy({ status: wbAutonomy, loading: wbAutonomyLoading, error: wbAutonomyError, busy: wbAutonomyBusy, notice: wbAutonomyNotice });
    }
    if (section === "screen") {
      return renderDashboardScreen({ status: wbScreen, frame: wbScreenFrame, watching: wbScreenWatching, loading: wbScreenLoading, error: wbScreenError, busy: wbScreenBusy, transport: wbScreenTransport, retries: wbScreenRetries });
    }
    if (section === "tasks") {
      return renderDashboardTasks({ jobs: wbTasks, loading: wbTasksLoading, error: wbTasksError, busy: wbTasksBusy, notice: wbTasksNotice, tab: wbTasksTab, search: wbTasksSearch, createOpen: wbTasksCreateOpen, selected: wbTasksSelected });
    }
    if (section === "journal") {
      return renderDashboardJournal({ journal: wbJournal, loading: wbJournalLoading, error: wbJournalError });
    }
    return renderDashboardOverview({ snapshot, snapshotError, setup, setupError: resolvedSetupError, automations: automationsData, devices, sitesData, sitesError, timeLeftLabel: usageLabel, siteRename, showDevTools: Boolean(flags.showDevTools) });
  };

  const body = tab === "dashboard"
    ? dashboardBody()
    : tab === "connections"
    ? renderConnectionsHub({
        activeTab: connectionsTab,
        showDevTools: effectiveShowDevTools,
        experienceLevel,
        addonsItems,
        setup,
        setupError: resolvedSetupError,
        marketState,
        marketViewFilter,
        memorySyncNotice,
        apiKeys,
        keysBusy,
        keysError,
        keyEditing,
        keyConfirmRemove,
        keysNotice,
      })
    : `<div class="fa-app-build${showDrawer ? " has-drawer" : ""}">
        <main class="fa-app-workspace">
          <section class="${projectPath ? "fa-app-build-pane" : "fa-app-build-empty"}" aria-label="Build">
            ${buildMain}${projectPath ? renderTreeChoice(treeChoice) : ""}
          </section>
        </main>
        ${drawerHtml}
      </div>`;

  let modalHtml = "";
  if (activeModal === "wizard") {
    modalHtml = renderOnboardingWizard({
      wizardStep,
      experienceLevel,
      experienceError,
      tutorEnabled,
      tutorMascot,
      addonsItems,
      setupNeeds: setup?.needs,
      setup,
      setupError: resolvedSetupError,
      memorySync,
      found,
      finding,
      findNote,
    });
  } else if (activeModal === "settings") {
    const resolvedSettingsTab = settingsTab || "general";
    modalHtml = renderSettingsModal({
      settingsTab: resolvedSettingsTab,
      experienceLevel,
      experienceError,
      showTechnical,
      theme,
      customTheme,
      customDraft,
      customSlot,
      customHsv,
      customHsvSlot,
      wallpaper,
      reducedMotion,
      mascotVisible,
      tutorEnabled,
      tutorCodingTips,
      tutorMascot,
      quotas,
      quotasError: resolvedQuotasError,
      usageHub,
      usageHubBusy,
      usageHubError,
      dashboardData,
      dashboardError: resolvedDashboardError,
      roster,
      rosterPreview,
      rosterBusy,
      rosterError,
      rosterNotice,
      teamTree,
      teamPick,
      models,
      modelShopTarget,
      boxStatus,
      boxLoading,
      boxError,
      boxBusy,
      boxNotice,
      standingGrants,
    });
  } else if (activeModal === "signin") {
    modalHtml = renderSigninModal({ signin, setup, setupError: resolvedSetupError });
  } else if (activeModal === "site-studio") {
    modalHtml = renderSiteStudioModal(siteStudio);
  } else if (activeModal === "import") {
    modalHtml = renderImportModal({
      newName,
      newTemplate,
      creating,
      addPath,
      addingProject,
      found,
      finding,
      findNote,
      errors,
    });
  }

  return `<div class="fa-app-shell${sidebarOpen ? "" : " is-sidebar-collapsed"}${showDrawer ? " has-drawer" : ""}" data-tab="${escapeAttr(tab)}" data-wallpaper="${escapeAttr(wallpaper || "off")}" data-reduced-motion="${reducedMotion ? "true" : "false"}">
    <canvas class="fa-app-wallpaper" id="fa-app-wallpaper" aria-hidden="true"></canvas>
    ${sidebarOpen ? '<button type="button" class="fa-sidebar-scrim" data-action="toggle-sidebar" aria-label="Close the menu"></button>' : ""}
    <aside class="fa-sidebar" aria-label="Sidebar">
      <div class="fa-sidebar-head">
        <button type="button" class="fa-brand-lockup" data-action="go-home" aria-label="Faraday-Agent home">
          <img class="fa-brand-mark" src="/faraday/assets/media/faraday-mark-32.png" alt="">
          <span class="fa-brand-name">Faraday-Agent</span>
        </button>
        <button type="button" class="fa-icon-btn" data-action="toggle-sidebar" aria-label="Collapse sidebar" title="Toggle sidebar">${icon("sidebar")}</button>
      </div>
${tab === "dashboard" ? `      <div class="fa-sidebar-actions">
        <button type="button" class="fa-new-chat-btn" data-action="go-home">${icon("chevron-left")} Back to the App</button>
      </div>
      <div class="fa-sidebar-section-label"><span>Dashboard</span></div>
      <nav class="fa-dash-nav" aria-label="Dashboard menu">${renderDashboardNav(section, icon, { showDevTools: Boolean(flags.showDevTools) })}</nav>
      <nav class="fa-sidebar-foot" aria-label="Workspace menu">
        <button type="button" class="fa-sidebar-nav-btn" data-action="open-connections">${icon("plug")} <span>Connections</span></button>
        <a class="fa-sidebar-nav-btn" href="/faraday/live.html">${icon("mic")} <span>Live Voice</span></a>
        <button type="button" class="fa-sidebar-nav-btn" data-action="open-settings">${icon("sliders")} <span>Settings</span></button>
      </nav>
` : `      <div class="fa-sidebar-actions">
        <button type="button" class="fa-new-chat-btn" data-action="go-home">${icon("plus")} New chat</button>
      </div>
      <div class="fa-sidebar-section-label"><span>Chats</span></div>
      ${renderChatSearch(chatQuery)}
      <div class="fa-chat-list">${chatRows}</div>
      ${moveMenu}
      <div class="fa-sidebar-section-label">
        <span>Projects</span>
        <button type="button" class="fa-sidebar-import-link" data-action="open-import-modal">Add project</button>
      </div>
      <div class="fa-project-list">${projectRows}</div>
      <nav class="fa-sidebar-foot" aria-label="Workspace menu">
        <button type="button" class="fa-sidebar-nav-btn" data-action="open-dashboard">${icon("display")} <span>Dashboard</span>${usageLabel ? `<span class="fa-sidebar-usage-pill">${escapeHtml(usageLabel)}</span>` : ""}</button>
        <button type="button" class="fa-sidebar-nav-btn${tab === "connections" ? " is-active" : ""}" data-action="open-connections">${icon("plug")} <span>Connections</span></button>
        <a class="fa-sidebar-nav-btn" href="/faraday/live.html">${icon("mic")} <span>Live Voice</span></a>
        <button type="button" class="fa-sidebar-nav-btn" data-action="open-settings">${icon("sliders")} <span>Settings</span></button>
      </nav>
`}
    </aside>
    <div class="fa-main-col">
      <header class="fa-app-topbar">
        <div class="fa-topbar-left">
          ${sidebarOpen ? "" : `<button type="button" class="fa-icon-btn" data-action="toggle-sidebar" aria-label="Open sidebar">${icon("sidebar")}</button>`}
          <strong class="fa-app-project-title">${selectedProjectName}</strong>
        </div>
        <div class="fa-topbar-right">
          ${tab === "build" && workspacePath ? `<button type="button" class="fa-app-secondary" data-action="new-project-chat" data-path="${escapeAttr(workspacePath)}" title="Start a fresh chat in this project">${icon("plus")} New chat</button>` : ""}
          ${tab === "build" && workspacePath ? renderWorkspaceBar({
            projectPath: workspacePath,
            gitStatus: projectGitStatus,
            scripts: projectScripts,
            scriptOpen: projectScriptOpen,
            busy: workspaceBarBusy,
            notice: workspaceBarNotice,
            showDevTools: Boolean(flags.showDevTools),
          }) : ""}
          <button type="button" class="fa-mascot-toggle${mascotVisible ? " is-active" : ""}" data-action="toggle-mascot" aria-pressed="${mascotVisible}" title="${mascotVisible ? "Hide floating mascot" : "Show floating mascot"}">
            <span class="fa-mascot-toggle-dot" aria-hidden="true"></span>
            <span>Mascot</span>
          </button>
          <button type="button" class="fa-status-dot ${statusTone}" data-action="open-usage" title="View usage & computer time">${escapeHtml(statusLabel)}</button>
          ${tab === "build" && projectPath && (!onChat || workspacePath) ? `<button type="button" class="fa-drawer-toggle${showDrawer ? " is-active" : ""}" data-action="toggle-drawer">${icon("eye")} Preview &amp; files${previewReady && !showDrawer ? '<span class="fa-drawer-badge">Ready</span>' : ""}</button>` : ""}
        </div>
      </header>
      <p class="fa-app-error" id="app-error" role="alert"${error ? `>${escapeHtml(error)}` : " hidden"}></p>
      ${renderSetupNeedsBanner(setup, { tab })}
      <div id="fa-app-trust"></div>
      <section class="fa-app-body">${body}</section>
    </div>
    <div id="fa-app-tutor"></div>
    ${modalHtml}
  </div>`;
}

export { renderShell as renderAppShell };
