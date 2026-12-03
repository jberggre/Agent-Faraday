import { WorkbenchApi } from "./api.js";
import { draftWithAgentModels } from "./roster-draft.js";
import { revertTurnFlow } from "./components/revert.js";
import { openReview } from "./components/review.js";
import { bringCopy, dropCopy, openCopy } from "./components/copy.js";
import { AddonsView } from "./views/addons.js";
import { DirectoriesView } from "./views/directories.js";
import { LessonsView } from "./views/lessons.js";
import { ServicesView } from "./views/services.js";
import { TrustCard } from "./views/trust.js";
import { GUIDED_GOALS } from "./components/onboarding.js";
import { MascotTutor } from "./components/mascot-tutor.js";
import { Wallpaper } from "./components/wallpaper.js";
import { appRouteHash, parseAppRoute, renderShell, shellProps } from "./app-shell.js";
import {
  applyRunEvent,
  buildRunRequest,
  contextPromptLines,
  friendlyRunError,
  loadRouteChoice,
  mergeReattachedTurn,
  pendingQuestion,
  mentionAt,
  projectFilePickerKey,
  pickActiveRun,
  saveRouteChoice,
  turnFromRun,
} from "./app-chat.js";
import { isActiveRunStatus, mergeApproval } from "./state.js";
import { captureScroll, restoreScroll } from "./scroll-preserve.js";
import { fitPreviewFrames } from "./preview-fit.js";
import { findMark, focusMark, latest, once } from "./latest.js";

const diffTurn = latest();
const copyTurn = latest();
const touchTurn = latest();
const pressOnce = once();

const UI_PREFS_KEY = "faraday.app.ui.v1";
const VALID_THEMES = new Set(["nebula-dark", "nebula-light", "obsidian", "slate", "system"]);
const VALID_WALLPAPERS = new Set(["off", "nebula", "buddy", "vesper"]);
const VALID_MASCOTS = new Set(["nebula", "buddy", "vesper"]);

const BUILD_EVENT_KINDS = [
  "run.started",
  "run.model_fallback",
  "run.delta",
  "run.tool",
  "run.check",
  "run.approval",
  "run.steer",
  "run.done",
  "run.failed",
  "run.cancelled",
];
const TERMINAL_BUILD_EVENT_KINDS = new Set(["run.done", "run.failed", "run.cancelled"]);
const TERMINAL_RUN_STATUSES = new Set(["succeeded", "done", "failed", "cancelled"]);
const BUILD_POLL_MS = 2000;

function loadUiPrefs() {
  try {
    const raw = JSON.parse(globalThis.localStorage?.getItem(UI_PREFS_KEY) || "{}");
    const obj = raw && typeof raw === "object" ? raw : {};
    return {
      theme: VALID_THEMES.has(obj.theme) ? obj.theme : "nebula-dark",
      wallpaper: VALID_WALLPAPERS.has(obj.wallpaper) ? obj.wallpaper : "off",
      reducedMotion: Boolean(obj.reducedMotion),
      tutorEnabled: typeof obj.tutorEnabled === "boolean" ? obj.tutorEnabled : true,
      tutorMascot: VALID_MASCOTS.has(obj.tutorMascot) ? obj.tutorMascot : "nebula",
      dismissedTips: Array.isArray(obj.dismissedTips) ? obj.dismissedTips.map(String) : [],
      onboardingDone: Boolean(obj.onboardingDone),
      showTechnical: Boolean(obj.showTechnical),
      memorySync: typeof obj.memorySync === "boolean" ? obj.memorySync : true,
      sidebarOpen: typeof obj.sidebarOpen === "boolean" ? obj.sidebarOpen : true,
    };
  } catch {
    return {
      theme: "nebula-dark",
      wallpaper: "off",
      reducedMotion: false,
      tutorEnabled: true,
      tutorMascot: "nebula",
      dismissedTips: [],
      onboardingDone: false,
      showTechnical: false,
      memorySync: true,
      sidebarOpen: true,
    };
  }
}

function saveUiPrefs(state) {
  try {
    globalThis.localStorage?.setItem(
      UI_PREFS_KEY,
      JSON.stringify({
        theme: state.theme,
        wallpaper: state.wallpaper,
        reducedMotion: state.reducedMotion,
        tutorEnabled: state.tutorEnabled,
        tutorMascot: state.tutorMascot,
        dismissedTips: state.dismissedTips,
        onboardingDone: state.onboardingDone,
        showTechnical: state.showTechnical,
        memorySync: state.memorySync,
        sidebarOpen: state.sidebarOpen,
      }),
    );
  } catch {
    // Storage may be unavailable in restricted contexts.
  }
}

function applyThemeToDocument(theme, wallpaper = "off", reducedMotion = false) {
  const chosen = VALID_THEMES.has(theme) ? theme : "nebula-dark";
  const chosenWallpaper = VALID_WALLPAPERS.has(wallpaper) ? wallpaper : "off";
  if (globalThis.document?.documentElement) {
    const el = globalThis.document.documentElement;
    el.dataset.theme = chosen;
    el.dataset.wallpaper = chosenWallpaper;
    el.dataset.reducedMotion = reducedMotion ? "true" : "false";
  }
}

const savedUi = loadUiPrefs();
applyThemeToDocument(savedUi.theme, savedUi.wallpaper, savedUi.reducedMotion);
const appWallpaper = new Wallpaper(null);
globalThis.addEventListener?.("resize", () => {
  if (appWallpaper.canvas && appWallpaper.mode !== "off") {
    appWallpaper.resize();
    appWallpaper.draw(appWallpaper.frame);
  }
});

const root = document.querySelector("#faraday-app");
const api = new WorkbenchApi();
const services = new ServicesView({ document, api });
const lessons = new LessonsView({ document, api });
const addons = new AddonsView({ document, api });
const directories = new DirectoriesView({ document, api });
const trust = new TrustCard({ document, api });

const state = {
  route: parseAppRoute(globalThis.location?.hash || ""),
  projects: [],
  projectsLoaded: false,
  status: null,
  setup: null,
  quotas: null,
  dashboardData: null,
  marketData: null,
  marketLoading: false,
  marketError: "",
  marketNotice: "",
  marketBusy: "",
  marketPreview: null,
  marketQuery: "",
  marketSource: "all",
  marketTool: "all",
  marketLimit: 50,
  marketSendAlong: {},
  addonsItems: [],
  newTemplate: "",
  sideTab: "preview",
  previewViewport: "desktop",
  automationsData: null,
  automationsLoading: false,
  automationsBusyName: "",
  automationsError: "",
  automationsNotice: "",
  automationsHistory: null,
  snapshot: null,
  snapshotError: "",
  // The Connect-an-assistant window: { step, id, opened, result, busy, error }.
  signin: null,
  drawerOpen: false,
  // A phone opens on the page itself; the menu is one tap away.
  sidebarOpen: savedUi.sidebarOpen && !Boolean(globalThis.matchMedia?.("(max-width: 720px)")?.matches),
  activeModal: "",
  settingsTab: "general",
  wizardStep: 1,
  theme: savedUi.theme,
  wallpaper: savedUi.wallpaper,
  reducedMotion: savedUi.reducedMotion,
  tutorEnabled: savedUi.tutorEnabled,
  tutorMascot: savedUi.tutorMascot,
  dismissedTips: savedUi.dismissedTips,
  activeTutorTip: "",
  onboardingDone: savedUi.onboardingDone,
  showTechnical: savedUi.showTechnical,
  showDevTools: false,
  connectionsTab: "assistants",
  devices: null,
  devicesBusy: false,
  devicesError: "",
  devicesNotice: "",
  deviceJoin: null,
  deviceSites: {},
  memorySync: savedUi.memorySync,
  memorySyncNotice: "",
  preview: null,
  previewRequest: 0,
  errors: { projects: "", status: "", touch: "", add: "", remove: "", create: "", find: "", found: "", chat: "" },
  turnsByProject: {},
  routeChoicesByProject: {},
  draftsByProject: {},
  landingDraft: "",
  advancedOpenByProject: {},
  chatBusy: false,
  activeRun: null,
  lastProject: "",
  addPath: "",
  addingProject: false,
  found: [],
  finding: false,
  creating: false,
  experienceError: "",
  newName: "",
  findNote: "",
  pendingFocusNewProject: false,
  activeDiff: null,
  activeCopy: null,
  activeReview: null,
  untilByProject: {},
  planFirstByProject: {},
  // The plan approvals the next build carries: { [project]: { run_id, items } }.
  planBuildByProject: {},
  modelCatalogue: [],
  modelsLoading: false,
  modelBoxOpen: false,
  roster: null,
  rosterPreview: null,
  rosterBusy: false,
  rosterError: "",
  rosterNotice: "",
  modelByProject: {},
  providersByProject: {},
  untilOpen: false,
  treeChoice: null,
  attachedImagesByProject: {},
  contextItemsByProject: {},
  contextPickerFilesByProject: {},
  contextMenuOpen: false,
  contextEntryMode: "",
  contextEntryValue: "",
  contextPickerOpen: false,
  contextPickerQuery: "",
  contextPickerSelected: 0,
  contextMentionStart: null,
  contextMentionQuery: "",
  contextFileRequest: 0,
  contextUiProject: "",
};

const tutor = new MascotTutor({
  document,
  onLearnMore(tip) {
    if (!tip?.learnPrompt) return;
    dismissTutorTip(tip.id);
    const project = String(state.route.project || "");
    if (project) {
      setDraft(tip.learnPrompt, project);
      render();
      void sendBuildMessage();
    } else {
      state.landingDraft = tip.learnPrompt;
      render();
      root?.querySelector("#build-prompt")?.focus();
    }
  },
  onDismiss(tipId) {
    dismissTutorTip(tipId);
  },
  onPause(tipId) {
    if (tipId) dismissTutorTip(tipId);
    state.tutorEnabled = false;
    state.activeTutorTip = "";
    saveUiPrefs(state);
    render();
  },
});

// A tip sits over real controls, so it steps aside on its own after a while.
const TIP_VISIBLE_MS = 20000;
let tipTimer = 0;

function showTutorTip(tipId) {
  if (!state.tutorEnabled || !tipId) return;
  if (state.dismissedTips.includes(tipId)) return;
  state.activeTutorTip = tipId;
  globalThis.clearTimeout?.(tipTimer);
  tipTimer = globalThis.setTimeout?.(() => {
    if (state.activeTutorTip !== tipId) return;
    state.activeTutorTip = "";
    render();
  }, TIP_VISIBLE_MS);
}

function dismissTutorTip(tipId) {
  if (tipId && !state.dismissedTips.includes(tipId)) {
    state.dismissedTips = [...state.dismissedTips, tipId];
  }
  if (state.activeTutorTip === tipId) state.activeTutorTip = "";
  saveUiPrefs(state);
  render();
}

function captureFocus() {
  const element = globalThis.document?.activeElement;
  if (!element || element === root || !root.contains(element)) return null;
  const mark = focusMark(root, element);
  if ("selectionStart" in element) Object.assign(mark, { start: element.selectionStart, end: element.selectionEnd });
  return mark;
}

function restoreFocus(saved) {
  if (!saved) return;
  const next = findMark(root, saved, (value) => (globalThis.CSS?.escape ? globalThis.CSS.escape(value) : value));
  if (!next || next.disabled || next === globalThis.document?.activeElement) return;
  next.focus({ preventScroll: true });
  if (saved.start === undefined) return;
  try {
    next.setSelectionRange(saved.start, saved.end);
  } catch {
    // An input type without a selection range keeps its default caret.
  }
}

function currentDraft(path = String(state.route.project || "")) {
  return path ? String(state.draftsByProject[path] || "") : String(state.landingDraft || "");
}

function setDraft(value, path = String(state.route.project || "")) {
  if (!path) {
    state.landingDraft = String(value || "");
    return;
  }
  state.draftsByProject[path] = String(value || "");
}

