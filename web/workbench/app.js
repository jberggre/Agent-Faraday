import { WorkbenchApi } from "./api.js";
import {
  SECTION_LABELS,
  createRouter,
  parseHash,
  sectionForRoute,
} from "./router.js";
import {
  isActiveRunStatus,
  mergeApproval,
  moveItem,
  normalizePreferences,
  runStatusForApproval,
} from "./state.js";
import { captureScroll, restoreScroll } from "./scroll-preserve.js";
import { findMark, focusMark } from "./latest.js";
import { Wallpaper } from "./components/wallpaper.js";
import { renderNav } from "./components/nav.js";
import { renderPalette, filterPalette } from "./components/command-palette.js";
import { renderHome } from "./views/home.js";
import { renderChat } from "./views/chat.js";
import { renderRuns } from "./views/runs.js";
import { renderCustomize } from "./views/customize.js";
import {
  ensureLogsSelection,
  logUnitNames,
  renderDaemons,
  renderLogs,
  renderNetwork,
  renderNotConnected,
  renderWebsite,
  syncLogsSelection,
} from "./views/system.js";
import { renderAutomations } from "./views/automations.js";
import { renderAgents } from "./views/agents.js";
import { renderKnowledge } from "./views/knowledge.js";
import { renderMcp } from "./views/mcp.js";
import { renderPlugins } from "./views/plugins.js";
import { renderSettings } from "./views/settings.js";
import { renderWork } from "./views/work.js";
import { renderConnectors } from "./views/connectors.js";
import { renderAutonomy } from "./views/autonomy.js";
import { renderScreen } from "./views/screen.js";
import { SCREEN_POLL_MS, isCaptureRefusal, retryDelay, transportMessage } from "./screen-poll.js";
import { downloadText, escapeHtml, fmtTime, icon, statusBadge } from "./ui.js";

const MAX_EVENTS = 400;
const MAX_RUN_POLL_ATTEMPTS = 20;
const SYSTEM_SECTIONS = new Set(["website", "network", "daemons", "automations", "logs"]);
const TERMINAL_EVENT_KINDS = new Set(["run.done", "run.failed", "run.cancelled"]);
let runRenderPending = false;
let runRenderFrame = 0;

const state = {
  root: null,
  mounted: false,
  visible: false,
  loaded: false,
  router: createRouter(),
  api: new WorkbenchApi(),
  route: parseHash(globalThis.location?.hash || ""),
  bootstrap: null,
  preferences: normalizePreferences({}),
  conversations: [],
  conversationQuery: "",
  conversation: null,
  run: null,
  events: [],
  approvals: [],
  recentRuns: [],
  draft: "",
  workspace: "",
  workspaces: [],
  mode: "build",
  perms: "smart",
  busy: false,
  runBusy: false,
  error: "",
  snapshot: null,
  snapshotError: "",
  snapshotLoading: false,
  logs: null,
  logsError: "",
  logsLoading: false,
  logsUnit: "",
  logsRequest: 0,
  automations: null,
  automationsError: "",
  automationsLoading: false,
  automationsRequest: 0,
  workspacesPayload: null,
  workspacesError: "",
  workspacesLoading: false,
  workspacesRequest: 0,
  workDraft: "",
  workNotice: "",
  agentsPayload: null,
  agentsError: "",
  agentsLoading: false,
  agentsRequest: 0,
  agentRun: null,
  agentBusy: false,
  agentPrompt: "",
  customizationPayload: null,
  customizationRevisions: null,
  customizationError: "",
  customizationLoading: false,
  customizationRequest: 0,
  rosterDraft: "",
  rosterPreview: null,
  rosterBusy: false,
  rosterNotice: "",
  knowledgePayload: null,
  knowledgeRevisions: null,
  knowledgeError: "",
  knowledgeLoading: false,
  knowledgeRequest: 0,
  knowledgeSelected: "",
  knowledgeSkill: null,
  knowledgeDraft: "",
  knowledgePreview: null,
  knowledgeBusy: false,
  knowledgeNotice: "",
  knowledgeSkillRequest: 0,
  mcpPayload: null,
  mcpError: "",
  mcpLoading: false,
  mcpRequest: 0,
  mcpSelected: "",
  mcpHealth: null,
  mcpTools: null,
  mcpToolsLoading: false,
  mcpToolsError: "",
  mcpHealthError: "",
  mcpTool: "",
  mcpArguments: "{}",
  mcpCall: null,
  mcpCallError: "",
  mcpBusy: false,
  pluginsPayload: null,
  pluginsError: "",
  pluginsLoading: false,
  pluginsRequest: 0,
  pluginSelected: "",
  pluginBusy: false,
  pluginNotice: "",
  settingsPayload: null,
  settingsRevisions: null,
  settingsError: "",
  settingsLoading: false,
  settingsRequest: 0,
  settingsPreview: null,
  settingsBusy: false,
  settingsNotice: "",
  automationDraft: null,
  automationPreview: null,
  automationHistory: null,
  automationHistoryName: "",
  automationHistoryLoading: false,
  automationHistoryError: "",
  automationNotice: "",
  automationBusy: false,
  saved: "",
  sidebarCollapsed: false,
  inspectorOpen: globalThis.innerWidth ? globalThis.innerWidth > 940 : true,
  collapsedWidgets: [],
  paletteOpen: false,
  paletteQuery: "",
  paletteSelected: 0,
  stream: null,
  seenEvents: new Set(),
  wallpaper: null,
  connectorsPayload: null,
  connectorsError: "",
  connectorsLoading: false,
  connectorsRequest: 0,
  connectorsBusy: "",
  connectorsNotice: "",
  connectorResult: null,
  autonomyPayload: null,
  autonomyError: "",
  autonomyLoading: false,
  autonomyRequest: 0,
  mcpHealthRequest: 0,
  mcpToolsRequest: 0,
  conversationRequest: 0,
  runRequest: 0,
  runPollTimer: 0,
  runPollAttempts: 0,
  autonomyBusy: false,
  autonomyNotice: "",
  screenPayload: null,
  screenError: "",
  screenLoading: false,
  screenFrame: null,
  screenTimer: null,
  screenBusy: false,
  screenWatching: false,
  screenRefused: false,
  screenTransport: "",
  screenRetries: 0,
};

function activeSection() {
  return sectionForRoute(state.route);
}

function routeName() {
  if (state.route.name === "customize") return "Customize";
  if (state.route.name === "chat") return "Chat";
  if (state.route.name === "runs") return "Run inspector";
  return SECTION_LABELS[state.route.name] || "Home";
}

function setError(error) {
  state.error = error?.message || String(error || "");
}

function clearError() {
  state.error = "";
}

function captureInputs() {
  if (!state.root) return;
  const prompt = state.root.querySelector("#fw-prompt");
  if (prompt) state.draft = prompt.value;
  const workspace = state.root.querySelector("#fw-workspace");
  if (workspace) state.workspace = workspace.value;
  const workPrompt = state.root.querySelector("#fw-work-prompt");
  if (workPrompt) state.workDraft = workPrompt.value;
  const agentPrompt = state.root.querySelector("#fw-agent-prompt");
  if (agentPrompt) state.agentPrompt = agentPrompt.value;
  const rosterDraft = state.root.querySelector("#fw-roster-draft");
  if (rosterDraft) state.rosterDraft = rosterDraft.value;
  const skillDraft = state.root.querySelector("#fw-skill-draft");
  if (skillDraft) state.knowledgeDraft = skillDraft.value;
  const mcpArguments = state.root.querySelector("#fw-mcp-arguments");
  if (mcpArguments) state.mcpArguments = mcpArguments.value;
  const search = state.root.querySelector("#fw-conv-search input");
  if (search) state.conversationQuery = search.value;
  const palette = state.root.querySelector("#fw-palette-input");
  if (palette) state.paletteQuery = palette.value;
}

function captureFocus() {
  const active = document.activeElement;
  if (!active || active === state.root || !state.root.contains(active)) return null;
  const mark = focusMark(state.root, active);
  try {
    if (typeof active.selectionStart === "number") {
      mark.selection = [active.selectionStart, active.selectionEnd];
    }
  } catch {
    // Inputs without a selectable range keep their default caret.
  }
  return mark;
}

function restoreFocus(saved) {
  if (!saved) return;
  const next = findMark(state.root, saved, (value) => (globalThis.CSS?.escape ? globalThis.CSS.escape(value) : value));
  if (!next || next.disabled || !state.root.contains(next) || typeof next.focus !== "function") return;
  if (document.activeElement !== next) next.focus({ preventScroll: true });
  if (saved.selection && typeof next.setSelectionRange === "function") {
    try {
      next.setSelectionRange(saved.selection[0], saved.selection[1]);
    } catch {
      // inputs without a selectable range keep its default caret
    }
  }
}

function render() {
  if (!state.root) return;
  captureInputs();
  const savedFocus = captureFocus();
  const scrollRoute = `${state.route.name}:${state.route.id || ""}:${state.route.sub || ""}`;
  const savedScroll = state.scrollRoute === scrollRoute ? captureScroll(state.root) : [];
  state.scrollRoute = scrollRoute;
  const section = activeSection();
  const main = state.root;
  const view = viewHtml();
  const inspector = inspectorHtml();
  main.innerHTML = `<div class="fw-app${state.sidebarCollapsed ? " is-sidebar-collapsed" : ""}${state.inspectorOpen ? "" : " is-inspector-hidden"}" data-wallpaper="${escapeHtml(state.preferences.wallpaper)}">
    <canvas class="fw-wallpaper" id="fw-wallpaper" aria-hidden="true"></canvas>
    ${renderNav({ activeSection: section, activeRoute: state.route.name, preferences: state.preferences, collapsed: state.sidebarCollapsed })}
    <div class="fw-main">
      <header class="fw-topbar">
        <div class="fw-breadcrumb"><button type="button" class="fw-icon-btn fw-mobile-nav" data-action="toggle-sidebar" aria-label="Toggle navigation">${icon("bars")}</button><span>Faraday</span><b>/</b><strong>${escapeHtml(routeName())}</strong></div>
        <div class="fw-top-actions">
          <span class="fw-live${state.stream ? " is-live" : ""}" role="status"><span class="fw-pulse"></span>${state.stream ? "Live" : "Local"}</span>
          <button type="button" class="fw-icon-btn" data-action="refresh" aria-label="Refresh" title="Refresh">${icon("rotate")}</button>
          <button type="button" class="fw-icon-btn" data-action="open-palette" aria-label="Command palette" title="Ctrl+K">${icon("terminal")}</button>
          <button type="button" class="fw-icon-btn${state.inspectorOpen ? " is-active" : ""}" data-action="toggle-inspector" aria-label="Toggle inspector" title="Ctrl+R">${icon("table-columns")}</button>
        </div>
      </header>
      <div class="fw-content">${view}</div>
    </div>
    <aside class="fw-inspector${state.inspectorOpen ? "" : " is-hidden"}" aria-label="Inspector">${inspector}</aside>
    ${renderPalette({ open: state.paletteOpen, query: state.paletteQuery, selected: state.paletteSelected })}
  </div>`;
  const canvas = state.root.querySelector("#fw-wallpaper");
  if (canvas) {
    state.wallpaper ||= new Wallpaper(canvas);
    state.wallpaper.canvas = canvas;
    state.wallpaper.setMode(state.preferences.wallpaper, { reducedMotion: state.preferences.reduced_motion });
  }
  if (state.paletteOpen) {
    const paletteInput = document.getElementById("fw-palette-input");
    if (paletteInput && state.root.contains(paletteInput) && typeof paletteInput.focus === "function") {
      if (document.activeElement !== paletteInput) paletteInput.focus({ preventScroll: true });
    }
  } else {
    restoreFocus(savedFocus);
  }
  restoreScroll(state.root, savedScroll, { defaultBottom: ".fw-chat-scroll" });
  if (state.route.name === "screen") applyScreenFrame();
}