function render() {
  if (!root) return;
  applyThemeToDocument(state.theme, state.wallpaper, state.reducedMotion);
  const projectPath = String(state.route.project || "");
  if (state.contextUiProject !== projectPath) {
    state.contextUiProject = projectPath;
    state.contextMenuOpen = false;
    state.contextEntryMode = "";
    state.contextEntryValue = "";
    state.contextPickerOpen = false;
    state.contextPickerQuery = "";
    state.contextPickerSelected = 0;
    state.contextMentionStart = null;
    state.contextMentionQuery = "";
  }
  if (projectPath) state.lastProject = projectPath;
  const previousAdvanced = root.querySelector(".fa-app-advanced");
  if (previousAdvanced && projectPath) {
    state.advancedOpenByProject[projectPath] = Boolean(previousAdvanced.open);
  }
  const previousUntil = root.querySelector(".fa-app-until");
  if (previousUntil) state.untilOpen = Boolean(previousUntil.open);

  const savedFocus = captureFocus();
  // A new page, project, Dashboard section or Connections tab opens at its top.
  const scrollRoute = `${state.route.tab}:${state.route.project || ""}:${state.route.section || ""}:${state.connectionsTab || ""}`;
  const savedScroll = state.scrollRoute === scrollRoute ? captureScroll(root) : [];
  state.scrollRoute = scrollRoute;
  root.innerHTML = renderShell(shellProps({
    ...state,
    draft: currentDraft(projectPath),
    routeChoice: selectedRoute(),
    marketState: {
      ...(state.marketData || {}),
      loading: state.marketLoading,
      error: state.marketError,
      notice: state.marketNotice,
      busy: state.marketBusy,
      preview: state.marketPreview,
      query: state.marketQuery,
      source: state.marketSource,
      tool: state.marketTool,
      sendAlong: state.marketSendAlong,
      limit: state.marketLimit,
    },
    models: state.modelCatalogue || [],
  }));

  services.attach(root.querySelector("#fa-app-services-mount"));
  lessons.attach(root.querySelector("#fa-app-lessons"));
  addons.attach(root.querySelector("#fa-app-addons"));
  directories.attach(root.querySelector("#fa-app-directories"));
  trust.attach(root.querySelector("#fa-app-trust"), projectPath);

  const wallpaperCanvas = root.querySelector("#fa-app-wallpaper");
  if (wallpaperCanvas) {
    const modeChanged = appWallpaper.canvas !== wallpaperCanvas
      || appWallpaper.mode !== state.wallpaper
      || Boolean(appWallpaper.reducedMotion) !== Boolean(state.reducedMotion);
    appWallpaper.canvas = wallpaperCanvas;
    if (modeChanged) {
      appWallpaper.setMode(state.wallpaper, { reducedMotion: state.reducedMotion });
    } else if (state.wallpaper !== "off") {
      appWallpaper.resize();
      appWallpaper.draw(appWallpaper.frame);
    }
  } else {
    appWallpaper.stop();
    appWallpaper.canvas = null;
  }

  const tutorMount = root.querySelector("#fa-app-tutor");
  if (tutorMount) {
    tutor.attach(tutorMount);
    tutor.update({
      enabled: state.tutorEnabled && !state.activeModal,
      mascot: state.tutorMascot,
      reducedMotion: state.reducedMotion,
      tipId: state.activeTutorTip,
      open: Boolean(state.activeTutorTip),
      mood: state.chatBusy ? "thinking" : "pleased",
    });
  }

  const advanced = root.querySelector(".fa-app-advanced");
  if (advanced && projectPath && state.advancedOpenByProject[projectPath]) {
    advanced.open = true;
  }
  const errorLine = root.querySelector("#app-error");
  const errors = Object.entries(state.errors)
    .filter(([key, value]) => key !== "chat" && value)
    .map(([, value]) => value);
  if (state.errors.chat) errors.push(state.errors.chat);
  if (errorLine) {
    errorLine.textContent = errors.join(" ");
    errorLine.hidden = errors.length === 0;
  }
  restoreScroll(root, savedScroll, { defaultBottom: ".fa-app-conversation" });
  fitPreviewFrames(root);
  if (state.pendingFocusNewProject) {
    state.pendingFocusNewProject = false;
    root.querySelector("#new-project-name")?.focus();
  } else {
    restoreFocus(savedFocus);
  }
}

function selectedRoute(path = String(state.route.project || "")) {
  if (!path) return "auto";
  const project = state.projects.find((item) => item?.path === path);
  if (project?.private === true) return "private";
  if (!Object.hasOwn(state.routeChoicesByProject, path)) {
    state.routeChoicesByProject[path] = loadRouteChoice(path);
  }
  return state.routeChoicesByProject[path];
}

function requestError(error) {
  return error instanceof Error ? error.message : String(error);
}

function friendlyCreateError(error) {
  const code = String(error?.code || "");
  if (code === "workspace_not_allowed" || code === "invalid_projects_home") {
    return "Faraday has no folder for projects yet. Ask for help in Settings.";
  }
  if (code === "project_exists") return "A project with that name already exists. Try another name.";
  if (code === "invalid_project_name") return "Use letters or numbers in the name.";
  return requestError(error);
}

function suggestProjectName(prompt) {
  const words = String(prompt || "")
    .replace(/[^a-zA-Z0-9\s]+/g, " ")
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 4);
  if (!words.length) return `Project ${new Date().toISOString().slice(11, 19).replace(/:/g, "")}`;
  return words.join(" ").slice(0, 40);
}

async function createAndOpenProject(name, template = "") {
  const candidate = String(name || "").trim() || suggestProjectName("");
  let payload;
  try {
    payload = await api.post("/workbench/projects/create", template ? { name: candidate, template } : { name: candidate });
  } catch (error) {
    if (error?.code === "project_exists") {
      const unique = `${candidate.slice(0, 32)} ${String(Date.now()).slice(-4)}`;
      payload = await api.post("/workbench/projects/create", template ? { name: unique, template } : { name: unique });
    } else {
      throw error;
    }
  }
  if (!Array.isArray(payload?.projects)) throw new Error("Faraday could not read the new project details.");
  const path = String(payload.created?.path ?? "");
  if (!path) throw new Error("Faraday could not read the new project details.");
  state.projects = payload.projects;
  state.onboardingDone = true;
  saveUiPrefs(state);
  closeBuildRunForProject(path);
  state.route = { tab: "build", project: path };
  state.lastProject = path;
  state.preview = null;
  state.drawerOpen = false;
  clearActionErrors();
  void loadSetup();
  navigate(state.route);
  void touchProject(path);
  return path;
}

async function loadProjects() {
  try {
    const payload = await api.get("/workbench/projects");
    if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
    state.projects = payload.projects;
    state.projectsLoaded = true;
    state.errors.projects = "";
    if (!state.onboardingDone && state.projects.length === 0 && !state.route.project && !state.activeModal) {
      state.activeModal = "wizard";
      void loadAddonsSummary();
    } else if (state.projects.length > 0 && !state.onboardingDone) {
      state.onboardingDone = true;
      saveUiPrefs(state);
    }
  } catch (error) {
    state.errors.projects = `Projects unavailable: ${requestError(error)}`;
  }
  render();
}

async function loadStatus() {
  try {
    state.status = await api.get("/gpu");
    state.errors.status = "";
  } catch (error) {
    state.status = null;
    state.errors.status = `GPU status unavailable: ${requestError(error)}`;
  }
  render();
}

async function loadSetup() {
  try {
    const payload = await api.get("/workbench/setup");
    if (!Array.isArray(payload.steps) || !Array.isArray(payload.needs)) {
      throw new Error("The setup response was invalid.");
    }
    state.setup = payload;
  } catch {
    state.setup = null;
  }
  render();
}

async function loadPreferences() {
  try {
    const payload = await api.get("/workbench/preferences");
    const prefs = payload?.preferences || {};
    if (typeof prefs.wallpaper === "string") state.wallpaper = prefs.wallpaper;
    if (typeof prefs.reduced_motion === "boolean") state.reducedMotion = prefs.reduced_motion;
    render();
  } catch {
    // Preferences remain at safe defaults.
  }
}

async function loadAddonsSummary() {
  try {
    const payload = await api.get("/addons");
    if (Array.isArray(payload?.items)) {
      state.addonsItems = payload.items;
      render();
    }
  } catch {
    // Summary falls back to setup needs cleanly.
  }
}

async function revertTurn(runId) {
  if (!runId) return;
  const outcome = await revertTurnFlow({ api, runId, confirm: globalThis.confirm?.bind(globalThis), describe: requestError });
  const turn = Object.values(state.turnsByProject).flat().find((item) => item && (item.runId === runId || item.id === runId));
  if (turn && outcome.reverted) turn.reverted = true;
  if (outcome.message) state.errors.chat = outcome.message;
  render();
}

async function showReview(runId) {
  const project = String(state.route.project || "");
  state.activeReview = { runId, project, message: "Looking…" };
  state.sideTab = "changes";
  state.drawerOpen = true;
  render();
  const found = await openReview({ api, runId, describe: requestError });
  if (state.activeReview?.runId !== runId || state.activeReview?.project !== project) return;
  state.activeReview = { ...found, project };
  render();
}

async function copyStep(step, details) {
  const project = String(state.route.project || "");
  const mine = copyTurn.begin();
  const next = await step({ api, confirm: globalThis.confirm?.bind(globalThis), describe: requestError, ...details });
  if (!mine() || project !== String(state.route.project || "")) return;
  state.activeCopy = next ? { ...next, project } : null;
  if (state.activeCopy) {
    state.sideTab = "changes";
    state.drawerOpen = true;
  }
  render();
}

async function loadPreview(autoOpen = false) {
  const project = String(state.route.project || "");
  const request = ++state.previewRequest;
  if (!project) {
    state.preview = null;
    render();
    return;
  }
  let next;
  try {
    next = await api.get("/workbench/preview", { project });
  } catch (error) {
    next = { error: `The preview is unavailable: ${requestError(error)}` };
  }
  if (request !== state.previewRequest || project !== String(state.route.project || "")) return;
  state.preview = next;
  if (autoOpen && next?.found) {
    state.sideTab = "preview";
    state.drawerOpen = true;
    showTutorTip("preview_ready");
  }
  render();
}

async function loadQuotas() {
  try {
    const payload = await api.get("/workbench/quotas");
    state.quotas = payload && payload.ok ? payload : null;
  } catch {
    state.quotas = null;
  }
  render();
}

async function loadDashboard() {
  const [bootstrap, plugins, settings, settingsSchema] = await Promise.all([
    api.get("/workbench/bootstrap").catch(() => null),
    api.get("/workbench/plugins").catch(() => null),
    api.get("/workbench/settings").catch(() => null),
    api.get("/workbench/settings/schema").catch(() => null),
  ]);
  state.dashboardData = {
    bootstrap,
    plugins: Array.isArray(plugins?.plugins) ? plugins.plugins : [],
    settings,
    settingsSchema,
    settingsPreview: null,
    settingsNotice: "",
    settingsError: "",
    settingsBusy: false,
  };
  render();
}

async function loadMarket(force = false) {
  if (state.marketLoading) return;
  if (!force && (state.marketData || state.marketError)) {
    render();
    return;
  }
  state.marketLoading = true;
  state.marketError = "";
  render();
  try {
    const payload = await api.get("/market");
    if (!Array.isArray(payload?.found) || !Array.isArray(payload?.enabled)) {
      throw new Error("The skill list response was invalid.");
    }
    state.marketData = payload;
  } catch (error) {
    state.marketError = requestError(error);
  } finally {
    state.marketLoading = false;
    render();
  }
}

async function marketAction(target) {
  const action = String(target?.dataset?.marketAction || "");
  const name = String(target?.dataset?.marketName || "");
  if (!action || !name || state.marketBusy) return;
  const body = {
    name,
    source: String(target.dataset.marketSource || ""),
    path: String(target.dataset.marketPath || ""),
    ...(target.dataset.marketDigest ? { digest: target.dataset.marketDigest } : {}),
    ...(target.dataset.marketTool ? { tool: target.dataset.marketTool } : {}),
  };
  if (action === "enable" || action === "approve" || action === "disable") {
    const installed = state.marketData?.enabled?.find((row) => row.name === name);
    body.send_along = Object.hasOwn(state.marketSendAlong, name)
      ? state.marketSendAlong[name] === true
      : installed?.send_along === true;
  }
  state.marketBusy = `${name}:${action}`;
  state.marketError = "";
  state.marketNotice = "";
  render();
  try {
    const payload = await api.post(`/market/${action}`, body, { timeoutMs: 60_000 });
    if (payload?.ok === false) throw new Error(payload.reason || "The skill action was refused.");
    if (action === "scan") {
      state.marketPreview = payload;
      const installed = state.marketData?.enabled?.find((row) => row.name === name);
      state.marketSendAlong[name] = installed?.send_along === true;
      state.marketNotice = "Scan complete. Review the findings and full skill text before turning it on.";
      return;
    }
    state.marketPreview = null;
    state.marketNotice = action === "share"
      ? `Shared ${name} with ${body.tool}.`
      : action === "unshare"
        ? `Stopped sharing ${name} with ${body.tool}.`
        : action === "approve"
          ? `Approved the current files for ${name}.`
          : action === "disable"
            ? `Turned off ${name}.`
            : `Turned on ${name}.`;
    await loadMarket(true);
  } catch (error) {
    state.marketError = error?.status === 409
      ? "The skill files changed during review. Scan again before approving or turning it on."
      : requestError(error);
  } finally {
    state.marketBusy = "";
    render();
  }
}

async function changeMarketSendAlong(input) {
  const name = String(input?.dataset?.marketSendAlong || "");
  if (!name) return;
  const value = input.checked === true;
  state.marketSendAlong[name] = value;
  const installed = state.marketData?.enabled?.find((row) => row.name === name);
  if (installed?.enabled && !installed.changed) {
    state.marketBusy = `${name}:send-along`;
    state.marketError = "";
    render();
    try {
      const preview = state.marketPreview?.name === name ? state.marketPreview : null;
      await api.post("/market/enable", {
        name,
        digest: preview?.digest || installed.sha256,
        send_along: value,
      });
      await loadMarket(true);
    } catch (error) {
      state.marketError = requestError(error);
    } finally {
      state.marketBusy = "";
      render();
    }
    return;
  }
  render();
}

async function loadAutomations() {
  if (state.automationsLoading) return;
  state.automationsLoading = true;
  state.automationsError = "";
  render();
  try {
    state.automationsData = await api.get("/workbench/automations");
  } catch (error) {
    state.automationsError = `Could not read the automations: ${requestError(error)}`;
  } finally {
    state.automationsLoading = false;
    render();
  }
}

async function runAppAutomation(name) {
  if (!name || state.automationsBusyName) return;
  state.automationsBusyName = name;
  state.automationsError = "";
  state.automationsNotice = "";
  render();
  try {
    await api.post(`/workbench/automations/${encodeURIComponent(name)}/run`, {});
    state.automationsNotice = `Started ${name}.`;
  } catch (error) {
    state.automationsError = `Could not run ${name}: ${requestError(error)}`;
  } finally {
    state.automationsBusyName = "";
    render();
  }
  await loadAutomations();
  if (state.automationsHistory?.name === name) await openAppAutomationHistory(name);
}

async function openAppAutomationHistory(name) {
  if (!name) return;
  state.automationsHistory = { name, loading: true, error: "", data: null };
  render();
  try {
    const data = await api.get(`/workbench/automations/${encodeURIComponent(name)}/history`);
    state.automationsHistory = { name, loading: false, error: "", data };
  } catch (error) {
    state.automationsHistory = { name, loading: false, error: `Could not read the history: ${requestError(error)}`, data: null };
  }
  render();
}

async function loadSnapshot() {
  try {
    state.snapshot = await api.get("/snapshot");
    state.snapshotError = "";
  } catch (error) {
    state.snapshotError = `Faraday could not read its services: ${requestError(error)}`;
  }
  render();
}

// Each Dashboard section loads only what it shows.
function loadDashboardSection(section) {
  if (section === "automations") {
    void loadAutomations();
  } else if (section === "deploy") {
    void loadProjects();
    void loadDevices();
  } else if (section === "system") {
    void loadSnapshot();
    void loadSetup();
  } else if (section === "usage") {
    void loadDashboard();
    void loadQuotas();
  } else {
    void loadSnapshot();
    void loadSetup();
    void loadAutomations();
  }
}

function openDashboard(section) {
  state.activeModal = "";
  // A new address loads through the hashchange handler; the same one reloads here.
  if (!navigate({ tab: "dashboard", project: "", section })) loadDashboardSection(section);
}

// The owner signs in inside the helper's own program; Faraday only opens the terminal.
async function openHelperSignin(name) {
  if (!name || state.signin?.busy) return;
  state.signin = { ...state.signin, busy: true, error: "" };
  render();
  try {
    const payload = await api.post("/workbench/helpers/signin", { name });
    state.signin = { ...state.signin, busy: false, opened: payload };
  } catch (error) {
    state.signin = { ...state.signin, busy: false, error: requestError(error) };
  }
  render();
}

// One tiny question confirms the helper answers; a reply also clears its "needs sign-in" mark.
async function checkHelper(name) {
  if (!name || state.signin?.busy) return;
  state.signin = { ...state.signin, busy: true, result: null };
  render();
  try {
    const payload = await api.post("/workbench/helpers/check", { name }, { timeoutMs: 150000 });
    state.signin = { ...state.signin, busy: false, result: payload };
  } catch (error) {
    state.signin = { ...state.signin, busy: false, result: { ok: false, reason: requestError(error) } };
  }
  void loadSetup();
  render();
}

// On a phone the sidebar floats over the page, so it closes once a place is chosen.
function onPhone() {
  return Boolean(globalThis.matchMedia?.("(max-width: 720px)")?.matches);
}

function navigate(route) {
  if (onPhone()) state.sidebarOpen = false;
  const hash = appRouteHash(route);
  if (globalThis.location.hash === hash) {
    state.route = parseAppRoute(hash);
    render();
    return false;
  }
  globalThis.location.hash = hash;
  return true;
}

function clearActionErrors() {
  state.errors.add = "";
  state.errors.touch = "";
  state.errors.remove = "";
  state.errors.create = "";
  state.errors.find = "";
  state.errors.found = "";
}

function closeBuildRun() {
  const active = state.activeRun;
  if (!active) return;
  active.stopped = true;
  if (active.stream) {
    active.stream.close();
    active.stream = null;
  }
  if (active.poll) {
    clearTimeout(active.poll);
    active.poll = null;
  }
  state.activeRun = null;
  state.chatBusy = false;
}

function closeBuildRunForProject(path) {
  if (state.activeRun && state.activeRun.project !== path) closeBuildRun();
}

function terminalTurnStatus(status) {
  const value = String(status || "").toLowerCase();
  if (value === "failed") return "failed";
  if (value === "cancelled") return "cancelled";
  return "done";
}

function terminalNote(status, reason = "") {
  const value = String(status || "").toLowerCase();
  if (value === "failed") return friendlyRunError(reason || "Faraday could not finish.");
  if (value === "cancelled") return "Stopped.";
  return "Done.";
}

function syncActiveRunState(active, payload) {
  if (!active || active.stopped || state.activeRun !== active) return false;
  const status = String(payload?.run?.status || "").toLowerCase();
  if (!TERMINAL_RUN_STATUSES.has(status)) return false;
  const runId = String(payload?.run?.id || active.id || "");
  const reason = String(payload?.run?.reason || "");
  const turns = state.turnsByProject[active.project] || [];
  const index = turns.findIndex((item) => String(item?.id || "") === runId || String(item?.runId || "") === runId);
  if (index >= 0) {
    const next = [...turns];
    next[index] = {
      ...next[index],
      status: terminalTurnStatus(status),
      reason: status === "failed" ? terminalNote(status, reason) : String(next[index].reason || ""),
    };
    state.turnsByProject[active.project] = status === "cancelled" ? markPendingApprovalsCancelled(next, "Stopped.") : next;
  }
  state.errors.chat = status === "failed" ? terminalNote(status, reason) : "";
  closeBuildRun();
  void loadSetup();
  void loadQuotas();
  void loadPreview(true);
  render();
  return true;
}

function markPendingApprovalsCancelled(turns, reason = "No longer available") {
  return (Array.isArray(turns) ? turns : []).map((item) => {
    const turn = item && typeof item === "object" ? item : {};
    const approvals = (Array.isArray(turn.approvals) ? turn.approvals : []).map((approval) => {
      const value = approval && typeof approval === "object" ? approval : {};
      return String(value.status || "") === "pending" ? { ...value, status: "cancelled" } : value;
    });
    return { ...turn, approvals, reason: turn.reason || reason };
  });
}

function patchDeltaTurn(active) {
  if (!root || typeof root.querySelectorAll !== "function") return false;
  if (state.route.tab !== "build" || state.route.project !== active.project) return false;
  const turns = state.turnsByProject[active.project] || [];
  const turn = turns.find((item) => item && (item.id === active.id || item.runId === active.id));
  if (!turn) return false;
  const article = Array.from(root.querySelectorAll(".fa-app-turn")).find(
    (node) => (node.dataset?.runId || node.getAttribute?.("data-run-id")) === active.id,
  );
  if (!article) return false;
  const body = article.querySelector?.(".fa-app-assistant-body") || article;
  let answerNode = article.querySelector?.(".fa-app-turn-answer");
  if (!answerNode && typeof globalThis.document?.createElement === "function") {
    answerNode = globalThis.document.createElement("div");
    answerNode.className = "fa-app-turn-answer fa-app-turn-answer--streaming";
    body.appendChild?.(answerNode);
  }
  if (!answerNode) return false;
  answerNode.textContent = String(turn.text || "");
  if (article.className) article.className = "fa-app-turn fa-app-turn--streaming";
  const conv = root.querySelector?.(".fa-app-conversation");
  if (conv && typeof conv.scrollHeight === "number" && typeof conv.scrollTop === "number") {
    const gap = conv.scrollHeight - conv.scrollTop - (conv.clientHeight || 0);
    if (gap < 120) conv.scrollTop = conv.scrollHeight;
  }
  return true;
}

function applyBuildEvent(active, event) {
  if (!active || active.stopped || state.activeRun !== active || !event || typeof event !== "object") return;
  const id = event.id ?? event.seq;
  if (id !== undefined) {
    const key = String(id);
    if (active.seenEvents.has(key)) return;
    active.seenEvents.add(key);
  }
  state.turnsByProject[active.project] = applyRunEvent(state.turnsByProject[active.project] || [], event);
  const kind = String(event.kind || "");
  if (kind === "run.tool") showTutorTip("first_tools");
  if (kind === "run.approval" && event.data?.status === "pending") showTutorTip("first_approval");
  if (kind === "run.delta" && patchDeltaTurn(active)) return;
  if (TERMINAL_BUILD_EVENT_KINDS.has(kind)) {
    const status = kind === "run.failed" ? "failed" : kind === "run.cancelled" ? "cancelled" : "succeeded";
    if (status === "cancelled") {
      state.turnsByProject[active.project] = markPendingApprovalsCancelled(state.turnsByProject[active.project], "Stopped.");
    }
    state.errors.chat = status === "failed" ? friendlyRunError(event.data?.reason || "Faraday could not finish.") : "";
    closeBuildRun();
    void loadSetup();
    void loadQuotas();
    void loadPreview(true);
  }
  render();
}

function startBuildPolling(active) {
  if (active.stopped || active.poll) return;
  const poll = async () => {
    active.poll = null;
    if (active.stopped || state.activeRun !== active) return;
    try {
      const payload = await api.get(`/workbench/runs/${encodeURIComponent(active.id)}`);
      for (const event of Array.isArray(payload.events) ? payload.events : []) {
        if (state.activeRun !== active) break;
        applyBuildEvent(active, event);
      }
      if (syncActiveRunState(active, payload)) return;
    } catch (error) {
      state.errors.chat = `Could not follow Faraday: ${requestError(error)}`;
      render();
    }
    if (!active.stopped && state.activeRun === active) active.poll = setTimeout(() => void poll(), BUILD_POLL_MS);
  };
  void poll();
}

function connectBuildStream(active) {
  if (active.stopped || state.activeRun !== active) return;
  if (!("EventSource" in globalThis)) {
    startBuildPolling(active);
    return;
  }
  try {
    active.stream = new EventSource(api.eventSource("/workbench/events", { run_id: active.id }));
  } catch {
    startBuildPolling(active);
    return;
  }
  for (const kind of BUILD_EVENT_KINDS) {
    active.stream.addEventListener(kind, (message) => {
      let event;
      try {
        event = JSON.parse(message.data);
      } catch {
        return;
      }
      applyBuildEvent(active, event);
    });
  }
  active.stream.onerror = () => {
    if (active.stopped || state.activeRun !== active) return;
    active.stream.close();
    active.stream = null;
    startBuildPolling(active);
  };
}