function viewHtml() {
  if (state.route.name === "customize") {
    return renderCustomize({ preferences: state.preferences, busy: state.busy, error: state.error, saved: state.saved });
  }
  if (state.route.name === "chat") {
    return renderChat({
      conversation: state.conversation,
      conversations: state.conversations,
      query: state.conversationQuery,
      run: state.run,
      events: state.events,
      approvals: state.approvals,
      draft: state.draft,
      workspace: state.workspace,
      workspaces: state.workspaces,
      mode: state.mode,
      perms: state.perms,
      busy: state.runBusy,
      error: state.error,
    });
  }
  if (state.route.name === "runs") {
    return renderRuns({
      run: state.run,
      events: state.events,
      approvals: state.approvals,
      busy: state.runBusy,
      error: state.error,
    });
  }
  if (state.route.name === "home") {
    return renderHome({
      bootstrap: state.bootstrap,
      preferences: state.preferences,
      conversations: state.conversations,
      activeRun: state.recentRuns[0] || null,
      recentRuns: state.recentRuns,
      collapsedWidgets: state.collapsedWidgets,
      error: state.error,
      busy: state.busy,
    });
  }
  if (state.route.name === "connectors") {
    return renderConnectors({
      catalog: state.connectorsPayload,
      loading: state.connectorsLoading,
      error: state.connectorsError,
      busy: state.connectorsBusy,
      notice: state.connectorsNotice,
      result: state.connectorResult,
    });
  }
  if (state.route.name === "autonomy") {
    return renderAutonomy({
      status: state.autonomyPayload,
      loading: state.autonomyLoading,
      error: state.autonomyError,
      busy: state.autonomyBusy,
      notice: state.autonomyNotice,
    });
  }
  if (state.route.name === "screen") {
    return renderScreen({
      status: state.screenPayload,
      frame: state.screenFrame,
      watching: state.screenWatching,
      loading: state.screenLoading,
      error: state.screenError,
      busy: state.screenBusy,
      transport: state.screenTransport,
      retries: state.screenRetries,
    });
  }
  const systemProps = {
    snapshot: state.snapshot,
    loading: state.snapshotLoading,
    error: state.snapshotError,
  };
  if (state.route.name === "website") {
    if (state.route.sub === "knowledge") {
      return renderKnowledge({
        skills: state.knowledgePayload,
        selected: state.knowledgeSelected,
        skill: state.knowledgeSkill,
        loading: state.knowledgeLoading,
        error: state.knowledgeError || state.error,
        busy: state.knowledgeBusy,
        notice: state.knowledgeNotice,
        draft: state.knowledgeDraft,
        preview: state.knowledgePreview,
        revisions: state.knowledgeRevisions,
      });
    }
    return renderWebsite({ ...systemProps, sub: state.route.sub });
  }
  if (state.route.name === "network") return renderNetwork(systemProps);
  if (state.route.name === "daemons") return renderDaemons(systemProps);
  if (state.route.name === "automations") {
    return renderAutomations({
      automations: state.automations,
      loading: state.automationsLoading,
      error: state.automationsError,
      draft: state.automationDraft,
      preview: state.automationPreview,
      history: state.automationHistory,
      historyName: state.automationHistoryName,
      historyLoading: state.automationHistoryLoading,
      historyError: state.automationHistoryError,
      busy: state.automationBusy,
      notice: state.automationNotice,
      snapshot: state.snapshot,
    });
  }
  if (state.route.name === "logs") {
    return renderLogs({
      logs: state.logs,
      loading: state.logsLoading,
      error: state.logsError,
      unit: state.logsUnit,
      units: logUnitNames(state.snapshot),
      snapshotLoading: state.snapshotLoading && !state.snapshot,
      snapshotError: !state.snapshot ? state.snapshotError : "",
    });
  }
  if (state.route.name === "agents") {
    if (state.route.sub === "work") {
      return renderWork({
        workspaces: state.workspacesPayload,
        runs: state.recentRuns,
        loading: state.workspacesLoading,
        error: state.workspacesError || state.error,
        draft: state.workDraft,
        workspace: state.workspace,
        mode: state.mode,
        perms: state.perms,
        busy: state.runBusy,
        notice: state.workNotice,
      });
    }
    if (state.route.sub === "plugins") {
      return renderPlugins({
        plugins: state.pluginsPayload,
        selected: state.pluginSelected,
        loading: state.pluginsLoading,
        error: state.pluginsError || state.error,
        busy: state.pluginBusy,
        notice: state.pluginNotice,
      });
    }
    if (state.route.sub === "mcp") {
      return renderMcp({
        mcp: state.mcpPayload,
        selected: state.mcpSelected,
        health: state.mcpHealth,
        tools: state.mcpTools,
        toolsLoading: state.mcpToolsLoading,
        toolsError: state.mcpToolsError,
        healthError: state.mcpHealthError,
        tool: state.mcpTool,
        argumentsText: state.mcpArguments,
        call: state.mcpCall,
        callLoading: state.mcpBusy,
        callError: state.mcpCallError,
        loading: state.mcpLoading,
        error: state.mcpError,
        busy: state.mcpBusy,
      });
    }
    return renderAgents({
      agents: state.agentsPayload,
      loading: state.agentsLoading,
      error: state.agentsError || state.customizationError || state.error,
      agentRun: state.agentRun,
      busy: state.agentBusy,
      draft: state.agentPrompt,
      customization: state.customizationPayload,
      customizationDraft: state.rosterDraft,
      customizationPreview: state.rosterPreview,
      customizationRevisions: state.customizationRevisions,
      customizationNotice: state.rosterNotice,
      customizationBusy: state.rosterBusy,
    });
  }
  if (state.route.name === "providers") {
    return renderNotConnected(state.route.name);
  }
  if (state.route.name === "settings") {
    return renderSettings({
      settings: state.settingsPayload,
      revisions: state.settingsRevisions,
      loading: state.settingsLoading,
      error: state.settingsError || state.error,
      busy: state.settingsBusy,
      notice: state.settingsNotice,
      preview: state.settingsPreview,
      preferences: state.preferences,
    });
  }
  return renderNotConnected(state.route.name);
}