async function reattachProjectRun(path) {
  const project = String(path || "");
  if (!project) return;
  if (state.activeRun?.project === project) return;
  try {
    const payload = await api.get("/workbench/runs", { workspace: project, limit: 5 });
    if (state.route.project !== project || state.activeRun?.project === project) return;
    const runs = Array.isArray(payload?.runs) ? payload.runs : Array.isArray(payload?.recent_runs) ? payload.recent_runs : [];
    const picked = pickActiveRun(runs, project);
    if (!picked) return;
    let detail = { run: picked, events: [] };
    try {
      detail = await api.get(`/workbench/runs/${encodeURIComponent(picked.id)}`);
    } catch {
      detail = { run: picked, events: [] };
    }
    if (state.route.project !== project || state.activeRun?.project === project) return;
    const turn = turnFromRun(detail);
    const status = String(detail?.run?.status || picked.status || "").toLowerCase();
    const known = state.turnsByProject[project] || [];
    if (known.length && !isActiveRunStatus(status)) return;
    state.turnsByProject[project] = mergeReattachedTurn(known, turn);
    if (isActiveRunStatus(status)) {
      state.chatBusy = true;
      state.errors.chat = "";
      const active = {
        id: String(picked.id),
        project,
        seenEvents: new Set((Array.isArray(detail.events) ? detail.events : []).map((e) => String(e?.id ?? e?.seq ?? "")).filter(Boolean)),
        stream: null,
        poll: null,
        stopped: false,
      };
      state.activeRun = active;
      render();
      connectBuildStream(active);
      return;
    }
    state.chatBusy = false;
    state.errors.chat = status === "failed" ? terminalNote(status, detail?.run?.reason || picked.reason) : "";
    render();
  } catch {
    // Leave page usable.
  }
}

async function loadBuildRun(active) {
  try {
    const payload = await api.get(`/workbench/runs/${encodeURIComponent(active.id)}`);
    for (const event of Array.isArray(payload.events) ? payload.events : []) {
      if (state.activeRun !== active) break;
      applyBuildEvent(active, event);
    }
    if (syncActiveRunState(active, payload)) return;
  } catch (error) {
    state.errors.chat = `Could not read Faraday's work: ${requestError(error)}`;
    render();
  }
  connectBuildStream(active);
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    if (typeof globalThis.FileReader === "function") {
      const reader = new globalThis.FileReader();
      reader.onload = () => {
        const result = String(reader.result || "");
        const comma = result.indexOf(",");
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = () => reject(reader.error || new Error("Could not read the file."));
      reader.readAsDataURL(file);
      return;
    }
    if (typeof file?.arrayBuffer === "function") {
      file.arrayBuffer().then((buffer) => {
        let binary = "";
        const bytes = new Uint8Array(buffer);
        for (const byte of bytes) binary += String.fromCharCode(byte);
        resolve(globalThis.btoa ? globalThis.btoa(binary) : "");
      }).catch(reject);
      return;
    }
    reject(new Error("Could not read the file."));
  });
}

async function attachImageFiles(files) {
  let path = String(state.route.project || "");
  if (!files?.length) return;
  if (!path) {
    try {
      path = await createAndOpenProject("Workspace");
    } catch (error) {
      state.errors.chat = friendlyCreateError(error);
      render();
      return;
    }
  }
  for (const file of Array.from(files)) {
    const name = String(file?.name || "");
    if (!/\.(png|jpe?g|webp)$/i.test(name)) continue;
    try {
      const dataBase64 = await fileToBase64(file);
      const payload = await api.post("/workbench/projects/attach", {
        project: path,
        name,
        data_base64: dataBase64,
      });
      if (!payload?.path) continue;
      const images = state.attachedImagesByProject[path] || [];
      state.attachedImagesByProject[path] = [...images, { name, path: String(payload.path) }];
      render();
    } catch (error) {
      state.errors.chat = requestError(error);
      render();
    }
  }
}

function addContextItem(path, item) {
  const items = state.contextItemsByProject[path] || [];
  const id = globalThis.crypto?.randomUUID?.() || `context-${Date.now()}-${items.length}`;
  state.contextItemsByProject[path] = [...items, { ...item, id }];
}

async function attachContextFiles(files) {
  let path = String(state.route.project || "");
  if (!files?.length) return;
  if (!path) {
    try {
      path = await createAndOpenProject("Workspace");
    } catch (error) {
      state.errors.chat = friendlyCreateError(error);
      render();
      return;
    }
  }
  for (const file of Array.from(files)) {
    const name = String(file?.name || "");
    if (/\.(png|jpe?g|webp)$/i.test(name)) {
      await attachImageFiles([file]);
      continue;
    }
    try {
      const dataBase64 = await fileToBase64(file);
      const payload = await api.post("/workbench/projects/attach-file", {
        project: path,
        name,
        data_base64: dataBase64,
      });
      if (!payload?.path) throw new Error("The uploaded file path was missing.");
      addContextItem(path, { type: "file", path: String(payload.path) });
      state.errors.chat = "";
      render();
    } catch (error) {
      state.errors.chat = requestError(error);
      render();
    }
  }
}

async function refreshProjectFiles(path, query) {
  const request = ++state.contextFileRequest;
  try {
    const payload = await api.get("/workbench/projects/files", { project: path, q: query, limit: 50 });
    if (request !== state.contextFileRequest || path !== String(state.route.project || "")) return;
    state.contextPickerFilesByProject[path] = Array.isArray(payload.files)
      ? payload.files.filter((file) => typeof file === "string")
      : [];
    state.contextPickerSelected = 0;
    render();
  } catch (error) {
    if (request !== state.contextFileRequest) return;
    state.errors.chat = requestError(error);
    state.contextPickerFilesByProject[path] = [];
    render();
  }
}

function openProjectFilePicker(query = "", mentionStart = null, mentionQuery = "") {
  const path = String(state.route.project || "");
  if (!path) return;
  state.contextMenuOpen = false;
  state.contextEntryMode = "";
  state.contextPickerOpen = mentionStart === null;
  state.contextPickerQuery = query;
  state.contextMentionStart = mentionStart;
  state.contextMentionQuery = mentionQuery;
  state.contextPickerSelected = 0;
  state.contextPickerFilesByProject[path] = [];
  render();
  void refreshProjectFiles(path, query);
}

function closeProjectFilePicker() {
  state.contextPickerOpen = false;
  state.contextMentionStart = null;
  state.contextMentionQuery = "";
  render();
}

function selectProjectFile(file) {
  const path = String(state.route.project || "");
  if (!path || !file) return;
  const start = state.contextMentionStart;
  if (Number.isInteger(start)) {
    const input = root.querySelector("#build-prompt");
    if (input) {
      const end = start + 1 + state.contextMentionQuery.length;
      const value = `${input.value.slice(0, start)}${file}${input.value.slice(end)}`;
      const caret = start + file.length;
      input.value = value;
      input.setSelectionRange(caret, caret);
      setDraft(value, path);
    }
  }
  addContextItem(path, { type: "project", path: file });
  closeProjectFilePicker();
}

async function sendBuildMessage(worktree = "") {
  let path = String(state.route.project || "");
  const rawDraft = currentDraft(path).trim();
  const attachments = state.attachedImagesByProject[path] || [];
  const contextItems = state.contextItemsByProject[path] || [];
  const attachmentLines = attachments.map((item) => `[Attached image: ${item.path} — inspect with fs_view_image]`);
  const prompt = [rawDraft, ...attachmentLines, ...contextPromptLines(contextItems)].filter(Boolean).join("\n");
  if (!prompt) {
    state.errors.chat = "Write a message first.";
    render();
    return;
  }
  if (!path) {
    try {
      state.creating = true;
      render();
      const nameSeed = rawDraft || contextPromptLines(contextItems)[0] || "";
      path = await createAndOpenProject(suggestProjectName(nameSeed));
      setDraft(rawDraft, path);
      state.landingDraft = "";
      if (attachments.length) {
        state.attachedImagesByProject[path] = [...attachments];
        delete state.attachedImagesByProject[""];
      }
      if (contextItems.length) {
        state.contextItemsByProject[path] = [...contextItems];
        delete state.contextItemsByProject[""];
      }
    } catch (error) {
      state.errors.chat = friendlyCreateError(error);
      render();
      return;
    } finally {
      state.creating = false;
    }
  }
  if (state.chatBusy) {
    await talkToRun(path, prompt, rawDraft);
    return;
  }
  const turns = state.turnsByProject[path] || [];
  const previousSession = [...turns].reverse().find((item) => item?.sessionId)?.sessionId || "";
  setDraft("", path);
  state.chatBusy = true;
  state.errors.chat = "";
  state.treeChoice = null;
  state.activeCopy = null;
  render();
  try {
    const payload = await api.post(
      "/workbench/runs",
      buildRunRequest({
        prompt,
        workspace: path,
        sessionId: previousSession,
        route: selectedRoute(path),
        worktree,
        until: state.untilByProject[path] || "",
        planFirst: state.planFirstByProject[path] === true,
        approvedPlan: state.planBuildByProject[path] || null,
        model: state.modelByProject[path] || "",
        providers: state.providersByProject[path] || [],
      }),
      { timeoutMs: 150000 },
    );
    const runId = String(payload.run_id || "");
    if (!runId) throw new Error("Faraday could not start the work.");
    state.attachedImagesByProject[path] = [];
    state.contextItemsByProject[path] = [];
    state.untilByProject[path] = "";
    state.untilOpen = false;
    delete state.planBuildByProject[path];
    state.turnsByProject[path] = [
      ...turns,
      {
        id: runId,
        runId,
        prompt,
        status: "queued",
        text: "",
        steps: [],
        files: [],
        approvals: [],
        sessionId: String(payload.session_id || previousSession || ""),
        extend: payload.extend && Number(payload.extend.minutes) > 0 ? { minutes: Number(payload.extend.minutes) } : null,
      },
    ];
    if (state.route.project !== path) {
      state.chatBusy = false;
      render();
      return;
    }
    const active = { id: runId, project: path, seenEvents: new Set(), stream: null, poll: null, stopped: false };
    state.activeRun = active;
    render();
    await loadBuildRun(active);
  } catch (error) {
    state.chatBusy = false;
    setDraft(rawDraft, path);
    if (error?.code === "worktree_choice") state.treeChoice = { project: path, message: requestError(error) };
    else state.errors.chat = friendlyRunError(error);
    render();
  }
}

async function extendAndRetry(runId) {
  const path = String(state.route.project || "");
  const turns = state.turnsByProject[path] || [];
  const failed = turns.find((item) => item?.runId === runId && item.extend);
  if (state.chatBusy || state.extending) return;
  state.extending = true;
  try {
    await api.post("/gpu/extend", {});
    void loadStatus();
    void loadQuotas();
  } catch (error) {
    state.extending = false;
    state.errors.chat = friendlyRunError(error);
    render();
    return;
  }
  state.extending = false;
  if (failed) {
    state.turnsByProject[path] = (state.turnsByProject[path] || []).map((item) => (item === failed ? { ...item, extend: null } : item));
    setDraft(failed.prompt, path);
    await sendBuildMessage();
  } else {
    render();
  }
}

async function talkToRun(path, text, draft = text) {
  const active = state.activeRun;
  if (!active || active.project !== path || !text) return;
  const question = pendingQuestion(state.turnsByProject[path] || []);
  const run = `/workbench/runs/${encodeURIComponent(active.id)}`;
  setDraft("", path);
  state.errors.chat = "";
  render();
  try {
    if (question) await api.post(`${run}/approvals/${encodeURIComponent(question.id)}`, { answer: text });
    else await api.post(`${run}/steer`, { text });
    state.contextItemsByProject[path] = [];
    state.attachedImagesByProject[path] = [];
    render();
  } catch (error) {
    setDraft(draft, path);
    state.errors.chat = `Could not send: ${requestError(error)}`;
    render();
  }
}

function addContextEntry() {
  const path = String(state.route.project || "");
  const value = state.contextEntryValue.trim();
  if (state.contextEntryMode === "link") {
    let url;
    try {
      url = new URL(value);
    } catch {
      state.errors.chat = "Enter a valid http or https link.";
      render();
      return;
    }
    if (!["http:", "https:"].includes(url.protocol)) {
      state.errors.chat = "Only http and https links can be added.";
      render();
      return;
    }
    addContextItem(path, { type: "link", url: value });
  } else if (state.contextEntryMode === "note" && value) {
    addContextItem(path, { type: "note", text: value });
  }
  state.contextEntryMode = "";
  state.contextEntryValue = "";
  state.errors.chat = "";
  render();
}

function settleQuestion(runId, approvalId, body) {
  return pressOnce(`answer:${approvalId}`, () => settleQuestionNow(runId, approvalId, body));
}

async function settleQuestionNow(runId, approvalId, body) {
  if (!runId || !approvalId) return;
  try {
    await api.post(`/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`, body);
    state.errors.chat = "";
  } catch (error) {
    state.errors.chat = `Could not answer: ${requestError(error)}`;
  }
  render();
}

const MODEL_PREFS_KEY = "faraday.workbench.models.v1";

function loadModelPrefs() {
  try {
    const saved = JSON.parse(localStorage.getItem(MODEL_PREFS_KEY) || "{}");
    if (saved && typeof saved === "object") {
      if (saved.models && typeof saved.models === "object") state.modelByProject = saved.models;
      if (saved.providers && typeof saved.providers === "object") state.providersByProject = saved.providers;
    }
  } catch {
    // A broken preference is no reason not to start; Auto still works.
  }
}

function saveModelPrefs() {
  try {
    localStorage.setItem(
      MODEL_PREFS_KEY,
      JSON.stringify({ models: state.modelByProject, providers: state.providersByProject })
    );
  } catch {
    // Storage may be full or refused; the choice still applies to this page.
  }
}

async function loadModels() {
  if (state.modelsLoading) return;
  state.modelsLoading = true;
  try {
    const payload = await api.get("/workbench/models");
    state.modelCatalogue = Array.isArray(payload?.providers) ? payload.providers : [];
    state.modelsError = "";
  } catch (error) {
    // The picker can live without its list (Auto still works), so this is not a red error.
    state.modelsError = "Faraday could not list the models right now. Auto still works.";
    globalThis.console?.warn?.("models:", requestError(error));
  } finally {
    state.modelsLoading = false;
    render();
  }
}