function inspectorHtml() {
  if (state.run) {
    const row = state.run.run || state.run;
    return `<div class="fw-inspector-inner">
      <div class="fw-inspector-head"><p class="fw-eyebrow">Inspector</p><h2>${escapeHtml(row.id || "Run")}</h2></div>
      <dl class="fw-kv"><dt>Status</dt><dd>${statusBadge(row.status)}</dd><dt>Workspace</dt><dd><code>${escapeHtml(row.workspace || "—")}</code></dd><dt>Started</dt><dd>${escapeHtml(fmtTime(row.created_at))}</dd><dt>Events</dt><dd>${state.events.length}</dd></dl>
      ${state.route.name !== "runs" ? `<button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/runs/${encodeURIComponent(row.id || "")}">Inspect run</button>` : ""}
      ${state.route.name !== "runs" ? `<button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/chat">Back to chat</button>` : ""}
    </div>`;
  }
  if (state.route.name === "chat" && state.conversation) {
    const record = state.conversation.record || {};
    return `<div class="fw-inspector-inner">
      <div class="fw-inspector-head"><p class="fw-eyebrow">Inspector</p><h2>${escapeHtml(record.title || "Conversation")}</h2></div>
      <dl class="fw-kv"><dt>Session</dt><dd><code>${escapeHtml(state.conversation.session_id || "")}</code></dd><dt>Turns</dt><dd>${escapeHtml(record.transcript?.length || 0)}</dd><dt>Updated</dt><dd>${escapeHtml(fmtTime(record.updated_at))}</dd><dt>Workspace</dt><dd><code>${escapeHtml(record.cwd || "—")}</code></dd></dl>
      <p class="fw-muted">Rename, export and trash live in the chat header. Trash requires the session id.</p>
    </div>`;
  }
  return `<div class="fw-inspector-inner">
    <div class="fw-inspector-head"><p class="fw-eyebrow">Inspector</p><h2>Quiet by default</h2></div>
    <p class="fw-muted">Open a conversation or run to see context, tool cards and approvals here.</p>
    <div class="fw-key-hints"><span><kbd>Ctrl</kbd><kbd>K</kbd> palette</span><span><kbd>Ctrl</kbd><kbd>B</kbd> sidebar</span><span><kbd>Ctrl</kbd><kbd>R</kbd> inspector</span><span><kbd>Ctrl</kbd><kbd>N</kbd> wallpaper</span></div>
  </div>`;
}

async function loadSnapshot(force = false) {
  if (state.snapshotLoading) return;
  if (!force && (state.snapshot || state.snapshotError)) {
    render();
    return;
  }
  state.snapshotLoading = true;
  state.snapshotError = "";
  render();
  try {
    state.snapshot = await state.api.get("/snapshot");
    syncLogsSelection(state);
  } catch (error) {
    state.snapshotError = error?.message || String(error || "The host snapshot could not be read.");
  } finally {
    state.snapshotLoading = false;
    if (state.route.name === "logs" && state.snapshot && !state.logsLoading) {
      ensureLogs(force);
    } else {
      render();
    }
  }
}

async function loadLogs(unit = state.logsUnit, force = false) {
  const selected = String(unit || "").trim();
  state.logsUnit = selected;
  if (!selected) {
    state.logs = null;
    state.logsError = "";
    state.logsLoading = false;
    render();
    return;
  }
  if (!force && state.logs?.requested_unit === selected && !state.logsError) {
    state.logsRequest += 1;
    state.logsLoading = false;
    render();
    return;
  }
  const requestId = ++state.logsRequest;
  state.logsLoading = true;
  state.logsError = "";
  render();
  try {
    const payload = await state.api.get("/logs", { unit: selected, lines: 160 });
    if (requestId !== state.logsRequest) return;
    state.logs = { ...payload, requested_unit: selected };
  } catch (error) {
    if (requestId !== state.logsRequest) return;
    state.logs = null;
    state.logsError = error?.message || String(error || "The journal could not be read.");
  } finally {
    if (requestId === state.logsRequest) {
      state.logsLoading = false;
      render();
    }
  }
}

async function loadAutomations(force = false) {
  if (state.automationsLoading) return;
  if (!force && state.automations) {
    render();
    return;
  }
  const requestId = ++state.automationsRequest;
  state.automationsLoading = true;
  state.automationsError = "";
  render();
  try {
    const payload = await state.api.get("/workbench/automations");
    if (requestId === state.automationsRequest) state.automations = payload;
  } catch (error) {
    if (requestId === state.automationsRequest) {
      state.automationsError = error?.message || "The automation declaration could not be read.";
    }
  } finally {
    if (requestId === state.automationsRequest) {
      state.automationsLoading = false;
      render();
    }
  }
}

function ensureAutomations(force = false) {
  if (state.automationsLoading) return;
  if (!force && (state.automations || state.automationsError)) {
    render();
    return;
  }
  loadAutomations(force);
}

async function loadWorkspaces(force = false) {
  if (state.workspacesLoading) return;
  if (!force && (state.workspacesPayload || state.workspacesError)) {
    render();
    return;
  }
  const requestId = ++state.workspacesRequest;
  state.workspacesLoading = true;
  state.workspacesError = "";
  render();
  try {
    const payload = await state.api.get("/workbench/workspaces");
    if (requestId !== state.workspacesRequest) return;
    state.workspacesPayload = payload;
    state.workspaces = Array.isArray(payload.rows) ? payload.rows : [];
  } catch (error) {
    if (requestId === state.workspacesRequest) {
      state.workspacesError = error?.message || "The configured workspaces could not be read.";
    }
  } finally {
    if (requestId === state.workspacesRequest) {
      state.workspacesLoading = false;
      render();
    }
  }
}

function ensureWorkspaces(force = false) {
  if (state.workspacesLoading) return;
  if (!force && (state.workspacesPayload || state.workspacesError)) {
    render();
    return;
  }
  loadWorkspaces(force);
}

async function loadAgents(force = false) {
  if (state.agentsLoading) return;
  if (!force && (state.agentsPayload || state.agentsError)) {
    render();
    return;
  }
  const requestId = ++state.agentsRequest;
  state.agentsLoading = true;
  state.agentsError = "";
  render();
  try {
    const payload = await state.api.get("/workbench/agents");
    if (requestId === state.agentsRequest) state.agentsPayload = payload;
  } catch (error) {
    if (requestId === state.agentsRequest) {
      state.agentsError = error?.message || "The agent roster could not be read.";
    }
  } finally {
    if (requestId === state.agentsRequest) {
      state.agentsLoading = false;
      render();
    }
  }
}

function ensureAgents(force = false) {
  if (state.agentsLoading) return;
  if (!force && (state.agentsPayload || state.agentsError)) {
    render();
    return;
  }
  loadAgents(force);
}

async function loadRosterCustomization(force = false) {
  if (state.customizationLoading) return;
  if (!force && (state.customizationPayload || state.customizationError)) {
    render();
    return;
  }
  const requestId = ++state.customizationRequest;
  state.customizationLoading = true;
  state.customizationError = "";
  render();
  try {
    const [roster, revisions] = await Promise.all([
      state.api.get("/workbench/customization/roster"),
      state.api.get("/workbench/customization/revisions"),
    ]);
    if (requestId !== state.customizationRequest) return;
    state.customizationPayload = roster;
    state.customizationRevisions = revisions;
    if (!state.rosterDraft) state.rosterDraft = roster.raw || "";
  } catch (error) {
    if (requestId === state.customizationRequest) {
      state.customizationError = error?.message || "The roster customization contract could not be read.";
    }
  } finally {
    if (requestId === state.customizationRequest) {
      state.customizationLoading = false;
      render();
    }
  }
}

function ensureRosterCustomization(force = false) {
  if (state.customizationLoading) return;
  if (!force && (state.customizationPayload || state.customizationError)) {
    render();
    return;
  }
  loadRosterCustomization(force);
}

async function loadKnowledge(force = false) {
  if (state.knowledgeLoading) return;
  if (!force && (state.knowledgePayload || state.knowledgeError)) {
    render();
    return;
  }
  const requestId = ++state.knowledgeRequest;
  state.knowledgeLoading = true;
  state.knowledgeError = "";
  render();
  try {
    const [skills, revisions] = await Promise.all([
      state.api.get("/workbench/customization/skills"),
      state.api.get("/workbench/customization/revisions"),
    ]);
    if (requestId !== state.knowledgeRequest) return;
    state.knowledgePayload = skills;
    state.knowledgeRevisions = revisions;
    const rows = Array.isArray(skills.skills) ? skills.skills : [];
    if (!state.knowledgeSelected && rows.length) {
      const first = rows[0];
      openSkill(first.agent, first.name);
    }
  } catch (error) {
    if (requestId === state.knowledgeRequest) {
      state.knowledgeError = error?.message || "The declared skill files could not be read.";
    }
  } finally {
    if (requestId === state.knowledgeRequest) {
      state.knowledgeLoading = false;
      render();
    }
  }
}

function ensureKnowledge(force = false) {
  if (state.knowledgeLoading) return;
  if (!force && (state.knowledgePayload || state.knowledgeError)) {
    render();
    return;
  }
  loadKnowledge(force);
}

async function openSkill(agent, name) {
  const key = `${agent}/${name}`;
  if (!agent || !name) return;
  const requestId = ++state.knowledgeSkillRequest;
  state.knowledgeSelected = key;
  state.knowledgeSkill = null;
  state.knowledgeDraft = "";
  state.knowledgePreview = null;
  state.knowledgeNotice = "";
  state.knowledgeError = "";
  render();
  try {
    const skill = await state.api.get(`/workbench/customization/skills/${encodeURIComponent(agent)}/${encodeURIComponent(name)}`);
    if (requestId !== state.knowledgeSkillRequest) return;
    state.knowledgeSkill = skill;
    state.knowledgeDraft = skill.text || "";
  } catch (error) {
    if (requestId === state.knowledgeSkillRequest) {
      state.knowledgeError = error?.message || "The skill file could not be read.";
    }
  } finally {
    if (requestId === state.knowledgeSkillRequest) render();
  }
}

async function previewRoster(form) {
  if (state.rosterBusy) return;
  const draft = String(form.elements.draft?.value || "");
  if (!draft.trim()) {
    state.customizationError = "The roster draft is required.";
    render();
    return;
  }
  state.rosterBusy = true;
  state.customizationError = "";
  state.rosterNotice = "";
  state.rosterPreview = null;
  render();
  try {
    state.rosterPreview = await state.api.post("/workbench/customization/roster/preview", { draft }, { timeoutMs: 30000 });
  } catch (error) {
    state.customizationError = error?.message || "The roster preview could not be built.";
  } finally {
    state.rosterBusy = false;
    render();
  }
}

async function applyRoster(form) {
  if (state.rosterBusy) return;
  const previewId = String(form.elements.preview_id?.value || "");
  const confirm = String(form.elements.confirm?.value || "");
  state.rosterBusy = true;
  state.customizationError = "";
  state.rosterNotice = "";
  render();
  try {
    await state.api.post("/workbench/customization/roster/apply", { preview_id: previewId, confirm }, { timeoutMs: 30000 });
    state.rosterPreview = null;
    state.customizationPayload = null;
    state.rosterDraft = "";
    state.rosterNotice = "Roster applied. The previous bytes are in Revisions.";
    await loadRosterCustomization(true);
  } catch (error) {
    state.customizationError = error?.message || "The roster could not be applied.";
  } finally {
    state.rosterBusy = false;
    render();
  }
}

async function previewSkill(form) {
  if (state.knowledgeBusy) return;
  const [agent, name] = state.knowledgeSelected.split("/");
  const text = String(form.elements.text?.value || "");
  if (!agent || !name || !text.trim()) {
    state.knowledgeError = "Choose a declared skill and provide its text.";
    render();
    return;
  }
  state.knowledgeBusy = true;
  state.knowledgeError = "";
  state.knowledgeNotice = "";
  state.knowledgePreview = null;
  render();
  try {
    state.knowledgePreview = await state.api.post(
      "/workbench/customization/skills/preview",
      { agent, name, text },
      { timeoutMs: 30000 }
    );
  } catch (error) {
    state.knowledgeError = error?.message || "The skill preview could not be built.";
  } finally {
    state.knowledgeBusy = false;
    render();
  }
}

async function applySkill(form) {
  if (state.knowledgeBusy) return;
  const previewId = String(form.elements.preview_id?.value || "");
  const confirm = String(form.elements.confirm?.value || "");
  const [agent, name] = state.knowledgeSelected.split("/");
  state.knowledgeBusy = true;
  state.knowledgeError = "";
  state.knowledgeNotice = "";
  render();
  try {
    await state.api.post("/workbench/customization/skills/apply", { preview_id: previewId, confirm }, { timeoutMs: 30000 });
    state.knowledgePreview = null;
    state.knowledgeNotice = "Skill applied. The previous bytes are in Revisions.";
    await loadKnowledge(true);
    if (agent && name) await openSkill(agent, name);
  } catch (error) {
    state.knowledgeError = error?.message || "The skill could not be applied.";
  } finally {
    state.knowledgeBusy = false;
    render();
  }
}

async function revertCustomization(revisionId) {
  const id = String(revisionId || "").trim();
  if (!id) return;
  const confirm = globalThis.prompt?.(`Type REVERT CUSTOMIZATION to restore revision ${id}:`);
  if (confirm === null || confirm === undefined) return;
  state.rosterBusy = true;
  state.knowledgeBusy = true;
  state.customizationError = "";
  state.knowledgeError = "";
  render();
  try {
    await state.api.post("/workbench/customization/revert", { revision: id, confirm }, { timeoutMs: 30000 });
    state.customizationPayload = null;
    state.knowledgePayload = null;
    state.rosterPreview = null;
    state.knowledgePreview = null;
    state.rosterNotice = `Restored revision ${id}. A new revision preserves the replaced bytes.`;
    state.knowledgeNotice = `Restored revision ${id}. A new revision preserves the replaced bytes.`;
    await Promise.all([loadRosterCustomization(true), loadKnowledge(true)]);
  } catch (error) {
    state.customizationError = error?.message || "The revision could not be restored.";
    state.knowledgeError = error?.message || "The revision could not be restored.";
  } finally {
    state.rosterBusy = false;
    state.knowledgeBusy = false;
    render();
  }
}

async function loadMcp(force = false) {
  if (state.mcpLoading) return;
  if (!force && (state.mcpPayload || state.mcpError)) {
    render();
    return;
  }
  const requestId = ++state.mcpRequest;
  state.mcpLoading = true;
  state.mcpError = "";
  render();
  try {
    const payload = await state.api.get("/workbench/mcp");
    if (requestId !== state.mcpRequest) return;
    state.mcpPayload = payload;
    const ids = (Array.isArray(payload.servers) ? payload.servers : []).map((server) => server.id);
    if (state.mcpSelected && !ids.includes(state.mcpSelected)) state.mcpSelected = "";
  } catch (error) {
    if (requestId === state.mcpRequest) {
      state.mcpError = error?.message || "The MCP registry could not be read.";
    }
  } finally {
    if (requestId === state.mcpRequest) {
      state.mcpLoading = false;
      render();
    }
  }
}

function ensureMcp(force = false) {
  if (state.mcpLoading) return;
  if (!force && (state.mcpPayload || state.mcpError)) {
    render();
    return;
  }
  loadMcp(force);
}

async function loadPlugins(force = false) {
  if (state.pluginsLoading) return;
  if (!force && (state.pluginsPayload || state.pluginsError)) {
    render();
    return;
  }
  const requestId = ++state.pluginsRequest;
  state.pluginsLoading = true;
  state.pluginsError = "";
  render();
  try {
    const payload = await state.api.get("/workbench/plugins");
    if (requestId !== state.pluginsRequest) return;
    state.pluginsPayload = payload;
    const ids = (Array.isArray(payload.plugins) ? payload.plugins : []).map((plugin) => plugin.id);
    if (state.pluginSelected && !ids.includes(state.pluginSelected)) state.pluginSelected = "";
  } catch (error) {
    if (requestId === state.pluginsRequest) {
      state.pluginsError = error?.message || "The plugin registry could not be read.";
    }
  } finally {
    if (requestId === state.pluginsRequest) {
      state.pluginsLoading = false;
      render();
    }
  }
}

function ensurePlugins(force = false) {
  if (state.pluginsLoading) return;
  if (!force && (state.pluginsPayload || state.pluginsError)) {
    render();
    return;
  }
  loadPlugins(force);
}

async function loadConnectors(force = false) {
  if (state.connectorsLoading) return;
  if (!force && (state.connectorsPayload || state.connectorsError)) {
    render();
    return;
  }
  const requestId = ++state.connectorsRequest;
  state.connectorsLoading = true;
  state.connectorsError = "";
  render();
  try {
    const payload = await state.api.get("/connectors");
    if (requestId === state.connectorsRequest) state.connectorsPayload = payload;
  } catch (error) {
    if (requestId === state.connectorsRequest) {
      state.connectorsError = error?.message || "The connector catalog could not be read.";
    }
  } finally {
    if (requestId === state.connectorsRequest) {
      state.connectorsLoading = false;
      render();
    }
  }
}

function ensureConnectors(force = false) {
  if (state.connectorsLoading) return;
  if (!force && (state.connectorsPayload || state.connectorsError)) {
    render();
    return;
  }
  loadConnectors(force);
}

async function installConnector(connectorId) {
  const id = String(connectorId || "").trim();
  if (!id || state.connectorsBusy) return;
  state.connectorsBusy = id;
  state.connectorsError = "";
  state.connectorsNotice = "";
  state.connectorResult = null;
  render();
  try {
    const payload = await state.api.post("/connectors/install", { id }, { timeoutMs: 30000 });
    state.connectorResult = payload;
    state.connectorsNotice = payload?.ok
      ? `Installed ${payload.id || id} (${payload.state || "installed"}).`
      : "";
    if (payload?.ok === false) state.connectorsError = payload.reason || "The install was refused.";
    state.connectorsPayload = null;
    await loadConnectors(true);
  } catch (error) {
    state.connectorsError = error?.message || "The connector could not be installed.";
  } finally {
    state.connectorsBusy = "";
    render();
  }
}

async function saveConnectorSecret(envName, button) {
  const env = String(envName || "").trim();
  if (!env) return;
  const entry = button?.closest(".fw-secret-entry");
  const input = entry?.querySelector("input[type=\"password\"]");
  const value = String(input?.value || "");
  if (!value.trim()) {
    state.connectorsError = `Enter a value for ${env}.`;
    render();
    return;
  }
  state.connectorsError = "";
  state.connectorsNotice = "";
  if (button) button.disabled = true;
  try {
    await state.api.post("/workbench/connectors/secret", { env, value });
    if (input) input.value = "";
    state.connectorsNotice = `Saved ${env}. The value is no longer displayed.`;
    state.connectorsPayload = null;
    await loadConnectors(true);
  } catch (error) {
    state.connectorsError = error?.message || `The key for ${env} could not be saved.`;
  } finally {
    if (button) button.disabled = false;
    render();
  }
}

async function loadAutonomy(force = false) {
  if (state.autonomyLoading) return;
  if (!force && (state.autonomyPayload || state.autonomyError)) {
    render();
    return;
  }
  const requestId = ++state.autonomyRequest;
  state.autonomyLoading = true;
  state.autonomyError = "";
  render();
  try {
    const payload = await state.api.get("/autonomy");
    if (requestId === state.autonomyRequest) state.autonomyPayload = payload;
  } catch (error) {
    if (requestId === state.autonomyRequest) {
      state.autonomyError = error?.message || "The cadence could not be read.";
    }
  } finally {
    if (requestId === state.autonomyRequest) {
      state.autonomyLoading = false;
      render();
    }
  }
}

function ensureAutonomy(force = false) {
  if (state.autonomyLoading) return;
  if (!force && (state.autonomyPayload || state.autonomyError)) {
    render();
    return;
  }
  loadAutonomy(force);
}

async function autonomyAction(action, extra = {}) {
  if (state.autonomyBusy) return;
  state.autonomyBusy = true;
  state.autonomyError = "";
  state.autonomyNotice = "";
  render();
  try {
    const payload = await state.api.post("/autonomy", { action, ...extra }, { timeoutMs: 120000 });
    state.autonomyPayload = payload;
    const result = payload?.result || {};
    if (action === "pause") {
      state.autonomyNotice = result.ok === false ? "" : `Planning paused until ${fmtTime(result.until)}.`;
      if (result.ok === false) state.autonomyError = result.reason || "The pause was refused.";
    } else if (action === "resume") {
      state.autonomyNotice = "Planning resumed.";
    } else if (action === "focus") {
      state.autonomyNotice = payload?.focus ? `Focus set to ${payload.focus}.` : "Focus cleared; the least attended facet wins.";
    } else if (action === "plan") {
      state.autonomyNotice = result?.started
        ? `A plan started (${result.run_id || result.sprint || "run"}).`
        : `No plan started: ${result?.reason || "the gate held it"}.`;
    }
  } catch (error) {
    state.autonomyError = error?.message || "The autonomy action failed.";
  } finally {
    state.autonomyBusy = false;
    render();
  }
}

function setAutonomyFocus() {
  const select = state.root?.querySelector("#fw-focus-facet");
  autonomyAction("focus", { facet: select?.value || "" });
}

async function loadScreen(force = false) {
  if (state.screenLoading) return;
  if (!force && state.screenPayload) {
    render();
    return;
  }
  state.screenLoading = true;
  state.screenError = "";
  render();
  try {
    state.screenPayload = await state.api.get("/desktop", null, { timeoutMs: 20000 });
    if (state.screenPayload?.grant && !state.screenWatching && !state.screenRefused) startScreenWatch();
  } catch (error) {
    state.screenError = error?.message || "The desktop grant could not be read.";
  } finally {
    state.screenLoading = false;
    render();
  }
}

function ensureScreen(force = false) {
  if (state.screenLoading) return;
  if (!force && state.screenPayload) {
    render();
    return;
  }
  loadScreen(force);
}

function applyScreenFrame() {
  const img = state.root?.querySelector("#fw-screen-frame");
  const placeholder = state.root?.querySelector("#fw-screen-empty");
  if (!img) return;
  const frame = state.screenFrame;
  if (frame?.image) {
    img.src = `data:${frame.media_type || "image/png"};base64,${frame.image}`;
    img.hidden = false;
    if (placeholder) placeholder.hidden = true;
  } else {
    img.removeAttribute("src");
    img.hidden = true;
    if (placeholder) placeholder.hidden = false;
  }
  const meta = state.root?.querySelector("#fw-screen-meta");
  if (!meta) return;
  if (state.screenTransport) {
    // The last frame stays, dimmed, and says what it is waiting for.
    meta.textContent = frame
      ? `Last frame ${fmtTime(frame.captured_at || frame.at)} · ${state.screenTransport} · retrying (attempt ${state.screenRetries})`
      : `${state.screenTransport} · retrying (attempt ${state.screenRetries})`;
    return;
  }
  if (!frame) {
    meta.textContent = state.screenError || (state.screenWatching ? "Waiting for the first frame…" : "Nothing is being watched.");
    return;
  }
  const size = Array.isArray(frame.size) ? `${frame.size[0]}×${frame.size[1]}` : "size unread";
  const left = Number(frame.grant?.remaining_s);
  meta.textContent = `Captured ${fmtTime(frame.captured_at || frame.at)} · ${frame.bytes ?? 0} bytes · ${size} · sha256 ${
    frame.sha256 || ""
  }${Number.isFinite(left) ? ` · grant ${Math.max(0, Math.round(left))} s left` : ""}`;
}

function startScreenWatch() {
  if (!state.visible || state.route.name !== "screen") return;
  if (state.screenWatching) return;
  if (!state.screenPayload?.grant) {
    state.screenError = "No grant is active, so the panel will not capture.";
    render();
    return;
  }
  state.screenWatching = true;
  state.screenRefused = false;
  state.screenTransport = "";
  state.screenRetries = 0;
  render();
  captureScreen();
}

function stopScreenWatch() {
  if (state.screenTimer) globalThis.clearTimeout(state.screenTimer);
  state.screenTimer = null;
  state.screenWatching = false;
  state.screenRetries = 0;
}

/* One timeout, not an interval: a retry can be scheduled sooner than a frame. */
function scheduleScreenCapture(delay = SCREEN_POLL_MS) {
  if (!state.screenWatching || !state.visible || state.route.name !== "screen") return;
  if (state.screenTimer) globalThis.clearTimeout(state.screenTimer);
  state.screenTimer = globalThis.setTimeout(() => {
    state.screenTimer = null;
    if (!state.screenWatching || !state.visible || state.route.name !== "screen") return;
    captureScreen();
  }, Math.max(250, Number(delay) || SCREEN_POLL_MS));
}

async function captureScreen() {
  if (!state.screenWatching || state.screenBusy) return;
  state.screenBusy = true;
  try {
    const payload = await state.api.get("/desktop/capture", null, { timeoutMs: 20000 });
    const recovered = Boolean(state.screenTransport);
    state.screenFrame = payload;
    state.screenError = "";
    state.screenTransport = "";
    state.screenRetries = 0;
    if (payload?.grant && state.screenPayload) {
      state.screenPayload = { ...state.screenPayload, grant: payload.grant };
    }
    // A recovered panel must lose the retry banner and the dimmed frame, and
    // those live in the rendered markup, so that one frame re-renders.
    if (recovered) render();
    else applyScreenFrame();
    scheduleScreenCapture();
  } catch (error) {
    if (isCaptureRefusal(error)) {
      // No grant covers this capture (expired, revoked, STOP file): no retry can
      // make it legal, so the loop ends and the image goes away.
      state.screenError = error?.message || "The capture was refused.";
      state.screenFrame = null;
      state.screenTransport = "";
      state.screenRefused = true;
      stopScreenWatch();
      applyScreenFrame();
      state.screenBusy = false;
      await loadScreen(true);
      return;
    }
    // Transport only: the control service is restarting or the host cannot reach
    // it. The grant is untouched, so keep the state visible and retry.
    state.screenTransport = transportMessage(error);
    state.screenRetries += 1;
    applyScreenFrame();
    render();
    scheduleScreenCapture(retryDelay(state.screenRetries - 1));
  } finally {
    state.screenBusy = false;
  }
}

async function loadSettings(force = false) {
  if (state.settingsLoading) return;
  if (!force && (state.settingsPayload || state.settingsError)) {
    render();
    return;
  }
  const requestId = ++state.settingsRequest;
  state.settingsLoading = true;
  state.settingsError = "";
  render();
  try {
    const [settings, revisions] = await Promise.all([
      state.api.get("/workbench/settings"),
      state.api.get("/workbench/settings/revisions"),
    ]);
    if (requestId !== state.settingsRequest) return;
    state.settingsPayload = settings;
    state.settingsRevisions = revisions;
  } catch (error) {
    if (requestId === state.settingsRequest) {
      state.settingsError = error?.message || "Settings could not be read.";
    }
  } finally {
    if (requestId === state.settingsRequest) {
      state.settingsLoading = false;
      render();
    }
  }
}

function ensureSettings(force = false) {
  if (state.settingsLoading) return;
  if (!force && (state.settingsPayload || state.settingsError)) {
    render();
    return;
  }
  loadSettings(force);
}

async function inspectPlugin(pluginId) {
  const id = String(pluginId || "").trim();
  if (!id) return;
  state.pluginSelected = id;
  state.pluginNotice = "";
  render();
  try {
    const payload = await state.api.get(`/workbench/plugins/${encodeURIComponent(id)}`);
    const health = payload.health;
    if (health) state.pluginsPayload = { ...(state.pluginsPayload || {}), plugins: (state.pluginsPayload?.plugins || []).map((plugin) => plugin.id === id ? { ...plugin, ...health } : plugin) };
  } catch (error) {
    state.pluginsError = error?.message || "The plugin could not be inspected.";
  }
  render();
}

async function installPlugin(form) {
  if (state.pluginBusy) return;
  const path = String(form.elements.path?.value || "").trim();
  if (!path) {
    state.pluginsError = "A local plugin directory is required.";
    render();
    return;
  }
  state.pluginBusy = true;
  state.pluginsError = "";
  state.pluginNotice = "";
  render();
  try {
    const payload = await state.api.post("/workbench/plugins/install", { path }, { timeoutMs: 30000 });
    state.pluginsPayload = null;
    state.pluginNotice = `Installed ${payload.plugin?.id || "the plugin"}; it is disabled until you enable it.`;
    await loadPlugins(true);
  } catch (error) {
    state.pluginsError = error?.message || "The plugin could not be installed.";
  } finally {
    state.pluginBusy = false;
    render();
  }
}

async function pluginLifecycle(pluginId, action) {
  const id = String(pluginId || "").trim();
  if (!id || state.pluginBusy) return;
  if (action === "remove") {
    const confirm = globalThis.prompt?.(`Type the plugin id to move it to trash:\n${id}`);
    if (confirm !== id) return;
  }
  state.pluginBusy = true;
  state.pluginsError = "";
  state.pluginNotice = "";
  render();
  try {
    await state.api.post(`/workbench/plugins/${encodeURIComponent(id)}/${action}`, {}, { timeoutMs: 30000 });
    const verb = action === "remove" ? "Moved to trash" : action === "enable" ? "Enabled" : "Disabled";
    state.pluginNotice = `${verb} ${id}.`;
    state.pluginsPayload = null;
    await loadPlugins(true);
  } catch (error) {
    state.pluginsError = error?.message || `The plugin could not be ${action}d.`;
  } finally {
    state.pluginBusy = false;
    render();
  }
}

function settingsValue(input) {
  const kind = String(input.dataset.settingKind || "string");
  if (kind === "boolean") return input.checked === true;
  if (kind === "list") {
    return String(input.value || "")
      .split(/[,\n]/)
      .map((item) => item.trim())
      .filter(Boolean);
  }
  if (kind === "integer") {
    const value = Number(input.value);
    if (!Number.isInteger(value)) throw new Error("An integer setting has an invalid value.");
    return value;
  }
  if (kind === "number") {
    const value = Number(input.value);
    if (!Number.isFinite(value)) throw new Error("A number setting has an invalid value.");
    return value;
  }
  return String(input.value || "");
}

function settingsPatchFromForm(form) {
  const current = state.settingsPayload?.values || {};
  const patch = {};
  for (const input of form.querySelectorAll("[data-setting-path]")) {
    const path = String(input.dataset.settingPath || "");
    const value = settingsValue(input);
    if (JSON.stringify(value) !== JSON.stringify(current[path])) patch[path] = value;
  }
  return patch;
}

async function previewSettings(form) {
  if (state.settingsBusy) return;
  let patch;
  try {
    patch = settingsPatchFromForm(form);
  } catch (error) {
    state.settingsError = error?.message || "A setting has an invalid value.";
    render();
    return;
  }
  if (!Object.keys(patch).length) {
    state.settingsNotice = "No setting changed.";
    state.settingsError = "";
    render();
    return;
  }
  state.settingsBusy = true;
  state.settingsError = "";
  state.settingsNotice = "";
  state.settingsPreview = null;
  render();
  try {
    state.settingsPreview = await state.api.post("/workbench/settings/preview", { patch }, { timeoutMs: 30000 });
  } catch (error) {
    state.settingsError = error?.message || "The settings preview could not be built.";
  } finally {
    state.settingsBusy = false;
    render();
  }
}

async function applySettings(form) {
  if (state.settingsBusy) return;
  const previewId = String(form.elements.preview_id?.value || "");
  const confirm = String(form.elements.confirm?.value || "");
  state.settingsBusy = true;
  state.settingsError = "";
  state.settingsNotice = "";
  render();
  try {
    await state.api.post("/workbench/settings/apply", { preview_id: previewId, confirm }, { timeoutMs: 30000 });
    state.settingsPreview = null;
    state.settingsPayload = null;
    state.settingsNotice = "Settings applied. The previous bytes are in Revisions.";
    await loadSettings(true);
  } catch (error) {
    state.settingsError = error?.message || "The settings could not be applied.";
  } finally {
    state.settingsBusy = false;
    render();
  }
}

async function revertSettings(revisionId) {
  const id = String(revisionId || "").trim();
  if (!id || state.settingsBusy) return;
  const confirm = globalThis.prompt?.(`Type REVERT SETTINGS to restore revision ${id}:`);
  if (confirm === null || confirm === undefined) return;
  state.settingsBusy = true;
  state.settingsError = "";
  state.settingsNotice = "";
  render();
  try {
    await state.api.post("/workbench/settings/revert", { revision: id, confirm }, { timeoutMs: 30000 });
    state.settingsPayload = null;
    state.settingsPreview = null;
    state.settingsNotice = `Restored revision ${id}. A new revision preserves the bytes replaced by the revert.`;
    await loadSettings(true);
  } catch (error) {
    state.settingsError = error?.message || "The revision could not be restored.";
  } finally {
    state.settingsBusy = false;
    render();
  }
}

async function loadMcpHealth(serverId = state.mcpSelected) {
  const id = String(serverId || "").trim();
  if (!id) return;
  const reqId = ++state.mcpHealthRequest;
  state.mcpHealthError = "";
  try {
    const health = await state.api.get(`/workbench/mcp/${encodeURIComponent(id)}/health`, null, { timeoutMs: 20000 });
    if (reqId !== state.mcpHealthRequest || state.mcpSelected !== id) return;
    state.mcpHealth = health;
  } catch (error) {
    if (reqId !== state.mcpHealthRequest || state.mcpSelected !== id) return;
    state.mcpHealth = null;
    state.mcpHealthError = error?.message || "The MCP server health check failed.";
  }
  render();
}

async function loadMcpTools(serverId = state.mcpSelected, force = false) {
  const id = String(serverId || "").trim();
  if (!id) return;
  const reqId = ++state.mcpToolsRequest;
  state.mcpToolsLoading = true;
  state.mcpToolsError = "";
  render();
  try {
    const toolsPayload = await state.api.get(`/workbench/mcp/${encodeURIComponent(id)}/tools`, force ? { refresh: "1" } : null, {
      timeoutMs: 20000,
    });
    if (reqId !== state.mcpToolsRequest || state.mcpSelected !== id) return;
    state.mcpTools = toolsPayload;
    const tools = Array.isArray(state.mcpTools?.tools) ? state.mcpTools.tools : [];
    const current = tools.find((entry) => entry.name === state.mcpTool);
    const readable = tools.filter((entry) => entry.read_only);
    if (!current || !current.read_only) state.mcpTool = readable[0]?.name || "";
  } catch (error) {
    if (reqId !== state.mcpToolsRequest || state.mcpSelected !== id) return;
    state.mcpTools = null;
    state.mcpToolsError = error?.message || "The MCP tool list could not be read.";
  } finally {
    if (reqId === state.mcpToolsRequest) {
      state.mcpToolsLoading = false;
      render();
    }
  }
}

async function inspectMcp(serverId) {
  const id = String(serverId || "").trim();
  if (!id) return;
  state.mcpSelected = id;
  state.mcpHealth = null;
  state.mcpTools = null;
  state.mcpCall = null;
  state.mcpCallError = "";
  state.mcpToolsError = "";
  state.mcpHealthError = "";
  state.mcpTool = "";
  state.mcpArguments = "{}";
  render();
  await Promise.all([loadMcpHealth(id), loadMcpTools(id)]);
}

function automationRow(name) {
  const rows = Array.isArray(state.automations?.rows)
    ? state.automations.rows
    : Array.isArray(state.snapshot?.units?.runtime)
      ? state.snapshot.units.runtime
      : [];
  return rows.find((row) => row.name === name) || null;
}

function editAutomation(name) {
  const row = automationRow(name);
  if (!row) return;
  state.automationDraft = {
    name: row.name,
    description: row.description || "",
    enabled: row.enabled !== false,
    cadence: { ...(row.cadence && typeof row.cadence === "object" ? row.cadence : {}) },
  };
  state.automationPreview = null;
  state.automationHistory = null;
  state.automationHistoryName = "";
  state.automationNotice = "";
  state.automationError = "";
  render();
}

function cadenceFromForm(form) {
  const tier = String(form.elements.tier?.value || "daily_light");
  const cadence = { tier };
  if (tier === "cron") cadence.on_calendar = String(form.elements.on_calendar?.value || "").trim();
  else if (["daily_light", "weekly_heavy", "on_demand"].includes(tier)) cadence.at = String(form.elements.at?.value || "").trim();
  else if (tier === "interval") cadence.interval = String(form.elements.interval?.value || "").trim();
  return cadence;
}

function automationBody(form) {
  return {
    name: state.automationDraft?.name || form.dataset.name || "",
    description: String(form.elements.description?.value || "").trim(),
    enabled: form.elements.enabled?.checked === true,
    cadence: cadenceFromForm(form),
  };
}

async function previewAutomation(form) {
  if (state.automationBusy || !state.automationDraft) return;
  const body = automationBody(form);
  const cadence = body.cadence;
  state.automationDraft = {
    name: body.name,
    description: body.description,
    enabled: body.enabled,
    cadence,
  };
  state.automationBusy = true;
  state.automationError = "";
  state.automationNotice = "";
  state.automationPreview = null;
  render();
  try {
    state.automationPreview = await state.api.post("/workbench/automations/preview", body, {
      timeoutMs: 60000,
    });
  } catch (error) {
    state.automationError = error?.message || "The preview could not be built.";
  } finally {
    state.automationBusy = false;
    render();
  }
}

async function applyAutomation(form) {
  if (state.automationBusy) return;
  const previewId = String(form.elements.preview_id?.value || "");
  const confirm = String(form.elements.confirm?.value || "");
  state.automationBusy = true;
  state.automationError = "";
  state.automationNotice = "";
  render();
  try {
    const payload = await state.api.post(
      "/workbench/automations/apply",
      { preview_id: previewId, confirm },
      { timeoutMs: 120000 }
    );
    const failed = Array.isArray(payload.report?.failed) ? payload.report.failed : [];
    state.automationNotice = failed.length
      ? `Declaration applied, but ${failed.length} unit action(s) failed. Review the daemon status.`
      : `Applied ${payload.name || "the automation declaration"}.`;
    state.automationDraft = null;
    state.automationPreview = null;
    await loadAutomations(true);
  } catch (error) {
    state.automationError = error?.message || "The declaration could not be applied.";
  } finally {
    state.automationBusy = false;
    render();
  }
}

async function runAutomation(name) {
  if (state.automationBusy || !name) return;
  state.automationBusy = true;
  state.automationError = "";
  state.automationNotice = "";
  render();
  try {
    const payload = await state.api.post(
      `/workbench/automations/${encodeURIComponent(name)}/run`,
      {},
      { timeoutMs: 30000 }
    );
    if (payload.success) {
      state.automationNotice = `Started ${payload.unit || name}.`;
      await loadAutomations(true);
    } else {
      state.automationError = `systemctl did not start ${payload.unit || name}: ${payload.output || "no output"}`;
    }
  } catch (error) {
    state.automationError = error?.message || "The unit could not be started.";
  } finally {
    state.automationBusy = false;
    render();
  }
}

async function loadAutomationHistory(name) {
  if (!name) return;
  state.automationHistoryName = name;
  state.automationHistory = null;
  state.automationHistoryError = "";
  state.automationHistoryLoading = true;
  render();
  try {
    state.automationHistory = await state.api.get(
      `/workbench/automations/${encodeURIComponent(name)}/history`,
      { limit: 40 }
    );
  } catch (error) {
    state.automationHistoryError = error?.message || "The journal history could not be read.";
  } finally {
    state.automationHistoryLoading = false;
    render();
  }
}

function ensureSnapshot(force = false) {
  if (state.snapshotLoading) return;
  if (!force && (state.snapshot || state.snapshotError)) {
    render();
    return;
  }
  loadSnapshot(force);
}

function ensureLogs(force = false) {
  ensureLogsSelection(state, { load: loadLogs, render, force });
}

function refreshView() {
  if (state.route.name === "connectors") {
    loadConnectors(true);
    return;
  }
  if (state.route.name === "autonomy") {
    loadAutonomy(true);
    return;
  }
  if (state.route.name === "screen") {
    loadScreen(true);
    return;
  }
  if (state.route.name === "agents") {
    if (state.route.sub === "work") loadWorkspaces(true);
    else if (state.route.sub === "mcp") loadMcp(true);
    else if (state.route.sub === "plugins") loadPlugins(true);
    else {
      loadAgents(true);
      loadRosterCustomization(true);
    }
    return;
  }
  if (state.route.name === "settings") {
    loadSettings(true);
    return;
  }
  if (SYSTEM_SECTIONS.has(state.route.name)) {
    loadSnapshot(true);
    if (state.route.name === "automations") loadAutomations(true);
    if (state.route.name === "website" && state.route.sub === "knowledge") loadKnowledge(true);
    return;
  }
  refreshAll();
}

async function refreshAll() {
  if (state.busy) return;
  state.busy = true;
  state.error = "";
  render();
  const results = await Promise.allSettled([
    state.api.get("/workbench/bootstrap"),
    state.api.get("/workbench/preferences"),
    state.api.get("/workbench/conversations", { limit: 30 }),
  ]);
  if (results[0].status === "fulfilled") {
    state.bootstrap = results[0].value;
    state.workspaces = results[0].value.workspaces || [];
    state.recentRuns = Array.isArray(results[0].value.recent_runs) ? results[0].value.recent_runs : [];
  } else setError(results[0].reason);
  if (results[1].status === "fulfilled") {
    try {
      state.preferences = normalizePreferences(results[1].value.preferences);
    } catch (error) {
      setError(error);
    }
  } else setError(results[1].reason);
  if (results[2].status === "fulfilled") {
    state.conversations = results[2].value.rows || [];
  } else setError(results[2].reason);
  state.loaded = true;
  state.busy = false;
  render();
}

async function loadConversation(id) {
  const reqId = ++state.conversationRequest;
  if (!id) {
    state.conversation = null;
    render();
    return;
  }
  try {
    const payload = await state.api.get(`/workbench/conversations/${encodeURIComponent(id)}`);
    if (reqId !== state.conversationRequest) return;
    state.conversation = payload.conversation;
    if (!state.workspace && payload.conversation?.record?.cwd) {
      state.workspace = String(payload.conversation.record.cwd);
    }
    clearError();
  } catch (error) {
    if (reqId !== state.conversationRequest) return;
    state.conversation = null;
    setError(error);
  }
  render();
}

async function loadRun(id) {
  const reqId = ++state.runRequest;
  if (!id) {
    resetRunView();
    render();
    return;
  }
  try {
    const payload = await state.api.get(`/workbench/runs/${encodeURIComponent(id)}`);
    if (reqId !== state.runRequest) return;
    state.run = payload;
    state.events = payload.events || [];
    state.approvals = payload.approvals || [];
    state.seenEvents = new Set(state.events.map((event) => event.id));
    clearError();
    if (isActiveRunStatus(payload.run?.status)) connectRun(id);
    else closeStream();
  } catch (error) {
    if (reqId !== state.runRequest) return;
    setError(error);
  }
  render();
}

function clearRunPoll() {
  if (state.runPollTimer) {
    globalThis.clearTimeout(state.runPollTimer);
    state.runPollTimer = 0;
  }
  state.runPollAttempts = 0;
}

function closeStream() {
  clearRunPoll();
  if (state.stream) {
    state.stream.close();
    state.stream = null;
  }
}

function scheduleRunRender() {
  if (runRenderPending) return;
  runRenderPending = true;
  runRenderFrame = globalThis.requestAnimationFrame(() => {
    runRenderPending = false;
    runRenderFrame = 0;
    render();
  });
}

function renderRunImmediately() {
  if (runRenderPending) {
    globalThis.cancelAnimationFrame(runRenderFrame);
    runRenderPending = false;
    runRenderFrame = 0;
  }
  render();
}

function resetRunView() {
  state.runRequest += 1;
  closeStream();
  state.run = null;
  state.events = [];
  state.approvals = [];
}

function setLiveIndicator(mode) {
  const live = state.root?.querySelector(".fw-live");
  if (!live) return;
  live.classList.toggle("is-live", mode === "live");
  live.innerHTML = `<span class="fw-pulse"></span>${mode === "live" ? "Live" : mode === "reconnecting" ? "Reconnecting" : "Local"}`;
}

function scheduleRunPoll(id) {
  if (!id || state.runPollTimer || state.runPollAttempts >= MAX_RUN_POLL_ATTEMPTS) {
    if (state.runPollAttempts >= MAX_RUN_POLL_ATTEMPTS) setLiveIndicator("local");
    return;
  }
  const reqAtSchedule = state.runRequest;
  const delay = Math.min(8000, 1500 * 2 ** Math.min(state.runPollAttempts, 3));
  state.runPollAttempts += 1;
  state.runPollTimer = globalThis.setTimeout(async () => {
    state.runPollTimer = 0;
    if (reqAtSchedule !== state.runRequest) return;
    try {
      const payload = await state.api.get(`/workbench/runs/${encodeURIComponent(id)}`);
      if (reqAtSchedule !== state.runRequest) return;
      state.run = payload;
      state.events = payload.events || [];
      state.approvals = payload.approvals || [];
      state.seenEvents = new Set(state.events.map((event) => event.id));
      clearError();
      if (!isActiveRunStatus(payload.run?.status)) {
        closeStream();
        renderRunImmediately();
        if (state.route.name === "chat" && state.conversation?.session_id) loadConversation(state.conversation.session_id);
        return;
      }
      render();
    } catch {
      if (reqAtSchedule !== state.runRequest) return;
    }
    if (state.runPollAttempts < MAX_RUN_POLL_ATTEMPTS) {
      scheduleRunPoll(id);
    } else {
      setLiveIndicator("local");
    }
  }, delay);
}

function connectRun(id) {
  closeStream();
  if (!id || !isActiveRunStatus(state.run?.run?.status)) return;
  if (!("EventSource" in globalThis)) {
    scheduleRunPoll(id);
    return;
  }
  const stream = new EventSource(state.api.eventSource("/workbench/events", { run_id: id }));
  state.stream = stream;
  const consume = (kind) => (message) => {
    let event;
    try {
      event = JSON.parse(message.data);
    } catch {
      return;
    }
    const terminal = TERMINAL_EVENT_KINDS.has(kind);
    if (terminal) closeStream();
    if (!event || state.seenEvents.has(event.id)) {
      if (terminal) {
        renderRunImmediately();
        loadRun(id);
      }
      return;
    }
    state.seenEvents.add(event.id);
    state.events = [...state.events, event].slice(-MAX_EVENTS);
    if (terminal) {
      const current = state.run?.run || state.run || { id };
      const terminalStatus =
        kind === "run.done" ? event.data?.status || "succeeded" : kind === "run.failed" ? "failed" : "cancelled";
      state.run = {
        ...(state.run?.run ? state.run : {}),
        run: { ...current, status: terminalStatus, reason: event.data?.reason || current.reason || "" },
      };
    }
    if (kind === "run.approval") {
      const change = event.data && typeof event.data === "object" ? event.data : {};
      const status = String(change.status || "pending");
      state.approvals = mergeApproval(state.approvals, change);
      state.run = state.run || { run: { id } };
      const nextStatus = runStatusForApproval(status);
      if (nextStatus) state.run = { ...state.run, run: { ...(state.run.run || {}), status: nextStatus } };
    }
    if (terminal) {
      renderRunImmediately();
      loadRun(id);
      if (state.route.name === "chat" && state.conversation?.session_id) loadConversation(state.conversation.session_id);
    } else {
      scheduleRunRender();
    }
  };
  for (const kind of ["run.started", "run.delta", "run.tool", "run.approval", "run.done", "run.failed", "run.cancelled"]) {
    stream.addEventListener(kind, consume(kind));
  }
  stream.onopen = () => {
    if (state.stream !== stream) return;
    clearRunPoll();
    setLiveIndicator("live");
  };
  stream.onerror = () => {
    if (state.stream !== stream) return;
    stream.close();
    state.stream = null;
    setLiveIndicator("reconnecting");
    scheduleRunPoll(id);
  };
}

async function savePreferences(patch) {
  state.busy = true;
  state.saved = "";
  try {
    const payload = await state.api.post("/workbench/preferences", patch);
    state.preferences = normalizePreferences(payload.preferences);
    state.saved = "Layout saved.";
    clearError();
  } catch (error) {
    setError(error);
  } finally {
    state.busy = false;
    render();
  }
}

function settingsPatch(patch) {
  return savePreferences(patch);
}

async function startRun(options = {}) {
  const prompt = String(options.prompt ?? state.draft).trim();
  const workspace = String(options.workspace ?? state.workspace).trim();
  const agent = String(options.agent || "builder");
  if (!prompt) {
    setError("Write a message first.");
    render();
    return;
  }
  if (!workspace) {
    setError("A workspace path is required for a coding run.");
    render();
    return;
  }
  state.runBusy = true;
  clearError();
  render();
  try {
    const payload = await state.api.post("/workbench/runs", {
      prompt,
      workspace,
      agent,
      mode: state.mode,
      perms: state.perms,
      session_id: state.conversation?.session_id || "",
    });
    state.draft = "";
    state.workDraft = "";
    state.workNotice = "";
    const promptInput = state.root?.querySelector("#fw-prompt");
    if (promptInput) promptInput.value = "";
    state.recentRuns = [payload.run, ...state.recentRuns].filter(Boolean).slice(0, 10);
    // The route change loads the run and conversation once. Calling loadRun here as
    // well opened two event streams and closed one immediately.
    state.router.navigate({ name: "chat", id: payload.session_id || "", query: { run: payload.run_id } });
  } catch (error) {
    setError(error);
  } finally {
    state.runBusy = false;
    render();
  }
}

async function startWorkRun(form) {
  const workspace = String(form.elements.workspace?.value || "").trim();
  const prompt = String(form.elements.prompt?.value || "").trim();
  const agent = String(form.elements.agent?.value || "builder");
  state.workspace = workspace;
  state.mode = String(form.elements.mode?.value || state.mode);
  state.perms = String(form.elements.perms?.value || state.perms);
  await startRun({ prompt, workspace, agent });
}

async function runScopedAgent(form) {
  const scope = String(form.elements.scope?.value || "");
  const prompt = String(form.elements.prompt?.value || "").trim();
  const [agent, task] = scope.split("/", 2);
  if (!agent || !task) {
    setError("Choose an agent and task from the roster.");
    render();
    return;
  }
  if (!prompt) {
    setError("Write a prompt for the scoped run.");
    render();
    return;
  }
  state.agentBusy = true;
  state.agentRun = null;
  clearError();
  render();
  try {
    state.agentRun = await state.api.post("/workbench/agents/run", { agent, task, prompt }, { timeoutMs: 135000 });
  } catch (error) {
    setError(error);
  } finally {
    state.agentBusy = false;
    render();
  }
}

async function callMcpTool(form) {
  const server = String(form.dataset.server || state.mcpSelected);
  const tool = String(form.elements.tool?.value || state.mcpTool);
  const raw = String(form.elements.arguments?.value || "{}").trim() || "{}";
  let argumentsPayload;
  try {
    argumentsPayload = JSON.parse(raw);
  } catch {
    state.mcpCallError = "Arguments must be a JSON object.";
    render();
    return;
  }
  if (!argumentsPayload || typeof argumentsPayload !== "object" || Array.isArray(argumentsPayload)) {
    state.mcpCallError = "Arguments must be a JSON object.";
    render();
    return;
  }
  if (!server || !tool) {
    state.mcpCallError = "Choose a read-only tool first.";
    render();
    return;
  }
  state.mcpBusy = true;
  state.mcpCallError = "";
  state.mcpCall = null;
  render();
  try {
    state.mcpCall = await state.api.post(
      `/workbench/mcp/${encodeURIComponent(server)}/call`,
      { tool, arguments: argumentsPayload },
      { timeoutMs: 45000 }
    );
  } catch (error) {
    state.mcpCallError = error?.message || "The MCP tool call failed.";
  } finally {
    state.mcpBusy = false;
    render();
  }
}

async function cancelRun(id) {
  state.runBusy = true;
  try {
    const payload = await state.api.post(`/workbench/runs/${encodeURIComponent(id)}/cancel`, {});
    state.run = { ...(state.run || {}), run: payload.run };
    clearError();
  } catch (error) {
    setError(error);
  } finally {
    state.runBusy = false;
    render();
  }
}

async function settleQuestion(runId, approvalId, body) {
  try {
    await state.api.post(
      `/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`,
      body
    );
    await loadRun(runId);
  } catch (error) {
    setError(error);
  } finally {
    render();
  }
}

async function decideApproval(runId, approvalId, approved, { grantRun = false } = {}) {
  state.runBusy = true;
  try {
    await state.api.post(
      `/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`,
      grantRun && approved ? { approved, grant_run: true } : { approved }
    );
    await loadRun(runId);
  } catch (error) {
    setError(error);
  } finally {
    state.runBusy = false;
    render();
  }
}

async function renameConversation(id) {
  const current = state.conversation?.record?.title || "";
  const title = globalThis.prompt?.("Conversation title", current);
  if (title === null || title === undefined) return;
  try {
    await state.api.post(`/workbench/conversations/${encodeURIComponent(id)}/rename`, { title });
    await loadConversation(id);
    state.saved = "Conversation renamed.";
    clearError();
  } catch (error) {
    setError(error);
  }
  render();
}

async function exportConversation(id) {
  try {
    const payload = await state.api.get(`/workbench/conversations/${encodeURIComponent(id)}/export`, { format: "markdown" });
    downloadText(payload.filename, payload.text, payload.media_type);
    state.saved = "Conversation exported.";
    clearError();
  } catch (error) {
    setError(error);
  }
  render();
}

async function trashConversation(id) {
  const confirmed = globalThis.prompt?.(`Type the session id to move it to trash:\n${id}`);
  if (confirmed !== id) return;
  try {
    await state.api.post(`/workbench/conversations/${encodeURIComponent(id)}/trash`, { confirm: confirmed });
    if (state.conversation?.session_id === id) state.conversation = null;
    state.conversations = state.conversations.filter((row) => row.session_id !== id);
    state.saved = "Conversation moved to trash.";
    clearError();
    state.router.navigate({ name: "home" });
  } catch (error) {
    setError(error);
  }
  render();
}

async function searchConversations(query) {
  state.conversationQuery = query;
  try {
    const payload = await state.api.get("/workbench/conversations", { q: query, limit: 30 });
    state.conversations = payload.rows || [];
    clearError();
  } catch (error) {
    setError(error);
  }
  render();
}

function cycleWallpaper() {
  const order = ["off", "nebula", "sparky"];
  const next = order[(order.indexOf(state.preferences.wallpaper) + 1) % order.length];
  settingsPatch({ wallpaper: next });
}

function navigateHash(hash) {
  if (!hash) return;
  if (globalThis.location?.hash === hash) state.router.start((route) => onRoute(route));
  else if (globalThis.location) globalThis.location.hash = hash;
}

function runPaletteCommand(command) {
  state.paletteOpen = false;
  if (command === "new-chat") newChat();
  else if (command === "cycle-wallpaper") cycleWallpaper();
  else if (command === "toggle-sidebar") {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    render();
  } else if (command === "toggle-inspector") {
    state.inspectorOpen = !state.inspectorOpen;
    render();
  }
}

function newChat() {
  resetRunView();
  state.conversation = null;
  state.draft = "";
  state.error = "";
  state.paletteOpen = false;
  state.router.navigate({ name: "chat" });
  render();
}

function onRoute(route) {
  state.route = route;
  state.paletteOpen = false;
  if (route.name !== "chat") state.conversationRequest += 1;
  if (route.name !== "screen") {
    // Leaving the panel ends the capture loop and drops the last frame.
    if (state.screenTimer || state.screenWatching) stopScreenWatch();
    state.screenFrame = null;
    state.screenError = "";
    state.screenTransport = "";
    state.screenRefused = false;
  }
  if (route.name === "connectors") {
    resetRunView();
    ensureConnectors();
    render();
    return;
  }
  if (route.name === "autonomy") {
    resetRunView();
    ensureAutonomy();
    render();
    return;
  }
  if (route.name === "screen") {
    resetRunView();
    ensureScreen();
    render();
    return;
  }
  if (route.name === "chat") {
    const runId = route.query?.get?.("run");
    if (!runId) {
      resetRunView();
      if (!route.id) state.conversation = null;
    }
    if (route.id && state.conversation?.session_id !== route.id) loadConversation(route.id);
    else {
      state.conversationRequest += 1;
      render();
    }
    if (runId) loadRun(runId);
  } else if (route.name === "runs") {
    loadRun(route.id);
  } else if (route.name === "agents") {
    resetRunView();
    if (route.sub === "work") {
      ensureWorkspaces();
      // The work view's recent-run list is part of the bootstrap payload.
      if (!state.loaded) refreshAll();
    } else if (route.sub === "mcp") ensureMcp();
    else if (route.sub === "plugins") ensurePlugins();
    else {
      ensureAgents();
      ensureRosterCustomization();
    }
    render();
  } else if (route.name === "settings") {
    resetRunView();
    ensureSettings();
    render();
  } else {
    resetRunView();
    if (SYSTEM_SECTIONS.has(route.name)) {
      ensureSnapshot();
      if (route.name === "logs") ensureLogs();
      if (route.name === "automations") ensureAutomations();
      if (route.name === "website" && route.sub === "knowledge") ensureKnowledge();
      render();
    } else if (route.name === "home" && !state.loaded) refreshAll();
    else render();
  }
}

function onClick(event) {
  const target = event.target.closest("[data-action]");
  if (!target) return;
  const action = target.dataset.action;
  if (action === "palette-close" && !event.target.closest("[data-stop-click]")) {
    state.paletteOpen = false;
    render();
    return;
  }
  if (action === "navigate") {
    if (globalThis.innerWidth <= 700) state.sidebarCollapsed = false;
    navigateHash(target.dataset.hash);
    return;
  }
  if (action === "refresh") {
    refreshView();
    return;
  }
  if (action === "toggle-sidebar") {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    render();
    return;
  }
  if (action === "toggle-inspector") {
    state.inspectorOpen = !state.inspectorOpen;
    render();
    return;
  }
  if (action === "open-palette") {
    state.paletteOpen = true;
    state.paletteQuery = "";
    state.paletteSelected = 0;
    render();
    return;
  }
  if (action === "palette-pick") {
    const hash = target.dataset.hash;
    state.paletteOpen = false;
    if (hash) navigateHash(hash);
    else runPaletteCommand(target.dataset.command || "");
    return;
  }
  if (action === "new-chat") {
    newChat();
    return;
  }
  if (action === "cycle-wallpaper") {
    cycleWallpaper();
    return;
  }
  if (action === "widget-up" || action === "widget-down") {
    const key = target.dataset.widget || target.dataset.key;
    const current = state.preferences.home_widgets;
    const index = current.indexOf(key);
    if (index >= 0) {
      const next = moveItem(current, index, index + (action === "widget-up" ? -1 : 1));
      settingsPatch({ home_widgets: next });
    }
    return;
  }
  if (action === "widget-collapse") {
    const key = target.dataset.widget;
    state.collapsedWidgets = state.collapsedWidgets.includes(key)
      ? state.collapsedWidgets.filter((item) => item !== key)
      : [...state.collapsedWidgets, key];
    render();
    return;
  }
  if (action === "section-up" || action === "section-down") {
    const key = target.dataset.key;
    const current = state.preferences.sidebar;
    const index = current.indexOf(key);
    if (index >= 0) {
      const next = moveItem(current, index, index + (action === "section-up" ? -1 : 1));
      settingsPatch({ sidebar: next });
    }
    return;
  }
  if (action === "add-section") {
    settingsPatch({ sidebar: [...state.preferences.sidebar, target.dataset.key] });
    return;
  }
  if (action === "add-widget") {
    settingsPatch({ home_widgets: [...state.preferences.home_widgets, target.dataset.key] });
    return;
  }
  if (action === "reset-preferences") {
    settingsPatch({ reset: true });
    return;
  }
  if (action === "set-wallpaper") {
    settingsPatch({ wallpaper: target.dataset.mode });
    return;
  }
  if (action === "answer" || action === "answer-skip") {
    const typed = action === "answer" ? target.dataset.answer || globalThis.prompt?.("Your answer", "") : "";
    if (action === "answer" && !String(typed || "").trim()) return;
    settleQuestion(target.dataset.run, target.dataset.approvalId, action === "answer" ? { answer: typed } : { approved: "skip" });
    return;
  }
  if (action === "approve") {
    decideApproval(target.dataset.run, target.dataset.approvalId, target.dataset.approved === "true", { grantRun: target.dataset.grantRun === "true" });
    return;
  }
  if (action === "cancel-run") {
    cancelRun(target.dataset.run);
    return;
  }
  if (action === "rename-conversation") {
    renameConversation(target.dataset.session);
    return;
  }
  if (action === "export-conversation") {
    exportConversation(target.dataset.session);
    return;
  }
  if (action === "trash-conversation") {
    trashConversation(target.dataset.session);
    return;
  }
  if (action === "automation-edit") {
    editAutomation(target.dataset.name);
    return;
  }
  if (action === "automation-run") {
    runAutomation(target.dataset.name);
    return;
  }
  if (action === "automation-history") {
    loadAutomationHistory(target.dataset.name);
    return;
  }
  if (action === "automation-cancel") {
    state.automationDraft = null;
    state.automationPreview = null;
    state.automationHistory = null;
    state.automationHistoryName = "";
    state.automationNotice = "";
    render();
    return;
  }
  if (action === "mcp-select") {
    inspectMcp(target.dataset.server);
    return;
  }
  if (action === "mcp-health") {
    state.mcpSelected = target.dataset.server || state.mcpSelected;
    loadMcpHealth(target.dataset.server);
    return;
  }
  if (action === "mcp-tools") {
    state.mcpSelected = target.dataset.server || state.mcpSelected;
    loadMcpTools(target.dataset.server, true);
    return;
  }
  if (action === "plugin-select") {
    inspectPlugin(target.dataset.plugin);
    return;
  }
  if (action === "plugin-enable" || action === "plugin-disable" || action === "plugin-remove") {
    pluginLifecycle(target.dataset.plugin, action.slice("plugin-".length));
    return;
  }
  if (action === "settings-discard") {
    state.settingsPreview = null;
    state.settingsNotice = "";
    render();
    return;
  }
  if (action === "settings-revert") {
    revertSettings(target.dataset.revision);
    return;
  }
  if (action === "roster-discard") {
    state.rosterDraft = state.customizationPayload?.raw || "";
    state.rosterPreview = null;
    state.rosterNotice = "";
    state.customizationError = "";
    render();
    return;
  }
  if (action === "skill-discard") {
    state.knowledgeDraft = state.knowledgeSkill?.text || "";
    state.knowledgePreview = null;
    state.knowledgeNotice = "";
    state.knowledgeError = "";
    render();
    return;
  }
  if (action === "skill-select") {
    openSkill(target.dataset.agent, target.dataset.skill);
    return;
  }
  if (action === "customization-revert") {
    revertCustomization(target.dataset.revision);
    return;
  }
  if (action === "connector-install") {
    installConnector(target.dataset.connector);
    return;
  }
  if (action === "connector-save-secret") {
    saveConnectorSecret(target.dataset.env, target);
    return;
  }
  if (action === "autonomy-focus") {
    setAutonomyFocus();
    return;
  }
  if (action === "autonomy-pause") {
    const select = state.root?.querySelector("#fw-pause-duration");
    autonomyAction("pause", { duration: select?.value || "2h" });
    return;
  }
  if (action === "autonomy-resume") {
    autonomyAction("resume");
    return;
  }
  if (action === "autonomy-plan") {
    autonomyAction("plan");
    return;
  }
  if (action === "screen-start") {
    startScreenWatch();
    return;
  }
  if (action === "screen-stop") {
    stopScreenWatch();
    render();
    return;
  }
  if (action === "load-logs") {
    const select = state.root?.querySelector("#fw-log-unit");
    const unit = select?.value || state.logsUnit;
    if (unit) loadLogs(unit, true);
  }
}

function onSubmit(event) {
  if (event.target.id === "fw-autonomy-controls") {
    // Enter inside the focus select must not reload the page.
    event.preventDefault();
    setAutonomyFocus();
    return;
  }
  if (event.target.id === "fw-composer") {
    event.preventDefault();
    startRun();
    return;
  }
  if (event.target.id === "fw-conv-search") {
    event.preventDefault();
    searchConversations(event.target.elements.q.value);
    return;
  }
  if (event.target.id === "fw-automation-form") {
    event.preventDefault();
    previewAutomation(event.target);
    return;
  }
  if (event.target.id === "fw-automation-apply") {
    event.preventDefault();
    applyAutomation(event.target);
    return;
  }
  if (event.target.id === "fw-work-form") {
    event.preventDefault();
    startWorkRun(event.target);
    return;
  }
  if (event.target.id === "fw-agent-form") {
    event.preventDefault();
    runScopedAgent(event.target);
    return;
  }
  if (event.target.id === "fw-mcp-call-form") {
    event.preventDefault();
    callMcpTool(event.target);
    return;
  }
  if (event.target.id === "fw-plugin-install-form") {
    event.preventDefault();
    installPlugin(event.target);
    return;
  }
  if (event.target.id === "fw-settings-form") {
    event.preventDefault();
    previewSettings(event.target);
    return;
  }
  if (event.target.id === "fw-settings-apply") {
    event.preventDefault();
    applySettings(event.target);
    return;
  }
  if (event.target.id === "fw-roster-form") {
    event.preventDefault();
    previewRoster(event.target);
    return;
  }
  if (event.target.id === "fw-roster-apply") {
    event.preventDefault();
    applyRoster(event.target);
    return;
  }
  if (event.target.id === "fw-skill-form") {
    event.preventDefault();
    previewSkill(event.target);
    return;
  }
  if (event.target.id === "fw-skill-apply") {
    event.preventDefault();
    applySkill(event.target);
  }
}

function onInput(event) {
  if (event.target.id === "fw-prompt") state.draft = event.target.value;
  if (event.target.id === "fw-workspace") state.workspace = event.target.value;
  if (event.target.id === "fw-work-prompt") state.workDraft = event.target.value;
  if (event.target.id === "fw-agent-prompt") state.agentPrompt = event.target.value;
  if (event.target.id === "fw-roster-draft") state.rosterDraft = event.target.value;
  if (event.target.id === "fw-skill-draft") state.knowledgeDraft = event.target.value;
  if (event.target.id === "fw-mcp-arguments") state.mcpArguments = event.target.value;
  if (event.target.id === "fw-palette-input") {
    state.paletteQuery = event.target.value;
    state.paletteSelected = 0;
    render();
  }
}

function onChange(event) {
  if (event.target.id === "fw-mode") state.mode = event.target.value;
  if (event.target.id === "fw-perms") state.perms = event.target.value;
  if (event.target.id === "fw-mcp-tool") state.mcpTool = event.target.value;
  if (event.target.id === "fw-log-unit") {
    if (event.target.value) loadLogs(event.target.value);
    return;
  }
  if (event.target.id === "fw-reduced-motion") settingsPatch({ reduced_motion: event.target.checked });
  if (event.target.dataset.action === "toggle-section-collapsed") {
    const key = event.target.dataset.key;
    const collapsed = event.target.checked
      ? [...new Set([...state.preferences.collapsed, key])]
      : state.preferences.collapsed.filter((item) => item !== key);
    settingsPatch({ collapsed });
  }
}

function onKeyDown(event) {
  if (!state.visible) return;
  const modifier = event.ctrlKey || event.metaKey;
  if (modifier && event.key.toLowerCase() === "k") {
    event.preventDefault();
    state.paletteOpen = !state.paletteOpen;
    state.paletteQuery = "";
    state.paletteSelected = 0;
    render();
    return;
  }
  if (event.key === "Escape" && state.paletteOpen) {
    state.paletteOpen = false;
    render();
    return;
  }
  if (state.paletteOpen) {
    const matches = filterPalette(state.paletteQuery);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (matches.length) {
        const step = event.key === "ArrowDown" ? 1 : -1;
        state.paletteSelected = (state.paletteSelected + step + matches.length) % matches.length;
        render();
      }
      return;
    }
    if (event.key === "Enter" && matches.length) {
      event.preventDefault();
      const item = matches[Math.min(state.paletteSelected, matches.length - 1)];
      state.paletteOpen = false;
      if (item.hash) navigateHash(item.hash);
      else runPaletteCommand(item.action || "");
      return;
    }
  }
  if (modifier && event.key.toLowerCase() === "b") {
    event.preventDefault();
    state.sidebarCollapsed = !state.sidebarCollapsed;
    render();
  } else if (modifier && event.key.toLowerCase() === "r") {
    event.preventDefault();
    state.inspectorOpen = !state.inspectorOpen;
    render();
  } else if (modifier && event.key.toLowerCase() === "n") {
    event.preventDefault();
    cycleWallpaper();
  } else if (event.target.id === "fw-prompt" && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    startRun();
  }
}

function mount() {
  if (state.mounted) return;
  state.root = document.getElementById("faraday-view");
  if (!state.root) return;
  state.root.addEventListener("click", onClick);
  state.root.addEventListener("submit", onSubmit);
  state.root.addEventListener("input", onInput);
  state.root.addEventListener("change", onChange);
  document.addEventListener("keydown", onKeyDown);
  let lastNarrow = globalThis.innerWidth ? globalThis.innerWidth <= 940 : false;
  globalThis.addEventListener?.("resize", () => {
    if (!state.visible || !globalThis.innerWidth) return;
    if (state.wallpaper && state.preferences?.wallpaper !== "off") {
      state.wallpaper.resize();
      state.wallpaper.draw(state.wallpaper.frame);
    }
    const narrow = globalThis.innerWidth <= 940;
    if (narrow !== lastNarrow) {
      lastNarrow = narrow;
      if (narrow && state.inspectorOpen) {
        state.inspectorOpen = false;
        render();
      }
    }
  });
  state.mounted = true;
}

function show() {
  mount();
  if (!state.root) return;
  state.visible = true;
  document.body.classList.add("fw-workbench-active");
  state.root.classList.remove("hidden");
  state.root.classList.add("fw-mounted");
  if (!state.loaded) refreshAll();
  state.router.start(onRoute);
  render();
}

function hide() {
  state.visible = false;
  document.body.classList.remove("fw-workbench-active");
  closeStream();
  stopScreenWatch();
  state.wallpaper?.stop?.();
  state.screenFrame = null;
  state.router.stop();
  state.root?.classList.add("hidden");
}

function boot() {
  mount();
  if (state.root) show();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}