async function loadDevices() {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  render();
  try {
    state.devices = await api.get("/workbench/devices");
  } catch (error) {
    state.devicesError = `Could not read devices: ${requestError(error)}`;
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function startDevices(scope) {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  render();
  try {
    state.devices = await api.post("/workbench/devices/start", { scope }, { timeoutMs: 20000 });
    state.deviceJoin = null;
    state.devicesNotice =
      scope === "local"
        ? "Open for this computer only."
        : "Faraday is open for devices on your network.";
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function stopDevices() {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  render();
  try {
    state.devices = await api.post("/workbench/devices/stop", {}, { timeoutMs: 20000 });
    state.devicesNotice = "Closed to devices.";
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function pairDevice(name) {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  render();
  try {
    const payload = await api.post("/workbench/devices/pair", { name }, { timeoutMs: 30000 });
    state.deviceJoin = payload;
    state.devicesNotice = `Join code ready for ${payload.name}.`;
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function forgetDevice(name) {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  render();
  try {
    state.devices = await api.post("/workbench/devices/forget", { name }, { timeoutMs: 20000 });
    if (state.deviceJoin?.name === name) state.deviceJoin = null;
    state.devicesNotice = `Removed ${name}. It needs a new join code to come back.`;
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function pingDevice(name) {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  state.devicesNotice = "Checking the connection…";
  render();
  try {
    const payload = await api.post("/workbench/devices/ping", { name }, { timeoutMs: 20000 });
    const answer = payload?.answer || {};
    state.devicesNotice = `${answer.hostname || answer.name || name} answered${answer.platform ? ` (running ${answer.platform})` : ""}.`;
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function loadDeviceSites(name) {
  state.deviceSites = { ...state.deviceSites, [name]: { loading: true, device: name } };
  render();
  try {
    const payload = await api.post("/workbench/devices/sites", { name }, { timeoutMs: 20000 });
    state.deviceSites = {
      ...state.deviceSites,
      [name]: { sites: Array.isArray(payload.sites) ? payload.sites : [], device: name },
    };
  } catch (error) {
    state.deviceSites = { ...state.deviceSites, [name]: { error: requestError(error), device: name } };
  } finally {
    render();
  }
}

async function stopDeviceSite(name, site) {
  state.deviceSites = { ...state.deviceSites, [name]: { loading: true, device: name } };
  render();
  try {
    await api.post("/workbench/devices/stop-site", { name, site }, { timeoutMs: 20000 });
    state.devicesNotice = `Stopped ${site} on ${name}.`;
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    void loadDeviceSites(name);
  }
}

async function publishDevice(form) {
  if (state.devicesBusy) return;
  state.devicesBusy = true;
  state.devicesError = "";
  state.devicesNotice = "Publishing the website…";
  render();
  try {
    const payload = await api.post("/workbench/devices/publish", form, { timeoutMs: 200000 });
    state.devicesNotice = `Published ${payload.site} at ${payload.url}`;
    const view = { ...state.deviceSites };
    delete view[payload.device];
    state.deviceSites = view;
    void loadDeviceSites(payload.device);
  } catch (error) {
    state.devicesError = requestError(error);
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function fetchRoster() {
  const payload = await api.get("/workbench/customization/roster");
  if (!Array.isArray(payload?.agents)) {
    throw new Error("the team list could not be read");
  }
  state.roster = { ...payload, raw: String(payload.raw || "") };
}

async function loadRoster() {
  if (state.rosterBusy) return;
  state.rosterBusy = true;
  state.rosterError = "";
  render();
  try {
    await fetchRoster();
  } catch (error) {
    state.rosterError = `The team list could not be read: ${requestError(error)}`;
  } finally {
    state.rosterBusy = false;
    render();
  }
}

function teamDraft() {
  const roster = state.roster && typeof state.roster === "object" ? state.roster : null;
  if (!roster) return null;
  const choices = [...root.querySelectorAll("[data-roster-model]")].map((select) => ({
    agent: String(select.dataset.agent || ""),
    model: String(select.value || ""),
  }));
  return draftWithAgentModels(roster.raw, roster.agents, choices);
}

async function previewTeam() {
  if (state.rosterBusy) return;
  const draft = teamDraft();
  state.rosterNotice = "";
  state.rosterPreview = null;
  if (!draft) {
    state.rosterNotice = "Pick a different model for at least one position first.";
    render();
    return;
  }
  state.rosterBusy = true;
  state.rosterError = "";
  render();
  try {
    const payload = await api.post("/workbench/customization/roster/preview", { draft });
    state.rosterPreview = payload && typeof payload === "object" ? payload : null;
  } catch (error) {
    state.rosterError = `That change could not be checked: ${requestError(error)}`;
  } finally {
    state.rosterBusy = false;
    render();
  }
}

async function applyTeam() {
  const preview = state.rosterPreview;
  if (!preview || !preview.preview_id) return;
  if (state.rosterBusy) return;
  if (typeof globalThis.confirm === "function") {
    const answer = globalThis.confirm(
      "Apply these team changes? Every project without a pinned model will use the new defaults.",
    );
    if (!answer) return;
  }
  state.rosterBusy = true;
  state.rosterError = "";
  state.rosterNotice = "";
  render();
  try {
    await api.post("/workbench/customization/roster/apply", {
      preview_id: preview.preview_id,
      confirm: preview.confirm || "APPLY ROSTER",
    });
    state.rosterPreview = null;
    state.rosterNotice = "Team updated. New turns use the new models.";
    await fetchRoster();
  } catch (error) {
    state.rosterError = `That change was not applied: ${requestError(error)}`;
  } finally {
    state.rosterBusy = false;
    render();
  }
}

function discardTeamPreview() {
  state.rosterPreview = null;
  state.rosterError = "";
  render();
}

function chosenProviderOf(path) {
  const chosen = String(state.modelByProject[path] || "");
  if (!chosen) return "";
  const entry = state.modelCatalogue
    .flatMap((provider) => (Array.isArray(provider.models) ? provider.models : []))
    .find((model) => String(model.id) === chosen);
  return entry ? String(entry.provider) : chosen.split(":")[0];
}

// The owner approved a plan's list: build it, carrying only the ticked items.
async function buildFromPlan(runId) {
  const path = String(state.route.project || "");
  if (!path || !runId || state.chatBusy) return;
  const turns = state.turnsByProject[path] || [];
  const turn = turns.find((item) => String(item.runId || item.id || "") === runId);
  const planned = Array.isArray(turn?.planned) ? turn.planned : [];
  const card = root.querySelector(`[data-plan-run="${globalThis.CSS?.escape ? globalThis.CSS.escape(runId) : runId}"]`);
  const ticked = new Set(
    [...(card?.querySelectorAll("input[data-plan-item]") || [])]
      .filter((input) => input.checked)
      .map((input) => Number(input.dataset.planItem)),
  );
  const items = planned.filter((_item, index) => ticked.has(index));
  state.planBuildByProject[path] = { run_id: runId, items };
  state.turnsByProject[path] = turns.map((item) =>
    String(item.runId || item.id || "") === runId ? { ...item, planBuilt: true } : item,
  );
  setDraft("Carry out the plan you just made.", path);
  await sendBuildMessage();
  if (state.planBuildByProject[path]) {
    // The build did not start: put the list back so the owner can try again.
    delete state.planBuildByProject[path];
    state.turnsByProject[path] = (state.turnsByProject[path] || []).map((item) =>
      String(item.runId || item.id || "") === runId ? { ...item, planBuilt: false } : item,
    );
    render();
  }
}

function decideBuildApproval(runId, approvalId, approved) {
  return pressOnce(`answer:${approvalId}`, () => decideBuildApprovalNow(runId, approvalId, approved));
}

async function decideBuildApprovalNow(runId, approvalId, approved) {
  if (!runId || !approvalId) return;
  try {
    await api.post(
      `/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`,
      { approved },
    );
    const path = state.activeRun?.project || state.route.project;
    state.turnsByProject[path] = (state.turnsByProject[path] || []).map((item) => ({
      ...item,
      approvals: mergeApproval(item.approvals || [], {
        approval_id: approvalId,
        run_id: runId,
        status: approved ? "approved" : "denied",
      }),
    }));
    state.errors.chat = "";
  } catch (error) {
    state.errors.chat = `Could not answer: ${requestError(error)}`;
  }
  render();
}

function stopBuildRun() {
  return pressOnce(`stop:${state.activeRun?.id || ""}`, () => stopBuildRunNow());
}

async function stopBuildRunNow() {
  const active = state.activeRun;
  if (!active) return;
  state.chatBusy = true;
  try {
    await api.post(`/workbench/runs/${encodeURIComponent(active.id)}/cancel`, {});
    applyBuildEvent(active, {
      id: `local-cancel-${Date.now()}`,
      kind: "run.cancelled",
      run_id: active.id,
      data: { status: "cancelled", reason: "Stopped." },
    });
  } catch (error) {
    state.errors.chat = `Could not stop: ${requestError(error)}`;
    render();
  }
}

async function inspectDiff(project, file, run) {
  const mine = diffTurn.begin();
  let found = null;
  let failed = "";
  try {
    const payload = await api.get("/workbench/diff", { project, file, run });
    found = { file: String(payload.file || file), diff: String(payload.diff || "") };
  } catch (error) {
    failed = requestError(error);
  }
  if (!mine() || project !== String(state.route.project || "")) return;
  if (found) {
    state.activeDiff = found;
    state.sideTab = "changes";
    state.drawerOpen = true;
  } else {
    state.errors.chat = failed;
  }
  render();
}

async function touchProject(path) {
  const mine = touchTurn.begin();
  try {
    const payload = await api.post("/workbench/projects/touch", { path });
    if (!mine()) return;
    if (Array.isArray(payload.projects)) state.projects = payload.projects;
    clearActionErrors();
  } catch (error) {
    if (!mine()) return;
    state.errors.touch = `Could not open project: ${requestError(error)}`;
  }
  render();
}

function focusNewProject() {
  state.activeModal = "import";
  state.pendingFocusNewProject = true;
  render();
}

async function findProjects() {
  if (state.finding) return;
  state.finding = true;
  state.found = [];
  state.findNote = "";
  state.errors.find = "";
  render();
  try {
    const payload = await api.get("/workbench/projects/discover");
    if (!Array.isArray(payload.found)) throw new Error("The project search response was invalid.");
    state.found = payload.found;
    state.findNote = payload.found.length ? "" : "No projects found yet.";
    clearActionErrors();
  } catch {
    state.found = [];
    state.findNote = "";
    state.errors.find = "Could not look for projects.";
  } finally {
    state.finding = false;
    render();
  }
}

function addFoundProject(path) {
  return pressOnce(`found:${path}`, () => addFoundProjectNow(path));
}

async function addFoundProjectNow(path) {
  if (!path) return;
  state.errors.found = "";
  try {
    const payload = await api.post("/workbench/projects/add-found", { path });
    if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
    state.projects = payload.projects;
    state.found = state.found.filter((item) => String(item?.path ?? "") !== path);
    state.findNote = state.found.length ? state.findNote : "No projects found yet.";
    state.activeModal = "";
    state.onboardingDone = true;
    saveUiPrefs(state);
    closeBuildRunForProject(path);
    state.route = { tab: "build", project: path };
    state.lastProject = path;
    clearActionErrors();
    void loadSetup();
    render();
    const changed = navigate(state.route);
    void touchProject(path);
    void loadPreview(true);
    if (!changed) void reattachProjectRun(path);
    return;
  } catch {
    state.errors.found = "That project could not be added.";
  }
  render();
}

async function startGuidedGoal(goalId) {
  const goal = GUIDED_GOALS.find((g) => g.id === goalId);
  if (!goal) return;
  state.activeModal = "";
  state.onboardingDone = true;
  saveUiPrefs(state);
  try {
    const label = goal.id === "personal-site" ? "My Website" : goal.id === "simple-app" ? "My Web App" : "Workspace";
    const path = await createAndOpenProject(label, goal.template);
    if (goal.prompt) {
      setDraft(goal.prompt, path);
      render();
      await sendBuildMessage();
    } else {
      render();
      root?.querySelector("#build-prompt")?.focus();
    }
  } catch (error) {
    state.errors.chat = friendlyCreateError(error);
    render();
  }
}

async function saveRemotePref(patch) {
  try {
    await api.put("/workbench/preferences", patch);
    await loadPreferences();
  } catch (error) {
    state.errors.chat = requestError(error);
    render();
  }
}

root?.addEventListener("input", (event) => {
  const input = event.target;
  if (input?.id === "dash-settings-confirm" && state.dashboardData) {
    state.dashboardData.settingsConfirm = String(input.value || "");
    return;
  }
  if (input?.id === "fa-market-search") {
    state.marketQuery = input.value;
    state.marketLimit = 50;
    render();
    return;
  }
  if (input?.name === "path" && input.form?.dataset.action === "add-project") {
    state.addPath = input.value;
  }
  if (input?.name === "name" && input.form?.dataset.action === "create-project") {
    state.newName = input.value;
  }
  if (input?.name === "until" && input.form?.dataset.action === "build-send") {
    state.untilByProject[String(state.route.project || "")] = input.value;
  }
  if (input?.name === "prompt" && input.form?.dataset.action === "build-send") {
    setDraft(input.value);
    const path = String(state.route.project || "");
    const before = input.value.slice(0, input.selectionStart);
    const mention = mentionAt(before);
    if (mention && path) {
      const { start, query } = mention;
      if (state.contextMentionStart !== start || state.contextMentionQuery !== query) {
        state.contextMentionStart = start;
        state.contextMentionQuery = query;
        state.contextPickerOpen = false;
        state.contextPickerQuery = query;
        state.contextPickerSelected = 0;
        state.contextPickerFilesByProject[path] = [];
        render();
        void refreshProjectFiles(path, query);
      }
    } else if (Number.isInteger(state.contextMentionStart)) {
      state.contextMentionStart = null;
      state.contextMentionQuery = "";
      render();
    }
  }
  if (input?.id === "context-entry-value") {
    state.contextEntryValue = input.value;
  }
  if (input?.id === "context-file-search") {
    state.contextPickerQuery = input.value;
    state.contextPickerSelected = 0;
    const path = String(state.route.project || "");
    state.contextPickerFilesByProject[path] = [];
    render();
    void refreshProjectFiles(path, input.value);
  }
});

root?.addEventListener("change", (event) => {
  const target = event.target;
  if (target?.dataset?.action === "pick-model") {
    const path = String(state.route.project || "");
    if (path) {
      state.modelByProject[path] = String(target.value || "");
      saveModelPrefs();
    }
    render();
    return;
  }
  if (target?.id === "fa-market-source") {
    state.marketSource = target.value || "all";
    state.marketLimit = 50;
    render();
    return;
  }
  if (target?.id === "fa-market-tool") {
    state.marketTool = target.value || "all";
    state.marketLimit = 50;
    render();
    return;
  }
  if (target?.matches?.("[data-market-send-along]")) {
    void changeMarketSendAlong(target);
    return;
  }
  if (target?.dataset?.action === "wizard-toggle-memory-sync") {
    state.memorySync = Boolean(target.checked);
    saveUiPrefs(state);
    return;
  }
  if (target?.dataset?.action === "attach-file") {
    void attachImageFiles(target.files);
    target.value = "";
    state.contextMenuOpen = false;
    return;
  }
  if (target?.dataset?.action === "context-file") {
    void attachContextFiles(target.files);
    target.value = "";
    state.contextMenuOpen = false;
    render();
    return;
  }
  const path = String(state.route.project || "");
  const project = state.projects.find((item) => item?.path === path);
  if (target?.name !== "route" || !path || project?.private === true) return;
  const choice = String(target.value || "");
  if (!["auto", "deep", "fast", "private"].includes(choice)) return;
  state.routeChoicesByProject[path] = choice;
  saveRouteChoice(path, choice);
});

root?.addEventListener("keydown", (event) => {
  const input = event.target;
  if (event.key === "Escape" && state.modelBoxOpen && !state.activeModal) {
    state.modelBoxOpen = false;
    render();
    return;
  }
  if (event.key === "Escape" && state.activeModal) {
    state.activeModal = "";
    render();
    return;
  }
  if (input?.id === "context-entry-value" && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    addContextEntry();
    return;
  }
  if (
    (input?.id === "build-prompt" || input?.id === "context-file-search")
    && (state.contextPickerOpen || Number.isInteger(state.contextMentionStart))
  ) {
    const path = String(state.route.project || "");
    const files = state.contextPickerFilesByProject[path] || [];
    const result = projectFilePickerKey(event.key, state.contextPickerSelected, files.length);
    if (result.handled) {
      event.preventDefault();
      if (result.action === "move") {
        state.contextPickerSelected = result.selectedIndex;
        render();
      } else if (result.action === "select") {
        selectProjectFile(files[result.selectedIndex]);
      } else if (result.action === "close") {
        closeProjectFilePicker();
      }
      return;
    }
  }
  if (input?.id === "build-prompt" && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    input.form?.requestSubmit?.();
  }
});

root?.addEventListener("paste", (event) => {
  const target = event.target;
  if (target?.id !== "build-prompt") return;
  const items = event.clipboardData?.items ? Array.from(event.clipboardData.items) : [];
  const files = items
    .filter((item) => item?.kind === "file" && /^image\/(png|jpeg|webp)$/i.test(item.type))
    .map((item) => item.getAsFile?.())
    .filter(Boolean);
  if (files.length) {
    event.preventDefault();
    void attachImageFiles(files);
  }
});

root?.addEventListener("dragover", (event) => {
  if (!event.target?.closest?.(".fa-app-composer") || !Array.from(event.dataTransfer?.types || []).includes("Files")) return;
  event.preventDefault();
});

root?.addEventListener("drop", (event) => {
  if (!event.target?.closest?.(".fa-app-composer")) return;
  const files = event.dataTransfer?.files;
  if (!files?.length) return;
  event.preventDefault();
  void attachContextFiles(files);
});

root?.addEventListener("submit", async (event) => {
  const form = event.target;
  if (form?.dataset.action === "build-send") {
    event.preventDefault();
    await sendBuildMessage();
    return;
  }
  if (form?.dataset.action === "add-project") {
    event.preventDefault();
    if (state.addingProject) return;
    const input = form.elements.namedItem("path");
    const path = String(input?.value ?? "");
    if (!path.trim()) return;
    state.addPath = path;
    state.addingProject = true;
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      const payload = await api.post("/workbench/projects", { path });
      if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
      state.projects = payload.projects;
      state.addPath = "";
      state.activeModal = "";
      clearActionErrors();
      void loadSetup();
    } catch (error) {
      state.errors.add = requestError(error);
    } finally {
      state.addingProject = false;
      render();
    }
    return;
  }
  if (form?.dataset.action === "dash-save-settings") {
    event.preventDefault();
    if (!state.dashboardData || state.dashboardData.settingsBusy) return;
    const patch = {};
    for (const el of form.querySelectorAll("[data-dash-setting]")) {
      const path = el.dataset.dashSetting;
      const kind = el.dataset.dashKind;
      if (!path) continue;
      const now = kind === "boolean" ? String(Boolean(el.checked)) : String(el.value ?? "");
      if (now === String(el.dataset.dashWas ?? "")) continue;
      if (kind === "boolean") patch[path] = Boolean(el.checked);
      else if (kind === "integer") {
        const n = Number.parseInt(el.value, 10);
        if (Number.isFinite(n)) patch[path] = n;
      } else if (kind === "number") {
        const n = Number.parseFloat(el.value);
        if (Number.isFinite(n)) patch[path] = n;
      } else patch[path] = String(el.value ?? "");
    }
    if (!Object.keys(patch).length) {
      state.dashboardData.settingsNotice = "Nothing was changed.";
      render();
      return;
    }
    state.dashboardData.settingsBusy = true;
    state.dashboardData.settingsError = "";
    state.dashboardData.settingsNotice = "";
    render();
    try {
      state.dashboardData.settingsConfirm = "";
      state.dashboardData.settingsPreview = await api.post("/workbench/settings/preview", { patch }, { timeoutMs: 30000 });
    } catch (error) {
      state.dashboardData.settingsError = requestError(error);
    } finally {
      if (state.dashboardData) state.dashboardData.settingsBusy = false;
      render();
    }
    return;
  }
  if (form?.dataset.action !== "create-project") return;
  event.preventDefault();
  if (state.creating) return;
  const input = form.elements.namedItem("name");
  const name = String(input?.value ?? "");
  if (!name.trim()) return;
  state.newName = name;
  state.creating = true;
  state.errors.create = "";
  render();
  try {
    await createAndOpenProject(name, state.newTemplate);
    state.newName = "";
    state.newTemplate = "";
    state.activeModal = "";
  } catch (error) {
    state.errors.create = friendlyCreateError(error);
  } finally {
    state.creating = false;
    render();
  }
});

root?.addEventListener("click", (event) => {
  const target = event.target?.closest?.('[data-action="remove-project"], [data-action="find-projects"], [data-action="add-found"], [data-action="focus-new-project"], [data-action="build-approve"], [data-action="toggle-plan-first"], [data-action="plan-build"], [data-action="model-box"], [data-action="toggle-provider"], [data-action="build-answer"], [data-action="build-skip"], [data-action="build-stop"], [data-action="build-extend"], [data-action="copy-code"], [data-action="revert-turn"], [data-action="copy-open"], [data-action="review-open"], [data-action="review-close"], [data-action="copy-bring"], [data-action="copy-drop"], [data-action="copy-close"], [data-action="tree-choice"], [data-action="side-tab"], [data-action="set-viewport"], [data-action="pick-template"], [data-action="refresh-preview"], [data-action="fix-preview-error"], [data-action="set-experience"], [data-action="inspect-diff"], [data-action="close-diff"], [data-action="attach-image"], [data-action="remove-attachment"], [data-action="add-context"], [data-action="context-upload"], [data-action="context-pick"], [data-action="context-link"], [data-action="context-note"], [data-action="context-entry-add"], [data-action="context-entry-cancel"], [data-action="context-file-pick"], [data-action="remove-context-item"], [data-action="starter-prompt"], [data-action="dash-apply-settings"], [data-action="dash-cancel-settings"], [data-action="go-home"], [data-action="toggle-sidebar"], [data-action="open-import-modal"], [data-action="open-connections"], [data-action="open-dashboard"], [data-action="dashboard-section"], [data-action="dashboard-refresh"], [data-action="open-automations"], [data-action="app-automation-run"], [data-action="app-automation-history"], [data-action="app-automation-close-history"], [data-action="app-automation-refresh"], [data-action="close-connections"], [data-action="connections-tab"], [data-action="devices-start"], [data-action="devices-stop"], [data-action="devices-pair"], [data-action="devices-forget"], [data-action="devices-ping"], [data-action="devices-sites"], [data-action="devices-stop-site"], [data-action="devices-publish"], [data-action="team-reload"], [data-action="team-preview"], [data-action="team-apply"], [data-action="team-discard"], [data-action="toggle-dev-tools"], [data-action="sync-memory-export"], [data-action="open-addon-tab"], [data-action="signin-open"], [data-action="signin-pick"], [data-action="signin-back"], [data-action="signin-next"], [data-action="signin-terminal"], [data-action="signin-check"], [data-action="signin-refresh"], [data-action="open-usage"], [data-action="open-settings"], [data-action="settings-tab"], [data-action="close-modal"], [data-action="toggle-drawer"], [data-action="close-drawer"], [data-action="pick-theme"], [data-action="pick-wallpaper"], [data-action="toggle-reduced-motion"], [data-action="toggle-show-tech"], [data-action="toggle-tutor"], [data-action="pick-tutor-mascot"], [data-action="reset-tutor-tips"], [data-action="wizard-skip"], [data-action="wizard-next"], [data-action="wizard-prev"], [data-action="wizard-finish"], [data-action="wizard-reopen"], [data-action="wizard-tutor-toggle"], [data-action="wizard-pick-mascot"], [data-action="wizard-open-connections"], [data-action="wizard-start-goal"], [data-tab], [data-project-path], [data-market-action], [data-market-refresh], [data-market-more]');
  if (!target || !root.contains(target)) return;

  if (target.hasAttribute("data-market-refresh")) {
    state.marketLimit = 50;
    void loadMarket(true);
    return;
  }
  if (target.hasAttribute("data-market-more")) {
    state.marketLimit += 50;
    render();
    return;
  }
  if (target.dataset.marketAction) {
    void marketAction(target);
    return;
  }
  if (target.dataset.action === "go-home") {
    state.activeModal = "";
    state.errors.chat = "";
    closeBuildRunForProject("");
    navigate({ tab: "build", project: "" });
    return;
  }
  if (target.dataset.action === "toggle-sidebar") {
    state.sidebarOpen = !state.sidebarOpen;
    saveUiPrefs(state);
    render();
    return;
  }
  if (target.dataset.action === "open-import-modal") {
    state.activeModal = "import";
    render();
    return;
  }
  if (target.dataset.action === "open-automations") {
    state.automationsNotice = "";
    openDashboard("automations");
    return;
  }
  if (target.dataset.action === "app-automation-run") {
    void runAppAutomation(target.dataset.name || "");
    return;
  }
  if (target.dataset.action === "app-automation-history") {
    const name = target.dataset.name || "";
    if (state.automationsHistory?.name === name) {
      state.automationsHistory = null;
      render();
    } else {
      void openAppAutomationHistory(name);
    }
    return;
  }
  if (target.dataset.action === "app-automation-close-history") {
    state.automationsHistory = null;
    render();
    return;
  }
  if (target.dataset.action === "app-automation-refresh") {
    void loadAutomations();
    return;
  }
  if (target.dataset.action === "open-dashboard") {
    openDashboard("overview");
    return;
  }
  if (target.dataset.action === "dashboard-section") {
    openDashboard(target.dataset.section || "overview");
    return;
  }
  if (target.dataset.action === "dashboard-refresh") {
    loadDashboardSection(state.route.section || "overview");
    return;
  }
  if (target.dataset.action === "open-connections") {
    state.activeModal = "";
    showTutorTip("first_connection");
    void loadAddonsSummary();
    navigate({ tab: "connections", project: "" });
    return;
  }
  if (target.dataset.action === "close-connections") {
    navigate({ tab: "build", project: state.lastProject });
    return;
  }
  if (target.dataset.action === "connections-tab") {
    state.connectionsTab = target.dataset.connectionsTab || "assistants";
    if (state.connectionsTab === "developer") void loadMarket();
    if (state.connectionsTab === "devices") void loadDevices();
    render();
    return;
  }
  if (target.dataset.action === "devices-start") {
    void startDevices(target.dataset.scope === "local" ? "local" : "network");
    return;
  }
  if (target.dataset.action === "devices-stop") {
    void stopDevices();
    return;
  }
  if (target.dataset.action === "devices-pair") {
    const field = root.querySelector("[data-device-name]");
    const name = String(field?.value || "").trim();
    if (!name) {
      state.devicesError = "Give the other computer a name first, such as “mac”.";
      render();
      root.querySelector("[data-device-name]")?.focus?.();
      return;
    }
    void pairDevice(name);
    return;
  }
  if (target.dataset.action === "devices-forget") {
    const name = String(target.dataset.device || "");
    if (!name) return;
    const label = state.devices?.devices?.find?.((item) => item.id === name)?.label || name;
    if (!globalThis.confirm?.(`Forget “${label}”? It will need a new join code to come back.`)) return;
    void forgetDevice(name);
    return;
  }
  if (target.dataset.action === "devices-ping") {
    const name = String(target.dataset.device || "");
    if (name) void pingDevice(name);
    return;
  }
  if (target.dataset.action === "devices-sites") {
    const name = String(target.dataset.device || "");
    if (name) void loadDeviceSites(name);
    return;
  }
  if (target.dataset.action === "devices-stop-site") {
    const name = String(target.dataset.device || "");
    const site = String(target.dataset.site || "");
    if (name && site) void stopDeviceSite(name, site);
    return;
  }
  if (target.dataset.action === "devices-publish") {
    const project = String(root.querySelector("[data-device-project]")?.value || "");
    const device = String(root.querySelector("[data-device-target]")?.value || "");
    const site = String(root.querySelector("[data-device-site]")?.value || "").trim();
    const isPublic = Boolean(root.querySelector("[data-device-public]")?.checked);
    if (!project || !device) {
      state.devicesError = "Choose a project and a device first.";
      render();
      return;
    }
    void publishDevice({ project, device, site, public: isPublic });
    return;
  }
  if (target.dataset.action === "toggle-dev-tools") {
    state.showDevTools = !state.showDevTools;
    if (!state.showDevTools && state.connectionsTab === "developer") state.connectionsTab = "assistants";
    render();
    return;
  }
  if (target.dataset.action === "sync-memory-export") {
    state.memorySync = true;
    // Writing into another assistant's instruction files is the owner's own step in a terminal.
    state.memorySyncNotice = "Run `faraday memory --export claude-home` in a terminal to share with Claude, or `--export codex-home` for Codex. Add `--dry-run` first to see what would change.";
    saveUiPrefs(state);
    render();
    return;
  }
  if (target.dataset.action === "signin-open") {
    const id = target.dataset.assistant || "";
    state.signin = { step: id ? 2 : 1, id, opened: null, result: null, busy: false, error: "" };
    state.activeModal = "signin";
    void loadSetup();
    render();
    return;
  }
  if (target.dataset.action === "signin-pick") {
    state.signin = { ...(state.signin || {}), step: 2, id: target.dataset.assistant || "", opened: null, result: null, error: "" };
    render();
    return;
  }
  if (target.dataset.action === "signin-back") {
    const step = Math.max(1, (Number(state.signin?.step) || 2) - 1);
    state.signin = { ...(state.signin || {}), step, ...(step === 1 ? { id: "" } : {}), error: "" };
    render();
    return;
  }
  if (target.dataset.action === "signin-next") {
    state.signin = { ...(state.signin || {}), step: 3, result: null };
    void loadSetup();
    render();
    return;
  }
  if (target.dataset.action === "signin-refresh") {
    void loadSetup();
    return;
  }
  if (target.dataset.action === "signin-terminal") {
    void openHelperSignin(target.dataset.helper || "");
    return;
  }
  if (target.dataset.action === "signin-check") {
    void checkHelper(target.dataset.helper || "");
    return;
  }
  if (target.dataset.action === "open-addon-tab") {
    state.connectionsTab = "tools";
    render();
    return;
  }
  if (target.dataset.action === "open-usage") {
    openDashboard("usage");
    return;
  }
  if (target.dataset.action === "open-settings") {
    state.settingsTab = "general";
    state.activeModal = "settings";
    void loadDashboard();
    void loadQuotas();
    render();
    return;
  }
  if (target.dataset.action === "settings-tab") {
    state.settingsTab = target.dataset.settingsTab || "general";
    if (["usage", "safety"].includes(state.settingsTab)) void loadDashboard();
    if (state.settingsTab === "team" && !state.roster) void loadRoster();
    render();
    return;
  }
  if (target.dataset.action === "team-reload") {
    void loadRoster();
    return;
  }
  if (target.dataset.action === "team-preview") {
    void previewTeam();
    return;
  }
  if (target.dataset.action === "team-apply") {
    void applyTeam();
    return;
  }
  if (target.dataset.action === "team-discard") {
    discardTeamPreview();
    return;
  }
  if (target.dataset.action === "close-modal") {
    state.activeModal = "";
    render();
    return;
  }
  if (target.dataset.action === "toggle-drawer") {
    state.drawerOpen = !state.drawerOpen;
    if (state.drawerOpen && state.sideTab === "preview") void loadPreview();
    render();
    return;
  }
  if (target.dataset.action === "close-drawer") {
    state.drawerOpen = false;
    render();
    return;
  }
  if (target.dataset.action === "pick-theme") {
    const next = target.dataset.theme || "nebula-dark";
    if (VALID_THEMES.has(next)) {
      state.theme = next;
      saveUiPrefs(state);
      render();
    }
    return;
  }
  if (target.dataset.action === "pick-wallpaper") {
    const wp = VALID_WALLPAPERS.has(target.dataset.wallpaper) ? target.dataset.wallpaper : "off";
    state.wallpaper = wp;
    saveUiPrefs(state);
    void saveRemotePref({ wallpaper: wp });
    render();
    return;
  }
  if (target.dataset.action === "toggle-reduced-motion") {
    state.reducedMotion = !state.reducedMotion;
    saveUiPrefs(state);
    void saveRemotePref({ reduced_motion: state.reducedMotion });
    render();
    return;
  }
  if (target.dataset.action === "toggle-show-tech") {
    state.showTechnical = !state.showTechnical;
    saveUiPrefs(state);
    render();
    return;
  }
  if (target.dataset.action === "toggle-tutor" || target.dataset.action === "wizard-tutor-toggle") {
    state.tutorEnabled = !state.tutorEnabled;
    saveUiPrefs(state);
    render();
    return;
  }
  if (target.dataset.action === "pick-tutor-mascot" || target.dataset.action === "wizard-pick-mascot") {
    const mascot = target.dataset.mascot || "nebula";
    if (VALID_MASCOTS.has(mascot)) {
      state.tutorMascot = mascot;
      saveUiPrefs(state);
      render();
    }
    return;
  }
  if (target.dataset.action === "reset-tutor-tips") {
    state.dismissedTips = [];
    saveUiPrefs(state);
    showTutorTip("welcome_done");
    render();
    return;
  }
  if (target.dataset.action === "wizard-skip" || target.dataset.action === "wizard-finish") {
    state.activeModal = "";
    state.onboardingDone = true;
    saveUiPrefs(state);
    showTutorTip("welcome_done");
    // "Open in Workspace" means the building screen, wherever the wizard was opened from.
    if (target.dataset.action === "wizard-finish" && state.route.tab !== "build") {
      navigate({ tab: "build", project: state.lastProject || "" });
    }
    render();
    return;
  }
  if (target.dataset.action === "wizard-next") {
    state.wizardStep = Math.min(3, (Number(state.wizardStep) || 1) + 1);
    if (state.wizardStep === 2) void loadAddonsSummary();
    render();
    return;
  }
  if (target.dataset.action === "wizard-prev") {
    state.wizardStep = Math.max(1, (Number(state.wizardStep) || 1) - 1);
    render();
    return;
  }
  if (target.dataset.action === "wizard-reopen") {
    state.wizardStep = 1;
    state.activeModal = "wizard";
    void loadAddonsSummary();
    render();
    return;
  }
  if (target.dataset.action === "wizard-open-connections") {
    state.activeModal = "";
    state.onboardingDone = true;
    saveUiPrefs(state);
    void loadAddonsSummary();
    navigate({ tab: "connections", project: "" });
    return;
  }
  if (target.dataset.action === "wizard-start-goal") {
    void startGuidedGoal(target.dataset.goal || "");
    return;
  }
  if (target.dataset.action === "attach-image") {
    root.querySelector('[data-action="attach-file"]')?.click();
    return;
  }
  if (target.dataset.action === "add-context") {
    state.contextMenuOpen = !state.contextMenuOpen;
    state.contextEntryMode = "";
    state.contextPickerOpen = false;
    state.contextMentionStart = null;
    state.contextMentionQuery = "";
    render();
    return;
  }
  if (target.dataset.action === "context-upload") {
    root.querySelector('[data-action="context-file"]')?.click();
    return;
  }
  if (target.dataset.action === "context-pick") {
    openProjectFilePicker();
    root.querySelector("#context-file-search")?.focus();
    return;
  }
  if (target.dataset.action === "context-link" || target.dataset.action === "context-note") {
    state.contextMenuOpen = false;
    state.contextPickerOpen = false;
    state.contextMentionStart = null;
    state.contextMentionQuery = "";
    state.contextEntryMode = target.dataset.action === "context-link" ? "link" : "note";
    state.contextEntryValue = "";
    render();
    root.querySelector("#context-entry-value")?.focus();
    return;
  }
  if (target.dataset.action === "context-entry-add") {
    addContextEntry();
    return;
  }
  if (target.dataset.action === "context-entry-cancel") {
    state.contextEntryMode = "";
    state.contextEntryValue = "";
    closeProjectFilePicker();
    return;
  }
  if (target.dataset.action === "context-file-pick") {
    selectProjectFile(target.dataset.path || "");
    return;
  }
  if (target.dataset.action === "remove-context-item") {
    const path = String(state.route.project || "");
    const index = Number(target.dataset.index);
    state.contextItemsByProject[path] = (state.contextItemsByProject[path] || [])
      .filter((_item, itemIndex) => itemIndex !== index);
    render();
    return;
  }
  if (target.dataset.action === "remove-attachment") {
    const path = String(state.route.project || "");
    const attachmentPath = target.dataset.path || "";
    state.attachedImagesByProject[path] = (state.attachedImagesByProject[path] || [])
      .filter((item) => item.path !== attachmentPath);
    render();
    return;
  }
  if (target.dataset.action === "inspect-diff") {
    const project = String(state.route.project || "");
    const file = target.dataset.file || "";
    if (!project || !file) return;
    const run = [...(state.turnsByProject[project] || [])].reverse().find((item) => item?.worktree)?.runId || "";
    void inspectDiff(project, file, run);
    return;
  }
  if (target.dataset.action === "close-diff") {
    diffTurn.cancel();
    state.activeDiff = null;
    render();
    return;
  }
  if (target.dataset.action === "set-experience") {
    void setExperience(target.dataset.level || "");
    return;
  }
  if (target.dataset.action === "build-answer") {
    void settleQuestion(target.dataset.runId || "", target.dataset.approvalId || "", { answer: target.dataset.answer || "" });
    return;
  }
  if (target.dataset.action === "build-skip") {
    void settleQuestion(target.dataset.runId || "", target.dataset.approvalId || "", { approved: "skip" });
    return;
  }
  if (target.dataset.action === "model-box") {
    state.modelBoxOpen = !state.modelBoxOpen;
    if (state.modelBoxOpen && state.modelCatalogue.length === 0) {
      void loadModels();
      return;
    }
    render();
    return;
  }
  if (target.dataset.action === "toggle-provider") {
    const path = String(state.route.project || "");
    const id = String(target.dataset.provider || "");
    if (!path || !id || state.modelCatalogue.length === 0) return;
    const all = state.modelCatalogue.map((provider) => String(provider.id)).filter(Boolean);
    const saved = state.providersByProject[path];
    const current = Array.isArray(saved) && saved.length ? [...saved] : [...all];
    const next = target.checked
      ? [...new Set([...current, id])]
      : current.filter((name) => name !== id);
    if (next.length === 0) {
      render();
      return;
    }
    state.providersByProject[path] = next.length === all.length ? [] : next;
    if (!target.checked && chosenProviderOf(path) === id) state.modelByProject[path] = "";
    saveModelPrefs();
    render();
    return;
  }
  if (target.dataset.action === "toggle-plan-first") {
    const path = String(state.route.project || "");
    if (path) state.planFirstByProject[path] = target.checked === true;
    render();
    return;
  }
  if (target.dataset.action === "plan-build") {
    void buildFromPlan(target.dataset.runId || "");
    return;
  }
  if (target.dataset.action === "build-approve") {
    void decideBuildApproval(
      target.dataset.runId || "",
      target.dataset.approvalId || "",
      target.dataset.approved === "true"
    );
    return;
  }
  if (target.dataset.action === "pick-template") {
    const input = root.querySelector("#new-project-name");
    if (input) state.newName = String(input.value ?? "");
    state.newTemplate = String(target.dataset.template || "");
    render();
    return;
  }
  if (target.dataset.action === "side-tab") {
    state.sideTab = target.dataset.side === "preview" ? "preview" : "changes";
    state.drawerOpen = true;
    if (state.sideTab === "preview") void loadPreview();
    render();
    return;
  }
  if (target.dataset.action === "set-viewport") {
    const size = target.dataset.viewport || "desktop";
    if (["desktop", "tablet", "mobile"].includes(size)) {
      state.previewViewport = size;
      render();
    }
    return;
  }
  if (target.dataset.action === "refresh-preview") {
    void loadPreview();
    return;
  }
  if (target.dataset.action === "fix-preview-error") {
    const path = String(state.route.project || "");
    const previewError = state.preview?.error
      || (state.preview?.ok === false ? "The preview is unavailable." : "");
    if (!path || !previewError) return;
    setDraft(`Fix the preview error: ${previewError}`, path);
    render();
    root.querySelector("#build-prompt")?.focus();
    return;
  }
  if (target.dataset.action === "review-open") {
    state.sideTab = "changes";
    state.drawerOpen = true;
    void showReview(target.dataset.runId || "");
    return;
  }
  if (target.dataset.action === "review-close") {
    state.activeReview = null;
    render();
    return;
  }
  if (target.dataset.action === "copy-open") {
    const runId = target.dataset.runId || "";
    state.activeCopy = { runId, project: String(state.route.project || ""), files: [], busy: true, message: "Looking…" };
    state.sideTab = "changes";
    state.drawerOpen = true;
    render();
    void copyStep(openCopy, { runId });
    return;
  }
  if (target.dataset.action === "copy-bring" || target.dataset.action === "copy-drop") {
    if (!state.activeCopy || state.activeCopy.busy || state.activeCopy.runId !== target.dataset.runId) return;
    const copy = state.activeCopy;
    state.activeCopy = { ...copy, busy: true };
    render();
    void copyStep(target.dataset.action === "copy-bring" ? bringCopy : dropCopy, { copy });
    return;
  }
  if (target.dataset.action === "copy-close") {
    copyTurn.cancel();
    state.activeCopy = null;
    render();
    return;
  }
  if (target.dataset.action === "tree-choice") {
    const choice = target.dataset.choice || "";
    const waiting = state.treeChoice;
    state.treeChoice = null;
    if (choice && waiting?.project === String(state.route.project || "")) void sendBuildMessage(choice);
    else render();
    return;
  }
  if (target.dataset.action === "revert-turn") {
    void revertTurn(target.dataset.runId || "");
    return;
  }
  if (target.dataset.action === "copy-code") {
    const code = target.parentElement?.parentElement?.querySelector?.("code")?.textContent ?? target.parentElement?.querySelector?.("code")?.textContent ?? "";
    void globalThis.navigator?.clipboard?.writeText?.(code).then(() => {
      target.textContent = "Copied";
      globalThis.setTimeout(() => { target.textContent = "Copy"; }, 1500);
    }).catch(() => {});
    return;
  }
  if (target.dataset.action === "build-extend") {
    void extendAndRetry(target.dataset.runId || "");
    return;
  }
  if (target.dataset.action === "starter-prompt") {
    const prompt = String(target.dataset.prompt || "");
    if (!prompt) return;
    const project = String(state.route.project || "");
    if (!project) {
      state.landingDraft = prompt;
      if (state.route.tab !== "build") navigate({ tab: "build", project: "" });
      else render();
      root.querySelector("#build-prompt")?.focus();
      return;
    }
    setDraft(prompt, project);
    if (state.route.tab !== "build" || state.route.project !== project) {
      closeBuildRunForProject(project);
      state.route = { tab: "build", project };
      state.lastProject = project;
      navigate(state.route);
    }
    render();
    root.querySelector("#build-prompt")?.focus();
    return;
  }
  if (target.dataset.action === "dash-cancel-settings") {
    if (state.dashboardData) {
      state.dashboardData.settingsPreview = null;
      state.dashboardData.settingsConfirm = "";
      state.dashboardData.settingsError = "";
      render();
    }
    return;
  }
  if (target.dataset.action === "dash-apply-settings") {
    const pid = String(target.dataset.previewId || "");
    if (!state.dashboardData || state.dashboardData.settingsBusy || !pid) return;
    state.dashboardData.settingsBusy = true;
    state.dashboardData.settingsError = "";
    render();
    const confirm = String(state.dashboardData.settingsConfirm || root.querySelector("#dash-settings-confirm")?.value || "").trim();
    if (!confirm) {
      state.dashboardData.settingsBusy = false;
      state.dashboardData.settingsError = "Type the words shown to apply these changes.";
      render();
      return;
    }
    api.post("/workbench/settings/apply", { preview_id: pid, confirm }, { timeoutMs: 30000 })
      .then(() => loadDashboard())
      .then(() => {
        if (state.dashboardData) {
          state.dashboardData.settingsNotice = "Settings saved.";
          render();
        }
      })
      .catch((error) => {
        if (state.dashboardData) {
          state.dashboardData.settingsError = requestError(error);
          state.dashboardData.settingsBusy = false;
          render();
        }
      });
    return;
  }
  if (target.dataset.action === "build-stop") {
    void stopBuildRun();
    return;
  }
  if (target.dataset.action === "remove-project") {
    void removeProject(target.dataset.path || "");
    return;
  }
  if (target.dataset.action === "find-projects") {
    void findProjects();
    return;
  }
  if (target.dataset.action === "add-found") {
    void addFoundProject(target.dataset.path || "");
    return;
  }
  if (target.dataset.action === "focus-new-project") {
    focusNewProject();
    return;
  }
  if (target.dataset.tab) {
    const nextProject = target.dataset.tab === "build" ? state.lastProject : "";
    state.errors.chat = "";
    closeBuildRunForProject(nextProject);
    const changed = navigate({ tab: target.dataset.tab, project: nextProject });
    if (!changed && state.route.tab === "connections" && state.connectionsTab === "developer") void loadMarket();
    return;
  }
  const path = target.dataset.projectPath || "";
  if (path !== state.route.project) state.errors.chat = "";
  state.activeModal = "";
  closeBuildRunForProject(path);
  state.route = { tab: "build", project: path };
  state.lastProject = path;
  const changed = navigate(state.route);
  void touchProject(path);
  void loadPreview(false);
  if (!changed) void reattachProjectRun(path);
});

function setExperience(level) {
  return pressOnce("experience", () => setExperienceNow(level));
}

async function setExperienceNow(level) {
  if (!["never_coded", "know_a_little", "developer"].includes(level)) return;
  state.experienceError = "";
  try {
    await api.put("/workbench/preferences", { experience_level: level });
    await loadSetup();
  } catch (error) {
    state.experienceError = `Could not save your experience preference: ${requestError(error)}`;
    render();
  }
}

async function removeProject(path) {
  if (!path) return;
  const project = state.projects.find((item) => item?.path === path);
  const name = String(project?.name || path);
  if (typeof globalThis.confirm === "function") {
    const confirmed = globalThis.confirm(`Remove project "${name}" from Faraday? The folder will not be deleted.`);
    if (!confirmed) return;
  }
  try {
    const payload = await api.post("/workbench/projects/remove", { path });
    if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
    state.projects = payload.projects;
    clearActionErrors();
    void loadSetup();
    if (state.route.project === path) {
      closeBuildRun();
      state.lastProject = "";
      navigate({ tab: "build", project: "" });
    }
  } catch (error) {
    state.errors.remove = requestError(error);
  }
  render();
}

globalThis.addEventListener?.("resize", () => fitPreviewFrames(root));

globalThis.addEventListener?.("hashchange", () => {
  state.route = parseAppRoute(globalThis.location?.hash || "");
  closeBuildRunForProject(state.route.project);
  render();
  if (state.route.tab === "dashboard") loadDashboardSection(state.route.section);
  if (state.route.tab === "connections") {
    void loadAddonsSummary();
    if (state.connectionsTab === "developer") void loadMarket();
  }
  if (state.route.project) void loadPreview(false);
  void reattachProjectRun(state.route.project);
});

root?.addEventListener("click", (event) => {
  if (!state.modelBoxOpen) return;
  if (event.target?.closest?.(".fa-app-models")) return;
  state.modelBoxOpen = false;
  render();
});

loadModelPrefs();
render();
if (state.route.tab === "dashboard") loadDashboardSection(state.route.section);
if (state.route.tab === "connections") void loadAddonsSummary();
void loadProjects();
void loadStatus();
void loadSetup();
void loadPreferences();
void loadQuotas();
void loadModels();
if (state.route.project) void loadPreview(false);
void reattachProjectRun(state.route.project);
globalThis.setInterval(() => void loadStatus(), 30_000);
globalThis.setInterval(() => void loadSetup(), 60_000);
