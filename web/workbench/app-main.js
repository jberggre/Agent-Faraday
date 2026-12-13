import { WorkbenchApi } from "./api.js";
import { draftWithAgentModels } from "./roster-draft.js";
import { revertTurnFlow } from "./components/revert.js";
import { openReview } from "./components/review.js";
import { bringCopy, dropCopy, openCopy } from "./components/copy.js";
import { AddonsView } from "./views/addons.js";
import { clickTarget } from "./click-target.js";
import { toggleJobGpu } from "./jobs-gpu.js";
import { closeComposerMenusOnOutsideClick } from "./components/menu-state.js";
import { DirectoriesView } from "./views/directories.js";
import { LessonsView } from "./views/lessons.js";
import { ServicesView } from "./views/services.js";
import { TrustCard } from "./views/trust.js";
import { GUIDED_GOALS } from "./components/onboarding.js";
import { MascotTutor, pickNextPeriodicTip } from "./components/mascot-tutor.js";
import { STUDIO_BLOCKS, buildDesignerSrcdoc, stripDesignerHtml } from "./components/site-studio.js";
import { Wallpaper, WALLPAPER_MODES, normalizeWallpaper } from "./components/wallpaper.js";
import { chatKey, createChatController, isChatKey } from "./components/chats.js";
import { applyCustomTheme, normalizeTheme, sanitizeCustom } from "./components/theme-builder.js";
import { bindThemeBuilder } from "./components/theme-builder-ui.js";
import { appRouteHash, parseAppRoute, renderShell, shellProps } from "./app-shell.js";
import { createDashboardWorkbenchController } from "./components/dashboard-workbench.js";
import { applyChange, applyRequest, editHands, emptyDraft, editChat, useAdvice, withoutAdvice } from "./team-draft.js";
import { saveBody, undoBody } from "./views/helpers-by-job.js";
import {
  applyRunEvent,
  buildRunRequest,
  contextPromptLines,
  friendlyRunError,
  loadRouteChoice,
  mergeReattachedTurn,
  mergeRunApprovals,
  pendingQuestion,
  mentionAt,
  projectFilePickerKey,
  pickActiveRun,
  saveRouteChoice,
  turnFromRun,
} from "./app-chat.js";
import { currentName, isActiveRunStatus, mergeApproval } from "./state.js";
import { captureScroll, nearBottom, restoreScroll } from "./scroll-preserve.js";
import { fitPreviewFrames } from "./preview-fit.js";
import { findMark, focusMark, latest, once } from "./latest.js";

const diffTurn = latest();
const copyTurn = latest();
const touchTurn = latest();
const pressOnce = once();
const reattachSeqByProject = {};
let automationHistoryRequest = 0;
let forceChatBottom = false;

const UI_PREFS_KEY = "faraday.app.ui.v1";
const VALID_THEMES = new Set(["nebula-dark", "nebula-light", "obsidian", "slate", "custom"]);
const VALID_WALLPAPERS = new Set(WALLPAPER_MODES);
const VALID_MASCOTS = new Set(["nebula", "sparky", "vesper"]);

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
      // "Match system" was replaced by Custom; a saved "system" moves to the default.
      theme: normalizeTheme(obj.theme, VALID_THEMES),
      customTheme: sanitizeCustom(obj.customTheme),
      wallpaper: VALID_WALLPAPERS.has(currentName(obj.wallpaper)) ? currentName(obj.wallpaper) : "off",
      reducedMotion: Boolean(obj.reducedMotion),
      mascotVisible: typeof obj.mascotVisible === "boolean" ? obj.mascotVisible : true,
      tutorEnabled: typeof obj.tutorEnabled === "boolean" ? obj.tutorEnabled : true,
      tutorCodingTips: typeof obj.tutorCodingTips === "boolean" ? obj.tutorCodingTips : false,
      tutorMascot: VALID_MASCOTS.has(currentName(obj.tutorMascot)) ? currentName(obj.tutorMascot) : "nebula",
      dismissedTips: Array.isArray(obj.dismissedTips) ? obj.dismissedTips.map(String) : [],
      onboardingDone: Boolean(obj.onboardingDone),
      showTechnical: Boolean(obj.showTechnical),
      memorySync: typeof obj.memorySync === "boolean" ? obj.memorySync : true,
      sidebarOpen: typeof obj.sidebarOpen === "boolean" ? obj.sidebarOpen : true,
    };
  } catch {
    return {
      theme: "nebula-dark",
      customTheme: sanitizeCustom(null),
      wallpaper: "off",
      reducedMotion: false,
      mascotVisible: true,
      tutorEnabled: true,
      tutorCodingTips: false,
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
        customTheme: state.customTheme,
        wallpaper: state.wallpaper,
        reducedMotion: state.reducedMotion,
        mascotVisible: state.mascotVisible,
        tutorEnabled: state.tutorEnabled,
        tutorCodingTips: state.tutorCodingTips,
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

function applyThemeToDocument(theme, wallpaper = "off", reducedMotion = false, customTheme = null) {
  const chosen = VALID_THEMES.has(theme) ? theme : "nebula-dark";
  const chosenWallpaper = VALID_WALLPAPERS.has(wallpaper) ? wallpaper : "off";
  if (globalThis.document?.documentElement) {
    const el = globalThis.document.documentElement;
    el.dataset.theme = chosen;
    applyCustomTheme(el, chosen, customTheme);
    el.dataset.wallpaper = chosenWallpaper;
    el.dataset.reducedMotion = reducedMotion ? "true" : "false";
  }
}

const savedUi = loadUiPrefs();
applyThemeToDocument(savedUi.theme, savedUi.wallpaper, savedUi.reducedMotion, savedUi.customTheme);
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
addons.onShowCatalog = (value) => {
  state.marketViewFilter = value;
  render();
};
const directories = new DirectoriesView({ document, api });
const trust = new TrustCard({ document, api });

const state = {
  route: parseAppRoute(globalThis.location?.hash || ""),
  projects: [],
  chats: [],
  chatMoveId: "",
  chatQuery: "",
  chatSearchResults: [],
  chatRenameId: "",
  chatRenameValue: "",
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
  marketCategory: "all",
  marketSelected: "",
  marketOpenGroups: [],
  marketGroupLimits: {},
  marketTool: "all",

  marketViewFilter: "catalog",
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
  automationsModelPreview: null,
  snapshot: null,
  snapshotError: "",
  systemChecks: null,
  systemChecksBusy: false,
  systemChecksError: "",
  systemFixPlan: null,
  systemFixBusyId: "",
  systemSubtab: "status",
  wbLogs: null, wbLogsUnit: "", wbLogsLoading: false, wbLogsError: "",
  usageHub: null,
  usageHubBusy: "",
  usageHubError: "",
  siteRename: null,
  sitesData: null,
  sitesError: "",
  siteStudio: null,
  modelPickerSearch: "",
  modelPickerRail: "favorites",
  modelFavorites: [],
  modelShopTarget: "",
  projectGitStatus: null,
  projectScripts: [],
  projectScriptOpen: false,
  workspaceBarBusy: false,
  workspaceBarNotice: "",
  jobsSubtab: "automations",
  jobsData: null,
  // The Connect-an-assistant window: { step, id, opened, result, busy, error }.
  signin: null,
  drawerOpen: false,
  // A phone opens on the page itself; the menu is one tap away.
  sidebarOpen: savedUi.sidebarOpen && !Boolean(globalThis.matchMedia?.("(max-width: 720px)")?.matches),
  activeModal: "",
  settingsTab: "general",
  wizardStep: 1,
  theme: savedUi.theme,
  customTheme: savedUi.customTheme,
  customDraft: null,
  customSlot: "primary",
  customHsv: null,
  customHsvSlot: "",
  wallpaper: savedUi.wallpaper,
  reducedMotion: savedUi.reducedMotion,
  mascotVisible: savedUi.mascotVisible,
  tutorEnabled: savedUi.tutorEnabled,
  tutorCodingTips: savedUi.tutorCodingTips,
  tutorMascot: savedUi.tutorMascot,
  dismissedTips: savedUi.dismissedTips,
  activeTutorTip: "",
  onboardingDone: savedUi.onboardingDone,
  showTechnical: savedUi.showTechnical,
  showDevTools: false,
  connectionsTab: "assistants",
  apiKeys: null,
  keysBusy: false,
  keysError: "",
  keyEditing: "",
  keyConfirmRemove: "",
  keysNotice: "",
  devices: null,
  devicesBusy: false,
  devicesError: "",
  devicesNotice: "",
  deviceJoin: null,
  deviceSites: {},
  remoteStatus: null,
  boxStatus: null,
  boxLoading: false,
  boxError: "",
  boxBusy: false,
  boxNotice: "",
  standingGrants: [],
  memorySync: savedUi.memorySync,
  memorySyncNotice: "",
  preview: null,
  previewRequest: 0,
  errors: { projects: "", status: "", setup: "", jobs: "", dashboard: "", quotas: "", touch: "", add: "", remove: "", create: "", find: "", found: "", chat: "" },
  turnsByProject: {},
  routeChoicesByProject: {},
  draftsByProject: {},
  landingDraft: "",
  advancedOpenByProject: {},
  chatBusyByProject: {},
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
  pendingFocusBuildPrompt: false,
  chatScrollRoute: "",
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
  routeMenuOpen: false,
  roster: null,
  rosterPreview: null,
  rosterBusy: false,
  rosterError: "",
  rosterNotice: "",
  teamTree: null,
  // The Team section's "Helpers by job" tab: { tab, grid, error, busy, notice, undo }.
  helperJobs: { tab: "positions", grid: null, error: "", busy: false, notice: "", undo: null },
  teamRoute: "",
  teamError: "",
  teamEdit: false,
  teamSelected: "",
  teamPick: "",
  teamAdvice: [],
  teamAdviceAll: false,
  teamDraft: { changes: [] },
  teamPreview: null,
  teamPreviewError: "",
  teamConfirm: "",
  teamBusy: false,
  teamAddRole: "",
  teamNotice: "",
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
    if (state.route.tab === "build" && state.route.project) {
      setDraft(tip.learnPrompt, String(state.route.project));
      render();
      void sendBuildMessage();
      return;
    }
    const targetProject = String(state.lastProject || "");
    if (targetProject) setDraft(tip.learnPrompt, targetProject);
    else state.landingDraft = tip.learnPrompt;
    state.pendingFocusBuildPrompt = true;
    const changed = navigate({ tab: "build", project: targetProject });
    if (!changed) {
      state.pendingFocusBuildPrompt = false;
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
    stopTutorTimers();
    saveUiPrefs(state);
    render();
  },
});

// A tip sits over real controls, so it steps aside on its own after a while.
const TIP_VISIBLE_MS = 20000;
const PERIODIC_TIP_INITIAL_MS = 22000;
const PERIODIC_TIP_INTERVAL_MS = 90000;
let tipTimer = 0;
let periodicTipTimer = 0;
let recentTutorTips = [];
let mascotFaceModPromise = null;
const mascotPickerFaces = new Map();

function syncMascotPickerCanvases(container) {
  const canvases = Array.from(container?.querySelectorAll?.("canvas.fa-mascot-canvas[data-mascot-canvas]") || []);
  const activeSet = new Set(canvases);
  for (const [node, entry] of mascotPickerFaces.entries()) {
    if (!activeSet.has(node) || entry.reducedMotion !== Boolean(state.reducedMotion)) {
      entry.face?.destroy?.();
      mascotPickerFaces.delete(node);
    }
  }
  if (!canvases.length || typeof globalThis.HTMLCanvasElement === "undefined") return;
  if (!mascotFaceModPromise) {
    mascotFaceModPromise = import("./live/nebula-face.js").catch(() => null);
  }
  void mascotFaceModPromise.then((mod) => {
    if (!mod?.NebulaFace) return;
    for (const canvas of canvases) {
      if (!canvas.isConnected || mascotPickerFaces.has(canvas)) continue;
      const persona = canvas.dataset?.mascotCanvas || "nebula";
      try {
        if (!canvas.getContext?.("2d")) continue;
        const face = new mod.NebulaFace(canvas, {
          reducedMotion: Boolean(state.reducedMotion),
          autostart: true,
          persist: false,
          persona,
          fontPx: 3.1,
          minCellW: 1.9,
          minCellH: 3.3,
        });
        face.setMood?.("pleased");
        mascotPickerFaces.set(canvas, { face, reducedMotion: Boolean(state.reducedMotion) });
      } catch {
        // Non-browser DOM test stubs stay quiet.
      }
    }
  });
}

function stopTutorTimers() {
  globalThis.clearTimeout?.(tipTimer);
  globalThis.clearTimeout?.(periodicTipTimer);
  tipTimer = 0;
  periodicTipTimer = 0;
}

function schedulePeriodicTutorTip(delayMs = PERIODIC_TIP_INTERVAL_MS) {
  globalThis.clearTimeout?.(periodicTipTimer);
  periodicTipTimer = 0;
  if (!state.tutorEnabled || !state.mascotVisible) return;
  periodicTipTimer = globalThis.setTimeout?.(() => {
    periodicTipTimer = 0;
    if (!state.tutorEnabled || !state.mascotVisible) return;
    if (!state.activeModal && !state.activeTutorTip && !state.chatBusy && !globalThis.document?.hidden) {
      const tip = pickNextPeriodicTip({
        dismissedIds: state.dismissedTips,
        includeCoding: state.tutorCodingTips,
        recentIds: recentTutorTips,
      });
      if (tip) {
        showTutorTip(tip.id);
        render();
      }
    }
    schedulePeriodicTutorTip(PERIODIC_TIP_INTERVAL_MS);
  }, delayMs);
}

function showTutorTip(tipId) {
  if (!state.tutorEnabled || !state.mascotVisible || !tipId) return;
  if (state.dismissedTips.includes(tipId)) return;
  recentTutorTips = [...recentTutorTips.filter((id) => id !== tipId), tipId].slice(-8);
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

function isProjectBusy(path = String(state.route.project || "")) {
  return Boolean(path && state.chatBusyByProject[path]);
}

function setProjectBusy(path, busy) {
  if (!path) return;
  if (busy) state.chatBusyByProject[path] = true;
  else delete state.chatBusyByProject[path];
  state.chatBusy = isProjectBusy(String(state.route.project || ""));
}

function sameJson(a, b) {
  if (a === b) return true;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

async function copyTextToClipboard(text) {
  const value = String(text ?? "");
  try {
    if (globalThis.navigator?.clipboard?.writeText) {
      await globalThis.navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // Fall through to execCommand fallback for HTTP / restricted contexts.
  }
  const doc = globalThis.document;
  if (!doc?.createElement || !doc?.body) return false;
  const area = doc.createElement("textarea");
  area.value = value;
  area.setAttribute?.("readonly", "");
  if (area.style) area.style.cssText = "position:fixed;opacity:0;pointer-events:none;";
  doc.body.appendChild(area);
  try {
    area.select?.();
    area.setSelectionRange?.(0, value.length);
    return doc.execCommand?.("copy") === true;
  } catch {
    return false;
  } finally {
    area.remove?.();
  }
}

function render() {
  if (!root) return;
  applyThemeToDocument(state.theme, state.wallpaper, state.reducedMotion, state.customTheme);
  const projectPath = String(state.route.project || "");
  state.chatBusy = isProjectBusy(projectPath);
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
  // A new page, project, Dashboard section, modal, Settings tab or side tab opens at its top.
  const scrollRoute = `${state.route.tab}:${state.route.project || ""}:${state.route.section || ""}:${state.connectionsTab || ""}:${state.activeModal || ""}:${state.settingsTab || ""}:${state.sideTab || ""}`;
  const chatScrollRoute = `${state.route.tab}:${state.route.project || ""}`;
  let savedScroll = [];
  if (state.scrollRoute === scrollRoute) {
    savedScroll = captureScroll(root);
  } else if (state.chatScrollRoute === chatScrollRoute) {
    savedScroll = captureScroll(root, { selector: ".fa-app-conversation" });
  }
  if (forceChatBottom) {
    savedScroll = savedScroll.filter((entry) => !String(entry?.key || "").includes("fa-app-conversation"));
    forceChatBottom = false;
  }
  state.scrollRoute = scrollRoute;
  state.chatScrollRoute = chatScrollRoute;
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
      category: state.marketCategory,
      selected: state.marketSelected,
      openGroups: state.marketOpenGroups,
      groupLimits: state.marketGroupLimits,
      tool: state.marketTool,
      sendAlong: state.marketSendAlong,
    },
    models: state.modelCatalogue || [],
  }));

  services.attach(root.querySelector("#fa-app-services-mount"));
  lessons.attach(root.querySelector("#fa-app-lessons"));
  addons.attach(root.querySelector("#fa-app-addons"));
  addons.setViewFilter(state.marketViewFilter || "catalog");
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
      // Helpers on: the mascot may speak. Off: it roams silently. Toggle or dialog hides it.
      enabled: state.tutorEnabled,
      shown: state.mascotVisible && !state.activeModal,
      mascot: state.tutorMascot,
      reducedMotion: state.reducedMotion,
      tipId: state.activeTutorTip,
      open: Boolean(state.activeTutorTip),
      mood: state.chatBusy ? "thinking" : "pleased",
    });
  }
  syncMascotPickerCanvases(root);
  bindStudioPaletteDrag(root);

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
  } else if (state.pendingFocusBuildPrompt) {
    state.pendingFocusBuildPrompt = false;
    root.querySelector("#build-prompt")?.focus();
  } else {
    restoreFocus(savedFocus);
  }
}

function selectedRoute(path = String(state.route.project || "")) {
  if (!path) return state.routeChoicesByProject[""] || "auto";
  const project = state.projects.find((item) => item?.path === path);
  if (project?.private === true) return "private";
  if (!Object.hasOwn(state.routeChoicesByProject, path)) {
    state.routeChoicesByProject[path] = loadRouteChoice(path);
  }
  return state.routeChoicesByProject[path];
}

async function resolveProjectWorkspace(key) {
  if (!isChatKey(key)) return String(key || "");
  return (await chatCtl.workspaceOf(key)) || chatCtl.projectOf(key) || "";
}

let lastModalTrigger = null;
let lastModalTriggerMark = null;

const MODAL_DIALOG_SELECTOR = ".fa-modal-backdrop .fa-modal, .fa-modal-backdrop .fa-modal-card, .fa-modal-backdrop .fa-wizard-card, .fa-modal-backdrop .fa-studio-modal";
const MODAL_FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type=\"hidden\"])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex=\"-1\"])",
].join(", ");

function activeModalDialog() {
  return root?.querySelector?.(MODAL_DIALOG_SELECTOR) || null;
}

function modalFocusableElements(dialog) {
  if (!dialog?.querySelectorAll) return [];
  return Array.from(dialog.querySelectorAll(MODAL_FOCUSABLE_SELECTOR)).filter((el) => {
    if (!el || el.disabled || el.hasAttribute?.("hidden") || el.closest?.("[hidden]")) return false;
    if (el.getAttribute?.("aria-hidden") === "true") return false;
    const style = globalThis.getComputedStyle?.(el);
    if (style && (style.display === "none" || style.visibility === "hidden")) return false;
    return true;
  });
}

function focusActiveModal() {
  const dialog = activeModalDialog();
  if (!dialog) return;
  const doc = root?.ownerDocument || globalThis.document;
  if (doc?.activeElement && dialog.contains?.(doc.activeElement) && doc.activeElement !== dialog) {
    return;
  }
  const focusables = modalFocusableElements(dialog);
  const target = focusables[0] || dialog.querySelector?.("h1, h2, h3, [data-action=\"close-modal\"]") || dialog;
  if (target === dialog && !dialog.hasAttribute?.("tabindex")) {
    dialog.setAttribute?.("tabindex", "-1");
  } else if (
    target?.tagName
    && !["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(target.tagName.toUpperCase())
    && !target.hasAttribute?.("tabindex")
  ) {
    target.setAttribute?.("tabindex", "-1");
  }
  target?.focus?.({ preventScroll: true });
}

function openModal(name, triggerEl = null) {
  const doc = root?.ownerDocument || globalThis.document;
  const candidate = triggerEl || doc?.activeElement || null;
  if (!state.activeModal || !candidate?.closest?.(".fa-modal-backdrop")) {
    lastModalTrigger = candidate;
    lastModalTriggerMark = candidate && root?.contains?.(candidate) ? focusMark(root, candidate) : null;
  }
  state.activeModal = name;
  render();
  if (root?.querySelector) {
    const schedule = typeof globalThis.requestAnimationFrame === "function"
      ? globalThis.requestAnimationFrame.bind(globalThis)
      : (fn) => Promise.resolve().then(fn);
    schedule(() => {
      if (state.activeModal === name) focusActiveModal();
    });
  }
}

function resetModalTransientState(modal = state.activeModal) {
  if (modal === "import") {
    state.errors.create = "";
    state.errors.add = "";
    state.errors.find = "";
    state.errors.found = "";
  } else if (modal === "signin") {
    state.signin = null;
  } else if (modal === "settings") {
    state.modelShopTarget = "";
  }
}

function closeActiveModal() {
  if (state.activeModal === "site-studio") {
    if (state.siteStudio?.dirty && !(globalThis.confirm?.("Discard unsaved Site Studio changes?") ?? true)) {
      return false;
    }
    state.siteStudio = null;
  } else {
    resetModalTransientState(state.activeModal);
  }
  state.activeModal = "";
  const trigger = lastModalTrigger;
  const triggerMark = lastModalTriggerMark;
  lastModalTrigger = null;
  lastModalTriggerMark = null;
  render();
  if (trigger?.isConnected && typeof trigger.focus === "function") {
    trigger.focus({ preventScroll: true });
  } else if (triggerMark && root) {
    const restored = findMark(root, triggerMark, (value) => (globalThis.CSS?.escape ? globalThis.CSS.escape(value) : value));
    if (restored && !restored.disabled) restored.focus?.({ preventScroll: true });
  }
  return true;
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

/** Start a standalone chat: one stored row, no project and no folder. */
async function startChat(title = "") {
  const key = await chatCtl.create(String(title || "").slice(0, 60));
  state.onboardingDone = true;
  saveUiPrefs(state);
  closeBuildRunForProject(key);
  state.route = { tab: "build", project: key };
  state.lastProject = key;
  state.preview = null;
  state.drawerOpen = false;
  clearActionErrors();
  navigate(state.route);
  return key;
}

async function loadProjects() {
  try {
    const payload = await api.get("/workbench/projects");
    if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
    state.projects = payload.projects;
    state.projectsLoaded = true;
    state.errors.projects = "";
    if (!state.onboardingDone && state.projects.length === 0 && !state.route.project && !state.activeModal) {
      void loadAddonsSummary();
      openModal("wizard");
      return;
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
  let nextStatus = null;
  let nextError = "";
  try {
    nextStatus = await api.get("/gpu");
  } catch (error) {
    nextError = `GPU status unavailable: ${requestError(error)}`;
  }
  if (sameJson(state.status, nextStatus) && state.errors.status === nextError) return;
  state.status = nextStatus;
  state.errors.status = nextError;
  render();
}

async function loadSetup() {
  let nextSetup = null;
  let nextError = "";
  try {
    const payload = await api.get("/workbench/setup");
    if (!Array.isArray(payload.steps) || !Array.isArray(payload.needs)) {
      throw new Error("The setup response was invalid.");
    }
    nextSetup = payload;
  } catch (error) {
    nextSetup = null;
    nextError = `Setup status unavailable: ${requestError(error)}`;
  }
  if (sameJson(state.setup, nextSetup) && state.errors.setup === nextError) return;
  state.setup = nextSetup;
  state.errors.setup = nextError;
  render();
}

async function loadPreferences() {
  try {
    const payload = await api.get("/workbench/preferences");
    const prefs = payload?.preferences || {};
    if (typeof prefs.wallpaper === "string") state.wallpaper = normalizeWallpaper(prefs.wallpaper);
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

async function loadWorkspaceMeta(key) {
  const project = await resolveProjectWorkspace(key).catch(() => chatCtl.projectOf(key) || "");
  if (key !== String(state.route.project || "")) return;
  if (!project) {
    state.projectGitStatus = null;
    state.projectScripts = [];
    return;
  }
  try {
    const [gitRes, scriptsRes] = await Promise.all([
      api.get("/workbench/projects/git-status", { project }).catch(() => null),
      api.get("/workbench/projects/scripts", { project }).catch(() => null),
    ]);
    if (key !== String(state.route.project || "")) return;
    state.projectGitStatus = gitRes && gitRes.ok !== false && gitRes.is_git !== false ? gitRes : null;
    state.projectScripts = scriptsRes && Array.isArray(scriptsRes.scripts) ? scriptsRes.scripts : [];
    render();
  } catch {
    if (key !== String(state.route.project || "")) return;
    state.projectGitStatus = null;
    state.projectScripts = [];
    render();
  }
}

async function loadPreview(autoOpen = false) {
  const project = String(state.route.project || "");
  const request = ++state.previewRequest;
  const target = await resolveProjectWorkspace(project).catch(() => chatCtl.projectOf(project) || "");
  if (request !== state.previewRequest || project !== String(state.route.project || "")) return;
  if (!target) {
    state.preview = null;
    state.projectGitStatus = null;
    state.projectScripts = [];
    render();
    return;
  }
  void loadWorkspaceMeta(project);
  let next;
  try {
    next = await api.get("/workbench/preview", { project: target });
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
    state.errors.quotas = "";
  } catch (error) {
    state.quotas = null;
    state.errors.quotas = `Quotas unavailable: ${requestError(error)}`;
  }
  render();
}

async function loadBoxStatus() {
  if (state.boxLoading) return;
  state.boxLoading = true;
  state.boxError = "";
  render();
  try {
    const payload = await api.get("/box/status");
    state.boxStatus = payload && typeof payload === "object" ? payload : null;
  } catch (error) {
    state.boxError = `Could not load Faraday Box status: ${requestError(error)}`;
  } finally {
    state.boxLoading = false;
    render();
  }
}

async function setBoxProfile(profile) {
  const chosen = String(profile || "").trim().toLowerCase();
  if (!["strict", "balanced", "audit"].includes(chosen) || state.boxBusy) return;
  state.boxBusy = true;
  state.boxError = "";
  state.boxNotice = "";
  render();
  try {
    const payload = await api.post("/box/profile", { profile: chosen });
    if (payload?.status && typeof payload.status === "object") {
      state.boxStatus = payload.status;
    } else if (payload && typeof payload === "object") {
      state.boxStatus = { ...(state.boxStatus || {}), ...payload };
    }
    const label = chosen[0].toUpperCase() + chosen.slice(1);
    state.boxNotice = `Faraday Box profile set to ${label}.`;
  } catch (error) {
    state.boxError = `Could not update Faraday Box profile: ${requestError(error)}`;
  } finally {
    state.boxBusy = false;
    render();
  }
}

async function loadStandingGrants() {
  try {
    const payload = await api.get("/workbench/standing-grants");
    const grants = Array.isArray(payload?.grants)
      ? payload.grants
      : Array.isArray(payload?.standing_grants)
        ? payload.standing_grants
        : Array.isArray(payload)
          ? payload
          : [];
    state.standingGrants = grants;
    if (state.dashboardData) state.dashboardData.standingGrants = grants;
  } catch {
    // Keep existing remembered approvals if the endpoint is unavailable.
  }
  render();
}

async function revokeStandingGrant(grantId) {
  if (!grantId) return;
  try {
    const payload = await api.post("/workbench/standing-grants/revoke", { grant_id: grantId });
    const grants = Array.isArray(payload?.grants)
      ? payload.grants
      : Array.isArray(payload?.standing_grants)
        ? payload.standing_grants
        : null;
    if (grants) {
      state.standingGrants = grants;
      if (state.dashboardData) state.dashboardData.standingGrants = grants;
      render();
    } else {
      await loadStandingGrants();
    }
  } catch (error) {
    if (state.dashboardData) {
      state.dashboardData.settingsError = `Could not revoke remembered approval: ${requestError(error)}`;
    } else {
      state.errors.dashboard = `Could not revoke remembered approval: ${requestError(error)}`;
    }
    render();
  }
}

async function loadDashboard() {
  void loadBoxStatus();
  void loadStandingGrants();
  const errors = [];
  const capture = (promise) => promise.catch((error) => {
    errors.push(requestError(error));
    return null;
  });
  const [bootstrap, plugins, settings, settingsSchema, settingsRevisions] = await Promise.all([
    capture(api.get("/workbench/bootstrap")),
    capture(api.get("/workbench/plugins")),
    capture(api.get("/workbench/settings")),
    capture(api.get("/workbench/settings/schema")),
    capture(api.get("/workbench/settings/revisions")),
  ]);
  state.errors.dashboard = errors.length ? `Dashboard data unavailable: ${errors[0]}` : "";
  state.dashboardData = {
    bootstrap,
    plugins: Array.isArray(plugins?.plugins) ? plugins.plugins : [],
    settings,
    settingsSchema,
    settingsRevisions,
    standingGrants: state.standingGrants,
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
  const request = ++automationHistoryRequest;
  state.automationsHistory = { name, loading: true, error: "", data: null };
  render();
  try {
    const data = await api.get(`/workbench/automations/${encodeURIComponent(name)}/history`);
    if (request !== automationHistoryRequest || state.automationsHistory?.name !== name) return;
    state.automationsHistory = { name, loading: false, error: "", data };
  } catch (error) {
    if (request !== automationHistoryRequest || state.automationsHistory?.name !== name) return;
    state.automationsHistory = { name, loading: false, error: `Could not read the history: ${requestError(error)}`, data: null };
  }
  render();
}

async function loadHelperJobs() {
  try {
    const grid = await api.get("/workbench/roster");
    state.helperJobs = { ...state.helperJobs, grid, error: "" };
  } catch (error) {
    state.helperJobs = { ...state.helperJobs, grid: null, error: `Faraday could not read the helpers: ${requestError(error)}` };
  }
  render();
}

async function saveHelperJobs(body, notice, undo) {
  state.helperJobs = { ...state.helperJobs, busy: true };
  render();
  try {
    const payload = await api.post("/workbench/roster", body);
    const warnings = Array.isArray(payload?.saved?.warnings) ? payload.saved.warnings : [];
    state.helperJobs = { ...state.helperJobs, grid: payload, busy: false, error: "", notice: [notice, ...warnings].join(" "), undo };
  } catch (error) {
    state.helperJobs = { ...state.helperJobs, busy: false, notice: `Not saved: ${requestError(error)}`, undo: null };
  }
  render();
}

function helperJobsAction(target) {
  const action = target.dataset.action;
  const view = state.helperJobs;
  if (action === "hj-tab") {
    state.helperJobs = { ...view, tab: target.dataset.hjTab === "jobs" ? "jobs" : "positions" };
    if (state.helperJobs.tab === "jobs" && !view.grid) void loadHelperJobs();
    render();
    return;
  }
  if (action === "hj-job") {
    state.helperJobs = { ...view, job: String(target.dataset.role || "") };
    render();
    return;
  }
  if (view.busy || !view.grid) return;
  if (action === "hj-undo") {
    if (view.undo) void saveHelperJobs(view.undo, "Put back.", null);
    return;
  }
  const role = String(target.dataset.role || "");
  const body = saveBody(view.grid, { action, role, helper: String(target.dataset.helper || ""), dir: Number(target.dataset.dir || 0) });
  if (!body) return;
  const label = (view.grid.roles || []).find((row) => row.role === role)?.label || role;
  const notice = body.reset ? `${label}: back to Faraday's default.` : `${label}: ${body.helpers.join(", ") || "nobody"}.`;
  void saveHelperJobs(body, notice, undoBody(view.grid, role));
}

async function loadTeam() {
  try {
    const payload = await api.get("/workbench/team");
    state.teamTree = payload?.tree || null;
    state.teamError = "";
  } catch (error) {
    state.teamTree = null;
    state.teamError = `Faraday could not read the team tree: ${requestError(error)}`;
  }
  void loadTeamAdvice();
  if (state.modelCatalogue.length === 0) void loadModels();
  render();
}

function openTeamPanel(position) {
  state.teamSelected = position;
  if (state.modelCatalogue.length === 0) void loadModels();
  render();
  root.querySelector(".fa-team-panel button[data-action=\"tt-close\"]")?.focus?.();
}

function closeTeamPanel() {
  const position = state.teamSelected;
  state.teamSelected = "";
  render();
  for (const card of root.querySelectorAll('[data-action="tt-open"]')) {
    if (card.dataset.position === position) card.focus();
  }
}

async function loadTeamAdvice() {
  try {
    const payload = await api.get("/workbench/team/advice");
    state.teamAdvice = Array.isArray(payload?.advice) ? payload.advice : [];
  } catch {
    state.teamAdvice = [];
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

// Dashboard -> System Refresh: probe accounts and model lists now. Nothing is cached here.
async function refreshSystem() {
  if (state.systemChecksBusy) return;
  state.systemChecksBusy = true;
  state.systemChecksError = "";
  state.systemFixPlan = null;
  render();
  try {
    const payload = await api.post("/workbench/system/refresh", {}, { timeoutMs: 60000 });
    state.systemChecks = payload && typeof payload === "object" ? payload : null;
    if (payload?.setup) state.setup = payload.setup;
  } catch (error) {
    state.systemChecksError = `The live check did not finish: ${requestError(error)}`;
  } finally {
    state.systemChecksBusy = false;
    render();
  }
}

async function planSystemFix(id) {
  if (state.systemChecksBusy) return;
  state.systemChecksBusy = true;
  state.systemFixBusyId = id;
  state.systemChecksError = "";
  render();
  try {
    const plan = await api.post("/workbench/system/fix-plan", { id });
    if (plan && plan.ok) state.systemFixPlan = plan;
    else state.systemChecksError = String(plan?.reason || "There is no automatic fix for this warning.");
  } catch (error) {
    state.systemChecksError = `Could not work out the fix: ${requestError(error)}`;
  } finally {
    state.systemChecksBusy = false;
    state.systemFixBusyId = "";
    render();
  }
}

async function runSystemFix(id) {
  if (state.systemChecksBusy) return;
  state.systemChecksBusy = true;
  state.systemFixBusyId = id;
  state.systemChecksError = "";
  render();
  try {
    const result = await api.post("/workbench/system/fix", { id, confirm: true }, { timeoutMs: 60000 });
    if (result && result.ok) {
      state.systemChecks = { ...(state.systemChecks || {}), checks: result.checks, at: result.at };
      if (result.setup) state.setup = result.setup;
      state.systemFixPlan = null;
    } else {
      state.systemChecksError = String(result?.reason || "The fix did not run.");
    }
  } catch (error) {
    state.systemChecksError = `The fix did not run: ${requestError(error)}`;
  } finally {
    state.systemChecksBusy = false;
    state.systemFixBusyId = "";
    render();
  }
}

// Provider usage: free sources are read on open. A paid check runs only from its own Refresh button.
async function refreshUsageProvider(provider) {
  if (!provider || state.usageHubBusy) return;
  state.usageHubBusy = provider;
  render();
  try {
    const payload = await api.post("/workbench/usage/refresh", { provider }, { timeoutMs: 90000 });
    if (payload && payload.rows) state.usageHub = payload;
    else await loadUsageHub();
  } catch (error) {
    state.usageHubError = `That check did not finish: ${requestError(error)}`;
  } finally {
    state.usageHubBusy = "";
    render();
  }
}

// Usage monitor: Check now reads every connected provider's usage page once. No tokens are spent.
async function checkUsageNow() {
  if (state.usageHubBusy) return;
  state.usageHubBusy = "monitor";
  render();
  try {
    const payload = await api.post("/workbench/usage/check", {}, { timeoutMs: 90000 });
    if (payload && payload.rows) state.usageHub = payload;
    else if (payload && payload.reason) state.usageHubError = String(payload.reason);
    else await loadUsageHub();
  } catch (error) {
    state.usageHubError = `That check did not finish: ${requestError(error)}`;
  } finally {
    state.usageHubBusy = "";
    render();
  }
}

async function loadUsageHub() {
  try {
    state.usageHub = await api.get("/workbench/usage");
    state.usageHubError = "";
  } catch (error) {
    state.usageHubError = `Provider usage could not be read: ${requestError(error)}`;
  }
  render();
}

let sitesOverviewRequest = 0;
async function loadDashboardSites() {
  const reqId = ++sitesOverviewRequest;
  state.sitesError = "";
  try {
    const payload = await api.get("/workbench/sites");
    if (reqId !== sitesOverviewRequest) return;
    state.sitesData = payload;
  } catch (error) {
    if (reqId !== sitesOverviewRequest) return;
    state.sitesError = `Could not load websites & live serves: ${requestError(error)}`;
  }
  render();
}

function bindStudioPaletteDrag(container) {
  if (!container) return;
  for (const btn of container.querySelectorAll?.("[data-drag-block]") || []) {
    if (btn.__faDragBound) continue;
    btn.__faDragBound = true;
    btn.addEventListener("dragstart", (event) => {
      const id = btn.dataset?.dragBlock || "";
      const blk = STUDIO_BLOCKS.find((item) => item.id === id);
      if (!blk || !event.dataTransfer) return;
      event.dataTransfer.effectAllowed = "copy";
      event.dataTransfer.setData("application/x-faraday-block-html", blk.html);
    });
  }
}

function sendStudioCommand(payload) {
  const frame = root?.querySelector?.("#fa-studio-canvas");
  frame?.contentWindow?.postMessage?.({ type: "fa-studio-command", ...payload }, "*");
}

function syncStudioInspectorDom() {
  if (state.activeModal !== "site-studio" || !state.siteStudio || !root) return;
  const saveBtn = root.querySelector?.('[data-action="studio-save"]');
  if (saveBtn) {
    saveBtn.textContent = state.siteStudio.saving
      ? "Saving…"
      : state.siteStudio.dirty
        ? "Save Changes *"
        : "Save Changes";
  }
  const undoBtn = root.querySelector?.('[data-action="studio-undo"]');
  if (undoBtn) {
    undoBtn.disabled = !(state.siteStudio.history || []).length;
  }
  const inspectorBody = root.querySelector?.(".fa-studio-inspector-body");
  const inspector = root.querySelector?.(".fa-studio-inspector");
  if (!inspectorBody && !inspector) return;
  import("./components/site-studio.js").then(({ renderSiteStudioModal }) => {
    const html = renderSiteStudioModal(state.siteStudio);
    if (!html || typeof globalThis.DOMParser === "undefined") return;
    const parsed = new globalThis.DOMParser().parseFromString(html, "text/html");
    const nextBody = inspectorBody ? parsed.querySelector(".fa-studio-inspector-body") : null;
    if (nextBody && inspectorBody.isConnected) {
      inspectorBody.innerHTML = nextBody.innerHTML;
      return;
    }
    const nextInspector = inspector ? parsed.querySelector(".fa-studio-inspector") : null;
    if (nextInspector && inspector.isConnected) {
      inspector.innerHTML = nextInspector.innerHTML;
    }
  }).catch(() => {});
}

async function openSiteStudio(sitePath, triggerEl = null) {
  const card = (state.sitesData?.sites || []).find((s) => s.path === sitePath) || { path: sitePath, name: sitePath.split("/").pop() || "Site" };
  state.siteStudio = {
    project: sitePath,
    name: card.name,
    site: card,
    mode: "design",
    viewport: "desktop",
    loading: true,
    error: "",
    found: false,
    entry: "",
    html: "",
    cssFile: "",
    css: "",
    devServer: card.dev_server || null,
    selected: null,
    history: [],
    dirty: false,
    dirtyColor: false,
    dirtyBg: false,
    saving: false,
    saveError: "",
    notice: "",
    prompt: "",
    promptBusy: false,
    promptStatus: "",
    promptError: "",
    live: null,
    stage: null,
  };
  openModal("site-studio", triggerEl);
  try {
    let stage = null;
    try {
      const info = await api.get("/workbench/sites/stage", { project: sitePath });
      if (info?.ok) stage = { active: Boolean(info.active), branch: String(info.branch || ""), path: String(info.path || ""), review: null, confirm: "", busy: false, error: "" };
    } catch {
      stage = null; // not a git folder: the studio simply offers no staging
    }
    const page = await api.get("/workbench/sites/page", stage?.active ? { project: sitePath, staging: "1" } : { project: sitePath });
    let live = null;
    if (!page?.found) {
      try {
        live = await api.get("/workbench/sites/live", { project: sitePath });
      } catch (error) {
        live = { found: false, note: `The live page could not be read: ${requestError(error)}` };
      }
    }
    if (state.activeModal !== "site-studio" || state.siteStudio?.project !== sitePath) return;
    state.siteStudio = {
      ...state.siteStudio,
      live,
      stage,
      loading: false,
      found: Boolean(page?.found),
      name: String(page?.name || state.siteStudio.name),
      entry: String(page?.entry || ""),
      html: String(page?.html || ""),
      cssFile: String(page?.css_file || ""),
      css: String(page?.css || ""),
      inlinedCss: String(page?.inlined_css || ""),
      branch: String(page?.branch || ""),
      devServer: page?.dev_server || state.siteStudio.devServer,
      selected: null,
      history: [],
      dirty: false,
    };
  } catch (error) {
    if (state.activeModal !== "site-studio" || state.siteStudio?.project !== sitePath) return;
    state.siteStudio = { ...state.siteStudio, loading: false, error: requestError(error) };
  }
  render();
}

async function reloadStudioPage(studio) {
  const staging = studio.stage?.active;
  const fresh = await api.get("/workbench/sites/page", staging ? { project: studio.project, staging: "1" } : { project: studio.project });
  studio.found = Boolean(fresh?.found);
  studio.entry = String(fresh?.entry || studio.entry);
  studio.html = String(fresh?.html || "");
  studio.cssFile = String(fresh?.css_file || "");
  studio.css = String(fresh?.css || "");
  studio.selected = null;
  studio.dirty = false;
}

async function studioStage(action) {
  const studio = state.siteStudio;
  if (!studio || !studio.stage || studio.stage.busy) return;
  const stage = studio.stage;
  stage.busy = true;
  stage.error = "";
  render();
  try {
    if (action === "start") {
      const info = await api.post("/workbench/sites/stage/start", { project: studio.project });
      Object.assign(stage, { active: true, branch: String(info?.branch || ""), path: String(info?.path || ""), review: null, confirm: "" });
      await reloadStudioPage(studio);
      studio.notice = "Staging branch started. Changes go there; the live site is not changed.";
    } else if (action === "review") {
      if (studio.dirty) await saveSiteStudio();
      const diff = await api.get("/workbench/sites/stage", { project: studio.project, diff: "1" });
      stage.review = { files: diff?.files || [], diff: String(diff?.diff || ""), digest: String(diff?.digest || "") };
      stage.confirm = "";
    } else if (action === "discard") {
      if (typeof globalThis.confirm === "function" && !globalThis.confirm("Discard the staging branch? The changes made there are removed. The live site is not touched.")) return;
      await api.post("/workbench/sites/stage/discard", { project: studio.project });
      Object.assign(stage, { active: false, branch: "", path: "", review: null, confirm: "" });
      await reloadStudioPage(studio);
      studio.notice = "Staging branch discarded. The live site was not changed.";
    } else if (action === "merge") {
      if (!stage.review?.digest) {
        stage.error = "Review the diff first. Nothing was merged.";
        return;
      }
      if (typeof globalThis.confirm === "function" && !globalThis.confirm("Merge these staging changes into the live folder? Nothing is pushed to any remote.")) {
        return;
      }
      const done = await api.post("/workbench/sites/stage/merge", { project: studio.project, digest: stage.review.digest, confirm: true });
      Object.assign(stage, { active: false, branch: "", path: "", review: null, confirm: "" });
      await reloadStudioPage(studio);
      studio.notice = `Merged into the live folder${done?.commit ? ` (${String(done.commit).slice(0, 7)})` : ""}. Nothing was pushed to any remote.`;
      void loadDashboardSites();
    }
  } catch (error) {
    stage.error = requestError(error);
  } finally {
    stage.busy = false;
    render();
  }
}

async function saveSiteRename() {
  const rename = state.siteRename;
  if (!rename || rename.busy) return;
  rename.busy = true;
  render();
  try {
    await api.post("/workbench/sites/rename", { project: rename.path, name: rename.value });
    state.siteRename = null;
    await loadDashboardSites();
  } catch (error) {
    rename.busy = false;
    rename.error = requestError(error);
    render();
  }
}

async function saveSiteStudio() {
  const studio = state.siteStudio;
  if (!studio || studio.saving || !studio.found) return;
  studio.saving = true;
  studio.saveError = "";
  studio.notice = "";
  render();
  try {
    const cleanHtml = stripDesignerHtml(studio.html || "");
    const payload = await api.post("/workbench/sites/save", {
      project: studio.project,
      entry: studio.entry || "index.html",
      html: cleanHtml,
      ...(studio.stage?.active ? { staging: true } : {}),
      ...(studio.cssFile ? { css_file: studio.cssFile, css: studio.css || "" } : {}),
    });
    studio.html = cleanHtml;
    studio.dirty = false;
    const branchNote = payload?.branch ? ` on branch ${payload.branch}` : "";
    const checksNote = Array.isArray(payload?.checks) && payload.checks.length
      ? ` · ${payload.checks.filter((c) => c.ok).length}/${payload.checks.length} checks passed`
      : "";
    studio.notice = `Saved ${(payload?.saved_files || [studio.entry || "index.html"]).join(", ")}${branchNote}${checksNote}`;
    void loadDashboardSites();
    if (state.route.project === studio.project) void loadPreview(false);
  } catch (error) {
    studio.saveError = requestError(error);
  } finally {
    studio.saving = false;
    render();
  }
}

async function submitStudioPrompt() {
  const studio = state.siteStudio;
  if (!studio || studio.promptBusy) return;
  const prompt = String(root?.querySelector?.("#fa-studio-prompt")?.value ?? studio.prompt ?? "").trim();
  if (!prompt) {
    studio.promptError = "Write what you would like Faraday to change on this site.";
    render();
    return;
  }
  studio.prompt = prompt;
  studio.promptBusy = true;
  studio.promptError = "";
  studio.promptStatus = "Connecting site workspace…";
  studio.notice = "";
  render();
  try {
    // On a staging branch the run works inside the staging folder, so the live folder is not touched.
    const opened = studio.stage?.active && studio.stage.path
      ? { ...(await api.post("/workbench/projects", { path: studio.stage.path })), project: studio.stage.path }
      : await api.post("/workbench/sites/open", { project: studio.project, name: studio.site?.name || studio.name });
    if (Array.isArray(opened?.projects)) state.projects = opened.projects;
    const projectPath = String(opened?.project || studio.project);
    studio.promptStatus = "Starting Faraday run…";
    render();
    const run = await api.post("/workbench/runs", buildRunRequest({
      prompt,
      workspace: projectPath,
      route: selectedRoute(projectPath),
      worktree: "off",
    }), { timeoutMs: 150000 });
    const runId = String(run?.run_id || "");
    if (!runId) throw new Error("Faraday could not start this site update.");
    for (let tick = 0; tick < 180; tick += 1) {
      await new Promise((resolve) => globalThis.setTimeout(resolve, 900));
      if (state.activeModal !== "site-studio") return;
      const detail = await api.get(`/workbench/runs/${encodeURIComponent(runId)}`);
      const run = detail?.run || detail;
      const status = String(run?.status || "");
      studio.promptStatus = status === "done"
        ? "Finished! Reloading site preview…"
        : status === "awaiting_approval"
          ? "Needs approval — click Open in Builder to review and allow."
          : `Working (${status || "running"})…`;
      if (!isActiveRunStatus(status)) {
        if (status === "failed" || status === "cancelled" || status === "rejected") {
          studio.promptError = String(run?.error || run?.reason || `Run ended (${status}).`);
        }
        break;
      }
    }
    const fresh = await api.get("/workbench/sites/page", studio.stage?.active ? { project: studio.project, staging: "1" } : { project: projectPath });
    if (state.activeModal === "site-studio" && state.siteStudio?.project === studio.project) {
      studio.found = Boolean(fresh?.found);
      studio.entry = String(fresh?.entry || studio.entry);
      studio.html = String(fresh?.html || studio.html);
      studio.cssFile = String(fresh?.css_file || studio.cssFile);
      studio.css = String(fresh?.css || studio.css);
      studio.selected = null;
      studio.dirty = false;
      studio.notice = "Updated site reloaded from disk.";
    }
    void loadDashboardSites();
  } catch (error) {
    studio.promptError = requestError(error);
  } finally {
    studio.promptBusy = false;
    render();
  }
}

globalThis.addEventListener?.("message", (event) => {
  if (state.activeModal !== "site-studio" || !state.siteStudio) return;
  const frame = root?.querySelector?.("#fa-studio-canvas");
  if (!frame?.contentWindow || event.source !== frame.contentWindow) return;
  const msg = event.data;
  if (!msg || typeof msg !== "object") return;
  if (msg.type === "fa-studio-select") {
    state.siteStudio.selected = msg;
    state.siteStudio.dirtyColor = false;
    state.siteStudio.dirtyBg = false;
    syncStudioInspectorDom();
  } else if (msg.type === "fa-studio-clear-select") {
    state.siteStudio.selected = null;
    state.siteStudio.dirtyColor = false;
    state.siteStudio.dirtyBg = false;
    syncStudioInspectorDom();
  } else if (msg.type === "fa-studio-sync" && typeof msg.html === "string") {
    const cleaned = stripDesignerHtml(msg.html);
    if (cleaned !== state.siteStudio.html) {
      state.siteStudio.history = [...(state.siteStudio.history || []).slice(-24), state.siteStudio.html];
      state.siteStudio.html = cleaned;
      state.siteStudio.dirty = true;
    }
    syncStudioInspectorDom();
  }
});

async function loadJobs() {
  try {
    const res = await api.get("/workbench/jobs");
    state.jobsData = res;
    state.errors.jobs = "";
  } catch (error) {
    state.errors.jobs = `Jobs unavailable: ${requestError(error)}`;
  }
  render();
}

// Each Dashboard section loads only what it shows.
function loadDashboardSection(section) {
  if (section === "automations") {
    void loadAutomations();
    void loadJobs();
    if (state.modelCatalogue.length === 0) void loadModels();
  } else if (section === "deploy") {
    void loadProjects();
    void loadDevices();
  } else if (section === "team") {
    void loadTeam();
    if (state.helperJobs.tab === "jobs") void loadHelperJobs();
  } else if (section === "system") {
    void loadSnapshot();
    void loadSetup();
    if (!state.systemChecks) void refreshSystem();
    if (state.systemSubtab === "logs") void wbCtl.loadLogs(state.wbLogsUnit);
  } else if (section === "usage") {
    void loadDashboard();
    void loadQuotas();
    void loadUsageHub();
  } else if (wbCtl.handles(section)) {
    void wbCtl.loadSection(section);
  } else {
    void loadSnapshot();
    void loadSetup();
    void loadAutomations();
    void loadDevices();
    void loadDashboardSites();
  }
}

function applyLegacyRouteRedirect(route) {
  if (route?.systemSubtab) {
    state.systemSubtab = route.systemSubtab;
    state.route = { tab: "dashboard", project: "", section: "system" };
    if (globalThis.history?.replaceState) {
      globalThis.history.replaceState(null, "", "#/dashboard/system");
    } else if (globalThis.location) {
      globalThis.location.hash = "#/dashboard/system";
    }
    return true;
  }
  if (!route?.settingsTab) return false;
  state.settingsTab = route.settingsTab;
  state.activeModal = "settings";
  state.route = { tab: "dashboard", project: "", section: route.section || "overview" };
  if (globalThis.history?.replaceState) {
    globalThis.history.replaceState(null, "", "#/dashboard");
  } else if (globalThis.location) {
    globalThis.location.hash = "#/dashboard";
  }
  void loadDashboard();
  void loadQuotas();
  return true;
}

function openDashboard(section) {
  if (state.activeModal && !closeActiveModal()) return;
  // A new address loads through the hashchange handler; the same one reloads here.
  if (!navigate({ tab: "dashboard", project: "", section })) loadDashboardSection(section);
  if (section === "automations" && state.modelCatalogue.length === 0) void loadModels();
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

const chatCtl = createChatController({
  state,
  api,
  render: () => render(),
  navigate: (route) => navigate(route),
  describe: (error) => requestError(error),
});

const wbCtl = createDashboardWorkbenchController({
  root,
  state,
  api,
  render: () => render(),
  describe: (error) => requestError(error),
  loadSnapshot,
});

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
  setProjectBusy(active.project, false);
  state.activeRun = null;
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
    const runBanner = payload?.run?.route_banner ?? payload?.run?.routeBanner;
    const runExplanation = payload?.run?.route_explanation ?? payload?.run?.routeExplanation;
    next[index] = {
      ...next[index],
      status: terminalTurnStatus(status),
      reason: status === "failed" ? terminalNote(status, reason) : String(next[index].reason || ""),
      ...(runBanner !== undefined && !next[index].routeBanner ? { routeBanner: String(runBanner ?? "") } : {}),
      ...(runExplanation !== undefined && !next[index].routeExplanation ? { routeExplanation: runExplanation } : {}),
    };
    state.turnsByProject[active.project] = status === "cancelled" ? markPendingApprovalsCancelled(next, "Stopped.") : next;
  }
  if (state.route.project === active.project) {
    state.errors.chat = status === "failed" ? terminalNote(status, reason) : "";
  }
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

function patchDeltaTurn(active, { forceBottom = false } = {}) {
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
    if (forceBottom || nearBottom(conv)) conv.scrollTop = conv.scrollHeight;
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
  const kind = String(event.kind || "");
  const runId = String(event.run_id || event.data?.run_id || active.id || "");
  const prevTurns = state.turnsByProject[active.project] || [];
  const prevTurn = prevTurns.find((item) => item && (item.id === runId || item.runId === runId));
  const hadText = Boolean(String(prevTurn?.text || ""));

  const nextTurns = applyRunEvent(prevTurns, event);
  state.turnsByProject[active.project] = nextTurns;
  const nextTurn = nextTurns.find((item) => item && (item.id === runId || item.runId === runId));
  const hasText = Boolean(String(nextTurn?.text || ""));
  const firstModelText = !hadText && hasText && (kind === "run.delta" || TERMINAL_BUILD_EVENT_KINDS.has(kind));

  if (kind === "run.tool") showTutorTip("first_tools");
  if (kind === "run.approval" && event.data?.status === "pending") showTutorTip("first_approval");
  if (kind === "run.delta" && patchDeltaTurn(active, { forceBottom: firstModelText })) return;
  if (firstModelText) forceChatBottom = true;
  if (TERMINAL_BUILD_EVENT_KINDS.has(kind)) {
    const status = kind === "run.failed" ? "failed" : kind === "run.cancelled" ? "cancelled" : "succeeded";
    if (status === "cancelled") {
      state.turnsByProject[active.project] = markPendingApprovalsCancelled(state.turnsByProject[active.project], "Stopped.");
    }
    if (state.route.project === active.project) {
      state.errors.chat = status === "failed" ? friendlyRunError(event.data?.reason || "Faraday could not finish.") : "";
    }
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
  if (active.stopped || state.activeRun !== active || active.stream) return;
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
  const seq = (reattachSeqByProject[project] = (reattachSeqByProject[project] || 0) + 1);
  try {
    // A chat's runs live in its own folder, which is only asked for once it has run something.
    const workspace = isChatKey(project)
      ? (chatCtl.find(project.slice(5))?.session_id ? await chatCtl.workspaceOf(project) : "")
      : project;
    if (!workspace) return;
    const payload = await api.get("/workbench/runs", { workspace, limit: 5 });
    if (reattachSeqByProject[project] !== seq || state.route.project !== project || state.activeRun?.project === project) return;
    const runs = Array.isArray(payload?.runs) ? payload.runs : Array.isArray(payload?.recent_runs) ? payload.recent_runs : [];
    const picked = pickActiveRun(runs, workspace);
    if (!picked) return;
    let detail = { run: picked, events: [] };
    try {
      detail = await api.get(`/workbench/runs/${encodeURIComponent(picked.id)}`);
    } catch {
      detail = { run: picked, events: [] };
    }
    if (reattachSeqByProject[project] !== seq || state.route.project !== project || state.activeRun?.project === project) return;
    const turn = turnFromRun(detail);
    const status = String(detail?.run?.status || picked.status || "").toLowerCase();
    const known = state.turnsByProject[project] || [];
    if (known.length && !isActiveRunStatus(status)) return;
    state.turnsByProject[project] = mergeReattachedTurn(known, turn);
    if (isActiveRunStatus(status)) {
      setProjectBusy(project, true);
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
    setProjectBusy(project, false);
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
    if (state.activeRun === active && !active.stopped) {
      let turns = state.turnsByProject[active.project] || [];
      if (Array.isArray(payload.approvals)) {
        turns = mergeRunApprovals(turns, payload.approvals, active.id);
      }
      const runBanner = payload?.run?.route_banner ?? payload?.run?.routeBanner;
      const runExplanation = payload?.run?.route_explanation ?? payload?.run?.routeExplanation;
      if (runBanner !== undefined || runExplanation !== undefined) {
        turns = turns.map((item) => {
          if (!item || (item.id !== active.id && item.runId !== active.id)) return item;
          return {
            ...item,
            ...(runBanner !== undefined && !item.routeBanner ? { routeBanner: String(runBanner ?? "") } : {}),
            ...(runExplanation !== undefined && !item.routeExplanation ? { routeExplanation: runExplanation } : {}),
          };
        });
      }
      state.turnsByProject[active.project] = turns;
      render();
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
      const draft = currentDraft("");
      path = await startChat("");
      if (draft) setDraft(draft, path);
    } catch (error) {
      state.errors.chat = friendlyCreateError(error);
      render();
      return;
    }
  }
  const attachTo = await resolveProjectWorkspace(path);
  for (const file of Array.from(files)) {
    const name = String(file?.name || "");
    if (!/\.(png|jpe?g|webp)$/i.test(name)) continue;
    try {
      const dataBase64 = await fileToBase64(file);
      const payload = await api.post("/workbench/projects/attach", {
        project: attachTo,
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
      const draft = currentDraft("");
      path = await startChat("");
      if (draft) setDraft(draft, path);
    } catch (error) {
      state.errors.chat = friendlyCreateError(error);
      render();
      return;
    }
  }
  const attachTo = await resolveProjectWorkspace(path);
  for (const file of Array.from(files)) {
    const name = String(file?.name || "");
    if (/\.(png|jpe?g|webp)$/i.test(name)) {
      await attachImageFiles([file]);
      continue;
    }
    try {
      const dataBase64 = await fileToBase64(file);
      const payload = await api.post("/workbench/projects/attach-file", {
        project: attachTo,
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
    const workspace = await resolveProjectWorkspace(path);
    if (request !== state.contextFileRequest || path !== String(state.route.project || "")) return;
    const payload = await api.get("/workbench/projects/files", { project: workspace, q: query, limit: 50 });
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
  if (state.creating) return;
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
      // A message on the landing page starts a chat. Projects are made on purpose.
      path = await startChat(nameSeed.replace(/\s+/g, " ").trim().slice(0, 60));
      // The model and route picked on the landing page belong to the chat this message just created.
      if (state.modelByProject[""]) {
        state.modelByProject[path] = state.modelByProject[""];
        if (state.providersByProject[""]) state.providersByProject[path] = state.providersByProject[""];
        saveModelPrefs();
      }
      if (state.routeChoicesByProject[""]) {
        state.routeChoicesByProject[path] = state.routeChoicesByProject[""];
        saveRouteChoice(path, state.routeChoicesByProject[path]);
      }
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
  if (isProjectBusy(path)) {
    await talkToRun(path, prompt, rawDraft);
    return;
  }
  const turns = state.turnsByProject[path] || [];
  const previousSession = [...turns].reverse().find((item) => item?.sessionId)?.sessionId
    || (isChatKey(path) ? String(chatCtl.find(path.slice(5))?.session_id || "") : "");
  setDraft("", path);
  setProjectBusy(path, true);
  state.errors.chat = "";
  state.treeChoice = null;
  state.activeCopy = null;
  render();
  try {
    const workspace = await resolveProjectWorkspace(path);
    const payload = await api.post(
      "/workbench/runs",
      buildRunRequest({
        prompt,
        workspace,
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
    if (isChatKey(path) && payload.session_id) void chatCtl.remember(path, { session_id: String(payload.session_id) });
    state.attachedImagesByProject[path] = [];
    state.contextItemsByProject[path] = [];
    state.untilByProject[path] = "";
    state.untilOpen = false;
    delete state.planBuildByProject[path];
    state.turnsByProject[path] = [
      ...(state.turnsByProject[path] || turns),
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
        ...(payload.route_banner !== undefined || payload.routeBanner !== undefined
          ? { routeBanner: String(payload.route_banner ?? payload.routeBanner ?? "") }
          : {}),
        ...(payload.route_explanation !== undefined || payload.routeExplanation !== undefined
          ? { routeExplanation: payload.route_explanation ?? payload.routeExplanation }
          : {}),
      },
    ];
    if (state.route.project !== path) {
      setProjectBusy(path, false);
      render();
      return;
    }
    forceChatBottom = true;
    const active = { id: runId, project: path, seenEvents: new Set(), stream: null, poll: null, stopped: false };
    state.activeRun = active;
    render();
    await loadBuildRun(active);
  } catch (error) {
    setProjectBusy(path, false);
    setDraft(rawDraft, path);
    if (error?.code === "worktree_choice") state.treeChoice = { project: path, message: requestError(error) };
    else if (state.route.project === path) state.errors.chat = friendlyRunError(error);
    render();
  }
}

async function extendAndRetry(runId) {
  const path = String(state.route.project || "");
  const turns = state.turnsByProject[path] || [];
  const failed = turns.find((item) => item?.runId === runId && item.extend);
  if (state.extending) return;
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
  if (failed && !isProjectBusy(path)) {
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

function findPendingApprovalDigest(runId, approvalId) {
  for (const turns of Object.values(state.turnsByProject)) {
    for (const turn of Array.isArray(turns) ? turns : []) {
      if (runId && turn?.id !== runId && turn?.runId !== runId) continue;
      const match = (Array.isArray(turn?.approvals) ? turn.approvals : [])
        .find((a) => String(a?.id || a?.approval_id || "") === String(approvalId));
      if (match?.action_digest) return String(match.action_digest);
    }
  }
  return "";
}

async function refreshRunDetails(runId) {
  if (!runId) return;
  if (state.activeRun && state.activeRun.id === runId) {
    await loadBuildRun(state.activeRun);
    return;
  }
  const path = String(state.route.project || "");
  if (!path) return;
  try {
    const detail = await api.get(`/workbench/runs/${encodeURIComponent(runId)}`);
    const turn = turnFromRun(detail);
    state.turnsByProject[path] = mergeReattachedTurn(state.turnsByProject[path] || [], turn);
    render();
  } catch {
    // Keep existing alert visible.
  }
}

function handleApprovalError(error, runId, fallbackPrefix = "Could not answer") {
  if (error?.status === 409 || error?.code === "digest_mismatch") {
    state.errors.chat = "This action changed since approval was requested — please review the updated details.";
    void refreshRunDetails(runId);
    return;
  }
  state.errors.chat = `${fallbackPrefix}: ${requestError(error)}`;
}

function settleQuestion(runId, approvalId, body) {
  return pressOnce(`answer:${approvalId}`, () => settleQuestionNow(runId, approvalId, body));
}

async function settleQuestionNow(runId, approvalId, body) {
  if (!runId || !approvalId) return;
  const payloadBody = body && typeof body === "object" ? { ...body } : {};
  if (!payloadBody.action_digest) {
    const digest = findPendingApprovalDigest(runId, approvalId);
    if (digest) payloadBody.action_digest = digest;
  }
  try {
    await api.post(`/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`, payloadBody);
    state.errors.chat = "";
  } catch (error) {
    handleApprovalError(error, runId, "Could not answer");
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
      if (Array.isArray(saved.favorites)) {
        state.modelFavorites = saved.favorites.map((id) => String(id || "")).filter(Boolean);
      }
    }
  } catch {
    // A broken preference is no reason not to start; Auto still works.
  }
}

function saveModelPrefs() {
  try {
    localStorage.setItem(
      MODEL_PREFS_KEY,
      JSON.stringify({
        models: state.modelByProject,
        providers: state.providersByProject,
        favorites: Array.isArray(state.modelFavorites) ? state.modelFavorites : [],
      })
    );
  } catch {
    // Storage may be full or refused; the choice still applies to this page.
  }
}

function pickFavoriteModelByIndex(index) {
  const favIds = Array.isArray(state.modelFavorites) ? state.modelFavorites : [];
  if (!favIds.length || index < 0 || index > 3) return false;
  const favSet = new Set(favIds);
  const path = String(state.route.project || "");
  const allowedProviders = new Set(Array.isArray(state.providersByProject?.[path]) ? state.providersByProject[path].map(String) : []);
  const providerOn = (pid) => allowedProviders.size === 0 || allowedProviders.has(pid);
  const orderedFavs = [];
  for (const p of Array.isArray(state.modelCatalogue) ? state.modelCatalogue : []) {
    const pid = String(p?.id || "local");
    const pAvail = p?.available !== false;
    for (const m of Array.isArray(p?.models) ? p.models : []) {
      const mid = String(m?.id || m?.model || "");
      if (!mid || !favSet.has(mid)) continue;
      orderedFavs.push({ id: mid, providerId: pid, available: pAvail && m?.available !== false && providerOn(pid) });
    }
  }
  const picked = orderedFavs[index] || (favIds[index]
    ? { id: String(favIds[index]), providerId: String(favIds[index]).split(":")[0], available: true }
    : null);
  if (!picked || !picked.available) return false;
  state.modelByProject[path] = picked.id;
  if (picked.providerId) state.providersByProject[path] = [picked.providerId];
  state.modelBoxOpen = false;
  saveModelPrefs();
  render();
  return true;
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
    try {
      state.remoteStatus = await api.get("/workbench/remote/status");
    } catch (_) {
      /* remote status is optional */
    }
  } catch (error) {
    state.devicesError = `Could not read devices: ${requestError(error)}`;
  } finally {
    state.devicesBusy = false;
    render();
  }
}

async function loadApiKeys() {
  try {
    state.apiKeys = await api.get("/workbench/keys");
    state.keysError = "";
  } catch (error) {
    state.keysError = requestError(error);
    state.apiKeys = null;
  }
  render();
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
  if (!path || !runId || isProjectBusy(path)) return;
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

function decideBuildApproval(runId, approvalId, approved, { grantRun = false, actionDigest = "" } = {}) {
  return pressOnce(`answer:${approvalId}`, () => decideBuildApprovalNow(runId, approvalId, approved, { grantRun, actionDigest }));
}

async function decideBuildApprovalNow(runId, approvalId, approved, { grantRun = false, actionDigest = "" } = {}) {
  if (!runId || !approvalId) return;
  const digest = String(actionDigest || findPendingApprovalDigest(runId, approvalId) || "");
  const body = {
    approved,
    ...(grantRun && approved ? { grant_run: true } : {}),
    ...(digest ? { action_digest: digest } : {}),
  };
  try {
    await api.post(
      `/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`,
      body,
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
    handleApprovalError(error, runId, "Could not answer");
  }
  render();
}

function stopBuildRun() {
  return pressOnce(`stop:${state.activeRun?.id || ""}`, () => stopBuildRunNow());
}

async function stopBuildRunNow() {
  const active = state.activeRun;
  if (!active) return;
  setProjectBusy(active.project, true);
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
    const workspace = await resolveProjectWorkspace(project);
    const payload = await api.get("/workbench/diff", { project: workspace, file, run });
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

function focusNewProject(triggerEl = null) {
  state.pendingFocusNewProject = true;
  openModal("import", triggerEl);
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
  if (input?.dataset?.action === "model-picker-search") {
    state.modelPickerSearch = String(input.value || "");
    render();
    return;
  }
  if (input?.id === "auto-confirm" && state.automationsModelPreview) {
    state.automationsModelPreview.confirm = String(input.value || "");
    const button = root.querySelector('[data-action="app-automation-model-apply"]');
    if (button) button.disabled = state.automationsModelPreview.confirm.trim() !== String(state.automationsModelPreview.preview?.confirm || "") || state.automationsModelPreview.busy;
    return;
  }
  if (input?.id === "dash-settings-confirm" && state.dashboardData) {
    state.dashboardData.settingsConfirm = String(input.value || "");
    return;
  }
  if (input?.id === "tt-confirm") {
    state.teamConfirm = String(input.value || "");
    render();
    return;
  }
  if (input?.id === "fa-market-search") {
    state.marketQuery = input.value;
    state.marketGroupLimits = {};
    render();
    return;
  }
  if (input?.name === "path" && input.form?.dataset.action === "add-project") {
    state.addPath = input.value;
  }
  if (input?.name === "name" && input.form?.dataset.action === "create-project") {
    state.newName = input.value;
    if (state.errors.create && input.value.trim()) {
      state.errors.create = "";
      render();
    }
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
    void refreshProjectFiles(path, input.value);
  }
  if (input?.dataset?.siteRenameInput !== undefined && state.siteRename) {
    state.siteRename.value = input.value;
  }
  if (state.siteStudio) {
    if (input?.id === "fa-studio-html-code") {
      state.siteStudio.html = input.value;
      state.siteStudio.dirty = true;
    } else if (input?.id === "fa-studio-css-code") {
      state.siteStudio.css = input.value;
      state.siteStudio.dirty = true;
    } else if (input?.id === "fa-studio-prompt") {
      state.siteStudio.prompt = input.value;
    } else if (input?.id === "fa-studio-prop-color") {
      state.siteStudio.dirtyColor = true;
    } else if (input?.id === "fa-studio-prop-bg") {
      state.siteStudio.dirtyBg = true;
    }
  }
});

root?.addEventListener("change", (event) => {
  const target = event.target;
  if (state.siteStudio) {
    if (target?.id === "fa-studio-prop-color") {
      state.siteStudio.dirtyColor = true;
      return;
    }
    if (target?.id === "fa-studio-prop-bg") {
      state.siteStudio.dirtyBg = true;
      return;
    }
  }
  if (target?.dataset?.action === "jobs-toggle-gpu") {
    void toggleJobGpu({
      state,
      api,
      render,
      id: String(target.dataset.jobId || ""),
      countGpu: Boolean(target.checked),
      requestError,
    });
    return;
  }
  if (target?.dataset?.action === "app-automation-model") {
    const name = String(target.dataset.name || "");
    const model = String(target.value || "");
    if (!name) return;
    state.automationsNotice = "";
    state.automationsError = "";
    state.automationsModelPreview = { name, model, preview: null, confirm: "", error: "", busy: true };
    render();
    api.post("/workbench/automations/preview", { name, model }, { timeoutMs: 60000 })
      .then((preview) => {
        state.automationsModelPreview = { name, model, preview, confirm: "", error: "", busy: false };
      })
      .catch((error) => {
        state.automationsModelPreview = { name, model, preview: null, confirm: "", error: `Could not preview the change: ${requestError(error)}`, busy: false };
      })
      .finally(() => render());
    return;
  }
  if (target?.dataset?.action === "pick-model") {
    const path = String(state.route.project || "");
    state.modelByProject[path] = String(target.value || "");
    state.modelBoxOpen = false;
    saveModelPrefs();
    render();
    return;
  }
  if (target?.dataset?.action === "tt-model") {
    const position = String(target.dataset.position || "");
    const model = String(target.value || "");
    // Ignore empty value — no draft change when user selects "No model"
    if (!model) return;
    state.teamDraft = applyChange(state.teamDraft, { op: "model", position, model });
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (target?.dataset?.action === "tt-add-helper") {
    const position = String(target.dataset.position || "");
    const helper = String(target.value || "");
    if (!position || !helper) return;
    state.teamDraft = editHands(state.teamTree, state.teamDraft, position, { kind: "add", helper });
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (target?.dataset?.action === "tt-reports-to") {
    const position = String(target.dataset.position || "");
    const to = String(target.value || "");
    if (!position || !to) return;
    state.teamDraft = applyChange(state.teamDraft, { op: "reports_to", position, to });
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (target?.id === "fa-market-tool") {
    state.marketTool = target.value || "all";
    state.marketGroupLimits = {};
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
  if (event.key === "Escape" && !state.activeModal && (state.modelBoxOpen || state.routeMenuOpen || state.contextMenuOpen || state.contextEntryMode)) {
    state.modelBoxOpen = false;
    state.routeMenuOpen = false;
    state.contextMenuOpen = false;
    state.contextEntryMode = "";
    state.contextEntryValue = "";
    render();
    return;
  }
  if (event.key === "Escape" && state.teamSelected) {
    if (!state.activeModal) closeTeamPanel();
    return;
  }
  const tabEl = input?.closest?.('[role="tab"]');
  const tablistEl = tabEl?.closest?.('[role="tablist"]');
  if (tabEl && tablistEl && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
    const tabs = Array.from(tablistEl.querySelectorAll?.('[role="tab"]:not([disabled])') || []);
    const index = tabs.indexOf(tabEl);
    if (index >= 0 && tabs.length > 0) {
      event.preventDefault();
      let nextIndex = index;
      if (event.key === "ArrowRight") nextIndex = (index + 1) % tabs.length;
      else if (event.key === "ArrowLeft") nextIndex = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === "Home") nextIndex = 0;
      else if (event.key === "End") nextIndex = tabs.length - 1;
      const nextTab = tabs[nextIndex];
      if (nextTab && nextTab !== tabEl) {
        nextTab.focus?.();
        nextTab.click?.();
      }
    }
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
  if (event.key === "Escape" && !state.activeModal && (state.contextPickerOpen || Number.isInteger(state.contextMentionStart))) {
    closeProjectFilePicker();
    return;
  }
  if (input?.id === "build-prompt" && event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    input.form?.requestSubmit?.();
    return;
  }
  if (event.key === "Enter" || event.key === " ") {
    const roleBtn = input?.closest?.('[role="button"][data-action]');
    const tag = String(input?.tagName || "").toUpperCase();
    if (
      roleBtn
      && root.contains(roleBtn)
      && !["BUTTON", "A", "INPUT", "TEXTAREA", "SELECT"].includes(tag)
      && !input?.closest?.("button, a, input, textarea, select")
    ) {
      event.preventDefault();
      roleBtn.click?.();
    }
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
  if (form?.dataset.action === "jobs-build-prompt") {
    event.preventDefault();
    const prompt = String(form.elements.namedItem("prompt")?.value || "").trim();
    if (!prompt) return;
    const kind = String(form.elements.namedItem("kind")?.value || state.jobsSubtab || "side");
    const schedule = String(form.elements.namedItem("schedule")?.value || "on_demand");
    const website_url = String(form.elements.namedItem("website_url")?.value || "").trim();
    const drive_enabled = Boolean(form.elements.namedItem("drive_enabled")?.checked);
    const walkthrough_mode = Boolean(form.elements.namedItem("walkthrough_mode")?.checked);
    const observer_model = String(form.elements.namedItem("observer_model")?.value || "");
    const gate_mode = String(form.elements.namedItem("gate_mode")?.value || "shadow");
    const count_gpu = Boolean(form.elements.namedItem("count_gpu")?.checked);
    try {
      const res = await api.post("/workbench/jobs/create", {
        kind, prompt, schedule, website_url, drive_enabled, walkthrough_mode, observer_model, gate_mode, count_gpu,
      });
      state.jobsData = res;
      if (kind === "side" || kind === "day") state.jobsSubtab = kind;
      state.automationsNotice = `Created ${kind === "day" ? "Day Job" : kind === "side" ? "Side Job" : "Automation"}.`;
      form.reset();
    } catch (error) {
      state.automationsError = requestError(error);
    }
    render();
    return;
  }
  if (form?.dataset.action === "add-project-script") {
    event.preventDefault();
    const project = String(state.route.project || "");
    const name = String(form.elements.namedItem("name")?.value || "").trim();
    const cmd = String(form.elements.namedItem("cmd")?.value || "").trim();
    if (!project || !name || !cmd) return;
    state.workspaceBarBusy = true;
    render();
    try {
      const res = await api.post("/workbench/projects/scripts/add", { project, name, cmd });
      state.projectScripts = Array.isArray(res?.scripts) ? res.scripts : [];
      state.projectScriptOpen = false;
      state.workspaceBarNotice = `Added script "${name}".`;
    } catch (error) {
      state.workspaceBarNotice = requestError(error);
    } finally {
      state.workspaceBarBusy = false;
      render();
    }
    return;
  }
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
      const now = kind === "boolean"
        ? String(Boolean(el.checked))
        : kind === "list"
          ? String(el.value ?? "").split("\n").map((item) => item.trim()).filter(Boolean).join("\n")
          : String(el.value ?? "");
      if (now === String(el.dataset.dashWas ?? "")) continue;
      if (kind === "boolean") patch[path] = Boolean(el.checked);
      else if (kind === "integer") {
        const n = Number.parseInt(el.value, 10);
        if (Number.isFinite(n)) patch[path] = n;
      } else if (kind === "number") {
        const n = Number.parseFloat(el.value);
        if (Number.isFinite(n)) patch[path] = n;
      } else if (kind === "list") {
        patch[path] = now ? now.split("\n") : [];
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
  if (form?.dataset.action === "tt-add-role-form") {
    event.preventDefault();
    const position = String(form.dataset.position || "");
    if (!position) return;
    const nameEl = form.elements.namedItem("name");
    const idEl = form.elements.namedItem("id");
    const modelEl = form.elements?.namedItem?.("model")
      ?? form.elements?.model
      ?? form.querySelector?.('select.tt-model, select[data-action="tt-model"]');
    const mandateEl = form.elements.namedItem("mandate");
    const taskIdEl = form.elements.namedItem("task_id");
    const taskTextEl = form.elements.namedItem("task_text");
    const nameVal = String(nameEl?.value || "").trim();
    const idVal = String(idEl?.value || "").trim();
    if (!nameVal || !idVal) return;
    state.teamDraft = applyChange(state.teamDraft, {
      op: "add_position",
      id: idVal,
      name: nameVal,
      model: String(modelEl?.value || "none"),
      reports_to: position,
      mandate: String(mandateEl?.value || ""),
      task_id: String(taskIdEl?.value || ""),
      task_text: String(taskTextEl?.value || ""),
    });
    state.teamAddRole = "";
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (form?.dataset.action === "tt-apply-form") {
    event.preventDefault();
    const confirmInput = form.querySelector("#tt-confirm");
    const confirmValue = String(confirmInput?.value || "").trim();
    const body = applyRequest(state.teamPreview, confirmValue);
    if (!body) return;
    state.teamBusy = true;
    render();
    api.post("/workbench/team/apply", body, { timeoutMs: 30000 })
      .then((payload) => {
        state.teamDraft = { changes: [] };
        state.teamPreview = null;
        state.teamPreviewError = "";
        state.teamConfirm = "";
        state.teamNotice = (Array.isArray(payload.words) ? payload.words.join(". ") : "") + (payload.restart_needed ? " Restart needed." : "");
        void loadTeam();
      })
      .catch((error) => {
        state.teamPreviewError = requestError(error);
      })
      .finally(() => {
        state.teamBusy = false;
        render();
      });
    return;
  }
  if (form?.dataset.action === "key-save") {
    event.preventDefault();
    const keyName = String(form.dataset.key || "");
    if (!keyName || state.keysBusy) return;
    const passwordEl = form.querySelector('input[type="password"]');
    const value = String(passwordEl?.value || "");
    state.keysBusy = true;
    state.keysError = "";
    state.keysNotice = "";
    render();
    api.post("/workbench/connectors/secret", { env: keyName, value }, { timeoutMs: 15000 })
      .then(() => {
        form.reset();
        state.keyEditing = "";
        state.keysNotice = "Saved. The value is not shown again.";
        void loadApiKeys();
      })
      .catch((error) => {
        state.keysError = requestError(error);
      })
      .finally(() => {
        state.keysBusy = false;
        render();
      });
    return;
  }
  if (form?.dataset.action !== "create-project") return;
  event.preventDefault();
  if (state.creating) return;
  const input = form.elements.namedItem("name");
  const name = String(input?.value ?? "");
  if (!name.trim()) {
    state.newName = name;
    state.errors.create = "Type a project name first.";
    render();
    root.querySelector("#new-project-name")?.focus();
    return;
  }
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
  const target = clickTarget(event.target, '[data-action="remove-project"], [data-action="find-projects"], [data-action="add-found"], [data-action="focus-new-project"], [data-action="build-approve"], [data-action="toggle-plan-first"], [data-action="plan-build"], [data-action="model-box"], [data-action="toggle-model-picker"], [data-action="model-rail-pick"], [data-action="pick-composer-model"], [data-action="toggle-model-fav"], [data-action="pick-route"], [data-action="composer-route-mode"], [data-action="open-in-vscode"], [data-action="toggle-project-script"], [data-action="run-project-script"], [data-action="git-commit-push"], [data-action="open-model-shop"], [data-action="pick-shop-model"], [data-action="close-model-shop"], [data-action="toggle-provider"], [data-action="build-answer"], [data-action="build-skip"], [data-action="build-stop"], [data-action="build-extend"], [data-action="copy-code"], [data-action="revert-turn"], [data-action="copy-open"], [data-action="review-open"], [data-action="review-close"], [data-action="copy-bring"], [data-action="copy-drop"], [data-action="copy-close"], [data-action="tree-choice"], [data-action="side-tab"], [data-action="set-viewport"], [data-action="pick-template"], [data-action="refresh-preview"], [data-action="fix-preview-error"], [data-action="set-experience"], [data-action="inspect-diff"], [data-action="close-diff"], [data-action="attach-image"], [data-action="remove-attachment"], [data-action="add-context"], [data-action="context-upload"], [data-action="context-pick"], [data-action="context-link"], [data-action="context-note"], [data-action="context-entry-add"], [data-action="context-entry-cancel"], [data-action="context-file-pick"], [data-action="remove-context-item"], [data-action="starter-prompt"], [data-action="dash-apply-settings"], [data-action="dash-cancel-settings"], [data-action="dash-revert-settings"], [data-action="go-home"], [data-action="toggle-sidebar"], [data-action="open-import-modal"], [data-action="open-connections"], [data-action="open-dashboard"], [data-action="dashboard-section"], [data-action="dashboard-refresh"], [data-action="open-site-studio"], [data-action="studio-mode"], [data-action="studio-viewport"], [data-action="studio-save"], [data-action="studio-open-builder"], [data-action="studio-insert-block"], [data-action="studio-block-action"], [data-action="studio-align"], [data-action="studio-apply-props"], [data-action="studio-undo"], [data-action="studio-reload"], [data-action="studio-prompt-chip"], [data-action="studio-prompt-submit"], [data-action="open-automations"], [data-action="app-automation-run"], [data-action="app-automation-history"], [data-action="app-automation-close-history"], [data-action="app-automation-refresh"], [data-action="app-automation-toggle"], [data-action="app-automation-model"], [data-action="app-automation-model-apply"], [data-action="app-automation-model-cancel"], [data-action="jobs-subtab"], [data-action="jobs-toggle-gpu"], [data-action="job-run-now"], [data-action="job-mark-done"], [data-action="revoke-standing-grant"], [data-action="box-refresh"], [data-action="box-set-profile"], [data-action="memory-reset"], [data-action="close-connections"], [data-action="connections-tab"], [data-action="devices-start"], [data-action="devices-stop"], [data-action="devices-pair"], [data-action="devices-forget"], [data-action="devices-ping"], [data-action="devices-sites"], [data-action="devices-stop-site"], [data-action="devices-publish"], [data-action="remote-open"], [data-action="remote-close"], [data-action="remote-pair-qr"], [data-action="remote-pair-confirm"], [data-action="remote-revoke"], [data-action="remote-revoke-all"], [data-action="team-reload"], [data-action="team-preview"], [data-action="team-apply"], [data-action="team-discard"], [data-action="tt-open"], [data-action="tt-close"], [data-action="tt-chat-up"], [data-action="tt-chat-down"], [data-action="tt-chat-remove"], [data-action="tt-add-chat"], [data-action="tt-add-role"], [data-action^="hj-"], [data-action="tt-preview"], [data-action="tt-apply"], [data-action="tt-discard"], [data-action="tt-route"], [data-action="tt-use-advice"], [data-action="tt-advice-all"], [data-action="tt-up"], [data-action="tt-down"], [data-action="tt-remove"], [data-action="toggle-dev-tools"], [data-action="open-advanced-skills"], [data-action="market-view-filter"], [data-action="sync-memory-export"], [data-action="open-addon-tab"], [data-action="addon-feature"], [data-action="signin-open"], [data-action="signin-pick"], [data-action="signin-back"], [data-action="signin-next"], [data-action="signin-terminal"], [data-action="signin-check"], [data-action="signin-refresh"], [data-action="open-usage"], [data-action="open-settings"], [data-action="settings-tab"], [data-action="settings-team-pick"], [data-action="close-modal"], [data-action="toggle-drawer"], [data-action="close-drawer"], [data-action="pick-theme"], [data-action="pick-wallpaper"], [data-action="toggle-reduced-motion"], [data-action="toggle-show-tech"], [data-action="toggle-mascot"], [data-action="toggle-tutor"], [data-action="toggle-tutor-coding"], [data-action="pick-tutor-mascot"], [data-action="reset-tutor-tips"], [data-action="wizard-skip"], [data-action="wizard-next"], [data-action="wizard-prev"], [data-action="wizard-finish"], [data-action="wizard-reopen"], [data-action="wizard-tutor-toggle"], [data-action="wizard-pick-mascot"], [data-action="wizard-open-connections"], [data-action="wizard-start-goal"], [data-action="key-edit"], [data-action="key-cancel"], [data-action="key-remove"], [data-action="key-remove-yes"], [data-tab], [data-project-path], [data-market-action], [data-market-refresh], [data-market-chip], [data-market-select], [data-market-group-more], [data-market-close-detail], [data-action="site-rename"], [data-action="site-rename-save"], [data-action="site-rename-cancel"], [data-action="studio-stage-start"], [data-action="studio-stage-review"], [data-action="studio-stage-discard"], [data-action="studio-stage-merge"], [data-action="system-fix-plan"], [data-action="system-fix-confirm"], [data-action="system-fix-cancel"], [data-action="system-subtab"], [data-action="usage-refresh"], [data-action="usage-check"]');
  if (!target || !root.contains(target) || event.target?.closest?.("a[href]:not([data-action])")) return;

  if (target.hasAttribute("data-market-refresh")) {
    void loadMarket(true);
    return;
  }
  if (target.hasAttribute("data-market-chip")) {
    const chip = target.getAttribute("data-market-chip");
    const value = target.dataset.value;
    if (chip === "source") state.marketSource = value;
    if (chip === "category") state.marketCategory = value;
    state.marketGroupLimits = {};
    render();
    return;
  }
  if (target.hasAttribute("data-market-select")) {
    const key = target.getAttribute("data-market-select");
    if (state.marketSelected === key) {
      state.marketSelected = "";
      state.marketPreview = null;
    } else {
      state.marketSelected = key;
      state.marketPreview = null;
    }
    render();
    return;
  }
  if (target.hasAttribute("data-market-close-detail")) {
    state.marketSelected = "";
    state.marketPreview = null;
    render();
    return;
  }
  if (target.hasAttribute("data-market-group-more")) {
    const id = target.getAttribute("data-market-group-more");
    state.marketGroupLimits[id] = (state.marketGroupLimits[id] || 8) + 24;
    if (!state.marketOpenGroups.includes(id)) {
      state.marketOpenGroups = [...state.marketOpenGroups, id];
    }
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
    openModal("import", target);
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
  if (target.dataset.action === "jobs-subtab") {
    state.jobsSubtab = String(target.dataset.subtab || "automations");
    render();
    return;
  }
  if (target.dataset.action === "jobs-toggle-gpu") {
    // The save happens on the change event below; a click here must not reach any row or page handler.
    event.stopPropagation();
    return;
  }
  if (target.dataset.action === "job-run-now") {
    const id = String(target.dataset.jobId || "");
    if (id) {
      void api.post("/workbench/jobs/run", { id }).then(() => loadJobs()).catch((err) => {
        state.automationsError = requestError(err);
        render();
      });
    }
    return;
  }
  if (target.dataset.action === "job-mark-done") {
    const runId = String(target.dataset.runId || "");
    if (runId) {
      void api.post("/workbench/jobs/done", { run_id: runId }).then(() => loadJobs()).catch((err) => {
        state.automationsError = requestError(err);
        render();
      });
    }
    return;
  }
  if (target.dataset.action === "revoke-standing-grant") {
    const grantId = String(target.dataset.grantId || "");
    if (grantId) void revokeStandingGrant(grantId);
    return;
  }
  if (target.dataset.action === "box-refresh") {
    state.boxNotice = "";
    void loadBoxStatus();
    return;
  }
  if (target.dataset.action === "box-set-profile") {
    void setBoxProfile(target.dataset.profile || "");
    return;
  }
  if (target.dataset.action === "app-automation-refresh") {
    void loadAutomations();
    return;
  }
  if (target.dataset.action === "app-automation-toggle") {
    const name = String(target.dataset.name || "");
    const enabled = target.dataset.enabled === "true";
    if (!name) return;
    const actionLabel = enabled ? "Enable" : "Pause";
    state.automationsNotice = "";
    state.automationsError = "";
    state.automationsModelPreview = { name, enabled, actionLabel, preview: null, confirm: "", error: "", busy: true };
    render();
    api.post("/workbench/automations/preview", { name, enabled }, { timeoutMs: 60000 })
      .then((preview) => {
        state.automationsModelPreview = { name, enabled, actionLabel, preview, confirm: "", error: "", busy: false };
      })
      .catch((error) => {
        state.automationsModelPreview = { name, enabled, actionLabel, preview: null, confirm: "", error: `Could not preview the change: ${requestError(error)}`, busy: false };
      })
      .finally(() => render());
    return;
  }
  if (target.dataset.action === "app-automation-model-cancel") {
    state.automationsModelPreview = null;
    render();
    return;
  }
  if (target.dataset.action === "app-automation-model-apply") {
    const mp = state.automationsModelPreview;
    const body = mp?.preview ? { preview_id: mp.preview.preview_id, confirm: String(mp.confirm || "").trim() } : null;
    if (!body || !body.confirm || mp.busy) return;
    mp.busy = true;
    mp.error = "";
    render();
    api.post("/workbench/automations/apply", body, { timeoutMs: 120000 })
      .then(() => {
        state.automationsNotice = mp.actionLabel
          ? `${mp.actionLabel === "Enable" ? "Enabled" : "Paused"} ${mp.name}.`
          : `Model updated for ${mp.name}.`;
        state.automationsModelPreview = null;
        void loadAutomations();
      })
      .catch((error) => {
        mp.error = mp.actionLabel
          ? `Could not ${mp.actionLabel.toLowerCase()} ${mp.name}: ${requestError(error)}`
          : `Could not update the model: ${requestError(error)}`;
        mp.busy = false;
      })
      .finally(() => render());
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
    if ((state.route.section || "overview") === "system") {
      if (state.systemSubtab === "logs") {
        void wbCtl.loadLogs(state.wbLogsUnit);
        return;
      }
      void refreshSystem();
      void loadSnapshot();
      return;
    }
    loadDashboardSection(state.route.section || "overview");
    return;
  }
  if (target.dataset.action === "system-subtab") {
    state.systemSubtab = target.dataset.subtab === "logs" ? "logs" : "status";
    render();
    if (state.systemSubtab === "logs") {
      void wbCtl.loadLogs(state.wbLogsUnit);
    }
    return;
  }
  if (target.dataset.action === "open-site-studio") {
    if (event.target?.closest?.('input, button:not([data-action="open-site-studio"]), a, label, form')) return;
    const sitePath = String(target.dataset.sitePath || "");
    if (sitePath) void openSiteStudio(sitePath, target);
    return;
  }
  if (target.dataset.action === "site-rename") {
    const path = String(target.dataset.sitePath || "");
    const card = (state.sitesData?.sites || []).find((site) => site.path === path);
    state.siteRename = { path, value: String(card?.label || card?.name || ""), busy: false, error: "" };
    render();
    root.querySelector("[data-site-rename-input]")?.focus();
    return;
  }
  if (target.dataset.action === "site-rename-save") {
    void saveSiteRename();
    return;
  }
  if (target.dataset.action === "site-rename-cancel") {
    state.siteRename = null;
    render();
    return;
  }
  if (target.dataset.action === "studio-stage-start" || target.dataset.action === "studio-stage-review"
    || target.dataset.action === "studio-stage-discard" || target.dataset.action === "studio-stage-merge") {
    void studioStage(target.dataset.action.slice("studio-stage-".length));
    return;
  }
  if (target.dataset.action === "studio-mode" && state.siteStudio) {
    state.siteStudio.mode = target.dataset.mode === "code" ? "code" : "design";
    render();
    return;
  }
  if (target.dataset.action === "studio-viewport" && state.siteStudio) {
    state.siteStudio.viewport = target.dataset.viewport || "desktop";
    render();
    return;
  }
  if (target.dataset.action === "studio-save") {
    void saveSiteStudio();
    return;
  }
  if (target.dataset.action === "studio-open-builder" && state.siteStudio) {
    if (state.siteStudio.dirty && !(globalThis.confirm?.("Discard unsaved Site Studio changes?") ?? true)) return;
    const path = state.siteStudio.project;
    const name = state.siteStudio.site?.name || state.siteStudio.name;
    void api.post("/workbench/sites/open", { project: path, name }).then((opened) => {
      if (Array.isArray(opened?.projects)) state.projects = opened.projects;
      state.activeModal = "";
      state.siteStudio = null;
      navigate({ tab: "build", project: String(opened?.project || path) });
    }).catch((err) => {
      const msg = `Could not open in Builder: ${requestError(err)}`;
      if (state.siteStudio) state.siteStudio.saveError = msg;
      else state.errors.chat = msg;
      render();
    });
    return;
  }
  if (target.dataset.action === "studio-insert-block" && state.siteStudio) {
    const blk = STUDIO_BLOCKS.find((item) => item.id === target.dataset.blockId);
    if (blk) {
      sendStudioCommand({ action: "insert-block", html: blk.html, blockBid: state.siteStudio.selected?.blockBid || "" });
    }
    return;
  }
  if (target.dataset.action === "studio-block-action" && state.siteStudio) {
    const op = target.dataset.studioOp || "";
    if (op && state.siteStudio.selected?.blockBid) {
      sendStudioCommand({ action: op, bid: state.siteStudio.selected.bid, blockBid: state.siteStudio.selected.blockBid });
    }
    return;
  }
  if (target.dataset.action === "studio-align" && state.siteStudio?.selected) {
    const align = target.dataset.align || "left";
    sendStudioCommand({ action: "patch", bid: state.siteStudio.selected.bid, styles: { textAlign: align } });
    return;
  }
  if (target.dataset.action === "studio-apply-props" && state.siteStudio?.selected) {
    const sel = state.siteStudio.selected;
    const text = root.querySelector("#fa-studio-prop-text")?.value;
    const href = root.querySelector("#fa-studio-prop-href")?.value;
    const color = root.querySelector("#fa-studio-prop-color")?.value;
    const backgroundColor = root.querySelector("#fa-studio-prop-bg")?.value;
    const fontSize = root.querySelector("#fa-studio-prop-size")?.value;
    const padding = root.querySelector("#fa-studio-prop-pad")?.value;
    const includeColor = Boolean(state.siteStudio.dirtyColor || sel.styles?.color);
    const includeBg = Boolean(state.siteStudio.dirtyBg || sel.styles?.backgroundColor);
    sendStudioCommand({
      action: "patch",
      bid: sel.bid,
      ...(typeof text === "string" ? { text } : {}),
      ...(typeof href === "string" ? { href } : {}),
      styles: {
        ...(includeColor && color ? { color } : {}),
        ...(includeBg && backgroundColor ? { backgroundColor } : {}),
        ...(fontSize ? { fontSize } : {}),
        ...(padding !== undefined && padding !== "" ? { padding } : {}),
      },
    });
    return;
  }
  if (target.dataset.action === "studio-undo" && state.siteStudio?.history?.length) {
    const prev = state.siteStudio.history.pop();
    if (typeof prev === "string") {
      state.siteStudio.html = prev;
      state.siteStudio.selected = null;
      state.siteStudio.dirty = true;
      render();
    }
    return;
  }
  if (target.dataset.action === "studio-reload" && state.siteStudio) {
    void openSiteStudio(state.siteStudio.project);
    return;
  }
  if (target.dataset.action === "studio-prompt-chip" && state.siteStudio) {
    const chipPrompt = String(target.dataset.prompt || "");
    const box = root.querySelector("#fa-studio-prompt");
    if (box) box.value = chipPrompt;
    state.siteStudio.prompt = chipPrompt;
    box?.focus();
    return;
  }
  if (target.dataset.action === "studio-prompt-submit") {
    void submitStudioPrompt();
    return;
  }
  if (target.dataset.action === "open-connections") {
    state.activeModal = "";
    showTutorTip("first_connection");
    void loadAddonsSummary();
    void loadApiKeys();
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
    render();
    return;
  }
  if (target.dataset.action === "key-edit") {
    state.keyEditing = String(target.dataset.key || "");
    state.keyConfirmRemove = "";
    render();
    return;
  }
  if (target.dataset.action === "key-cancel") {
    state.keyEditing = "";
    state.keyConfirmRemove = "";
    render();
    return;
  }
  if (target.dataset.action === "key-remove") {
    state.keyConfirmRemove = String(target.dataset.key || "");
    state.keyEditing = "";
    render();
    return;
  }
  if (target.dataset.action === "key-remove-yes") {
    const name = String(target.dataset.key || "");
    if (!name || state.keysBusy) return;
    state.keyConfirmRemove = "";
    state.keysBusy = true;
    state.keysError = "";
    state.keysNotice = "";
    render();
    api.post("/workbench/keys/remove", { name }, { timeoutMs: 15000 })
      .then(() => {
        void loadApiKeys();
        state.keysNotice = "Key removed.";
      })
      .catch((error) => {
        state.keysError = requestError(error);
      })
      .finally(() => {
        state.keysBusy = false;
        render();
      });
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
  if (target.dataset.action === "remote-open") {
    void (async () => {
      try {
        state.remoteStatus = await api.post("/workbench/remote/open", {});
        state.devicesError = "";
      } catch (err) {
        state.devicesError = `Could not open phone gateway: ${requestError(err)}`;
      }
      render();
    })();
    return;
  }
  if (target.dataset.action === "remote-close") {
    void (async () => {
      try {
        state.remoteStatus = await api.post("/workbench/remote/close", {});
      } catch (err) {
        state.devicesError = `Could not close phone gateway: ${requestError(err)}`;
      }
      render();
    })();
    return;
  }
  if (target.dataset.action === "remote-pair-qr") {
    void (async () => {
      try {
        const qr = await api.post("/workbench/remote/pair/qr", {});
        state.remoteStatus = { ...(state.remoteStatus || {}), qr };
        state.devicesError = "";
      } catch (err) {
        state.devicesError = `Could not generate pairing QR: ${requestError(err)}`;
      }
      render();
    })();
    return;
  }
  if (target.dataset.action === "remote-pair-confirm") {
    const attemptId = String(target.dataset.attemptId || "");
    const digits = String(target.dataset.digits || "");
    if (!attemptId || !digits) return;
    void (async () => {
      try {
        const res = await api.post("/workbench/remote/pair/confirm", { attempt_id: attemptId, digits });
        state.remoteStatus = res?.status || await api.get("/workbench/remote/status");
      } catch (err) {
        state.devicesError = `Could not confirm pairing: ${requestError(err)}`;
      }
      render();
    })();
    return;
  }
  if (target.dataset.action === "remote-revoke") {
    const deviceId = String(target.dataset.deviceId || "");
    if (!deviceId) return;
    if (!globalThis.confirm?.("Revoke this phone? Its live stream will disconnect immediately.")) return;
    void (async () => {
      try {
        state.remoteStatus = await api.post("/workbench/remote/revoke", { device_id: deviceId });
      } catch (err) {
        state.devicesError = `Could not revoke phone: ${requestError(err)}`;
      }
      render();
    })();
    return;
  }
  if (target.dataset.action === "remote-revoke-all") {
    if (!globalThis.confirm?.("Revoke all paired phones and close the gateway?")) return;
    void (async () => {
      try {
        state.remoteStatus = await api.post("/workbench/remote/revoke-all", {});
      } catch (err) {
        state.devicesError = `Could not revoke phones: ${requestError(err)}`;
      }
      render();
    })();
    return;
  }
  if (target.dataset.action === "memory-reset") {
    const typed = globalThis.prompt?.('Type "RESET MEMORY" to clear Faraday memory artifacts:') || "";
    if (typed.trim() !== "RESET MEMORY") return;
    void (async () => {
      try {
        await api.post("/workbench/memory/reset", { confirm_phrase: "RESET MEMORY" });
        state.dashboardData = { ...(state.dashboardData || {}), settingsNotice: "Memory cleared." };
      } catch (err) {
        state.dashboardData = { ...(state.dashboardData || {}), settingsError: `Reset memory failed: ${requestError(err)}` };
      }
      render();
    })();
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
  if (target.dataset.action === "open-advanced-skills") {
    state.showDevTools = true;
    state.connectionsTab = "developer";
    void loadMarket(false);
    render();
    return;
  }
  if (target.dataset.action === "addon-feature") {
    const id = String(target.dataset.addonId || "");
    const mode = String(target.dataset.mode || "manage");
    if (id) addons.focusItem(id, mode);
    return;
  }
  if (target.dataset.action === "market-view-filter") {
    state.marketViewFilter = target.dataset.filter === "installed" ? "installed" : "catalog";
    addons.setViewFilter(state.marketViewFilter);
    render();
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
    void loadSetup();
    openModal("signin", target);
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
    void loadDashboard();
    void loadQuotas();
    void loadBoxStatus();
    void loadStandingGrants();
    openModal("settings", target);
    return;
  }
  if (target.dataset.action === "settings-tab") {
    state.settingsTab = target.dataset.settingsTab || "general";
    if (["usage", "safety"].includes(state.settingsTab)) void loadDashboard();
    if (state.settingsTab === "usage") void loadQuotas();
    if (state.settingsTab === "safety") {
      void loadBoxStatus();
      void loadStandingGrants();
    }
    if (state.settingsTab === "team" && !state.roster) void loadRoster();
    if (state.settingsTab === "team" && !state.teamTree) void loadTeam();
    render();
    return;
  }
  if (target.dataset.action === "settings-team-pick") {
    const position = String(target.dataset.position || "");
    state.teamPick = state.teamPick === position ? "" : position;
    render();
    return;
  }
  if (target.dataset.action === "system-fix-plan") {
    void planSystemFix(target.dataset.checkId || "");
    return;
  }
  if (target.dataset.action === "system-fix-confirm") {
    void runSystemFix(target.dataset.checkId || "");
    return;
  }
  if (target.dataset.action === "system-fix-cancel") {
    state.systemFixPlan = null;
    render();
    return;
  }
  if (target.dataset.action === "usage-check") {
    void checkUsageNow();
    return;
  }
  if (target.dataset.action === "usage-refresh") {
    void refreshUsageProvider(target.dataset.provider || "");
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
  if (target.dataset.action === "tt-up" || target.dataset.action === "tt-down" || target.dataset.action === "tt-remove") {
    const position = String(target.dataset.position || "");
    const index = Number(target.dataset.index);
    if (!position || !Number.isInteger(index)) return;
    const kind = target.dataset.action.slice(3);
    state.teamDraft = editHands(state.teamTree, state.teamDraft, position, { kind, index });
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (target.dataset.action === "tt-open") {
    const position = String(target.dataset.position || "");
    if (state.teamSelected === position) closeTeamPanel();
    else openTeamPanel(position);
    return;
  }
  if (target.dataset.action === "tt-close") {
    closeTeamPanel();
    return;
  }
  if (target.dataset.action === "tt-chat-up" || target.dataset.action === "tt-chat-down" || target.dataset.action === "tt-chat-remove") {
    const position = String(target.dataset.position || "");
    const index = Number(target.dataset.index);
    if (!position || !Number.isInteger(index)) return;
    const kind = target.dataset.action.slice(10); // "chat-up" -> "up"
    state.teamDraft = editChat(state.teamTree, state.teamDraft, position, { kind, index });
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (target.dataset.action === "tt-add-chat") {
    // Change event on the select; handled below in the change listener.
    return;
  }
  if (String(target.dataset.action || "").startsWith("hj-")) {
    helperJobsAction(target);
    return;
  }
  if (target.dataset.action === "tt-add-role") {
    state.teamAddRole = String(target.dataset.position || "");
    render();
    return;
  }
  if (target.dataset.action === "tt-preview") {
    if (!state.teamDraft?.changes?.length) return;
    state.teamBusy = true;
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    api.post("/workbench/team/preview", { changes: state.teamDraft.changes })
      .then((payload) => {
        state.teamPreview = payload;
        state.teamPreviewError = "";
      })
      .catch((error) => {
        state.teamPreview = null;
        state.teamPreviewError = requestError(error);
      })
      .finally(() => {
        state.teamBusy = false;
        render();
      });
    return;
  }
  if (target.dataset.action === "tt-apply") {
    const confirmInput = root.querySelector("#tt-confirm");
    const confirmValue = String(confirmInput?.value || "").trim();
    const body = applyRequest(state.teamPreview, confirmValue);
    if (!body) return;
    state.teamBusy = true;
    render();
    api.post("/workbench/team/apply", body, { timeoutMs: 30000 })
      .then((payload) => {
        state.teamDraft = { changes: [] };
        state.teamPreview = null;
        state.teamPreviewError = "";
        state.teamConfirm = "";
        state.teamNotice = (Array.isArray(payload.words) ? payload.words.join(". ") : "") + (payload.restart_needed ? " Restart needed." : "");
        void loadTeam();
      })
      .catch((error) => {
        state.teamPreviewError = requestError(error);
      })
      .finally(() => {
        state.teamBusy = false;
        render();
      });
    return;
  }
  if (target.dataset.action === "tt-discard") {
    state.teamDraft = { changes: [] };
    state.teamPreview = null;
    state.teamPreviewError = "";
    state.teamConfirm = "";
    render();
    return;
  }
  if (target.dataset.action === "tt-route") {
    const route = target.dataset.route || "";
    state.teamRoute = state.teamRoute === route ? "" : route;
    render();
    return;
  }
  if (target.dataset.action === "tt-use-advice") {
    const index = Number(target.dataset.adviceIndex);
    if (!Number.isInteger(index)) return;
    const advice = state.teamAdvice?.[index];
    if (!advice) return;
    const result = useAdvice(state.teamTree, state.teamDraft, advice);
    if (result.ok) {
      state.teamDraft = result.draft;
      state.teamAdvice = withoutAdvice(state.teamAdvice, index);
      state.teamNotice = "";
    } else {
      state.teamNotice = result.error;
    }
    state.teamPreview = null;
    state.teamPreviewError = "";
    render();
    return;
  }
  if (target.dataset.action === "tt-advice-all") {
    state.teamAdviceAll = !state.teamAdviceAll;
    render();
    return;
  }
  if (target.dataset.action === "close-modal") {
    closeActiveModal();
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
  if (target.dataset.action === "toggle-mascot") {
    state.mascotVisible = !state.mascotVisible;
    if (!state.mascotVisible) {
      state.activeTutorTip = "";
      stopTutorTimers();
    } else {
      schedulePeriodicTutorTip(PERIODIC_TIP_INITIAL_MS);
    }
    saveUiPrefs(state);
    render();
    return;
  }
  if (target.dataset.action === "toggle-tutor" || target.dataset.action === "wizard-tutor-toggle") {
    state.tutorEnabled = !state.tutorEnabled;
    if (!state.tutorEnabled) {
      state.activeTutorTip = "";
      stopTutorTimers();
    } else {
      schedulePeriodicTutorTip(PERIODIC_TIP_INITIAL_MS);
    }
    saveUiPrefs(state);
    render();
    return;
  }
  if (target.dataset.action === "toggle-tutor-coding") {
    state.tutorCodingTips = !state.tutorCodingTips;
    saveUiPrefs(state);
    schedulePeriodicTutorTip(PERIODIC_TIP_INITIAL_MS);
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
    recentTutorTips = [];
    saveUiPrefs(state);
    showTutorTip("welcome_done");
    schedulePeriodicTutorTip(PERIODIC_TIP_INTERVAL_MS);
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
    void loadAddonsSummary();
    openModal("wizard", target);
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
    state.modelBoxOpen = false;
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
    const digest = target.dataset.actionDigest || "";
    void settleQuestion(
      target.dataset.runId || "",
      target.dataset.approvalId || "",
      digest ? { approved: "skip", action_digest: digest } : { approved: "skip" },
    );
    return;
  }
  if (target.dataset.action === "model-box" || target.dataset.action === "toggle-model-picker") {
    state.modelBoxOpen = !state.modelBoxOpen;
    if (state.modelBoxOpen) {
      state.contextMenuOpen = false;
      state.contextEntryMode = "";
      state.contextPickerOpen = false;
    }
    render();
    if (state.modelBoxOpen && state.modelCatalogue.length === 0) {
      void loadModels();
    }
    return;
  }
  if (target.dataset.action === "model-rail-pick") {
    state.modelPickerRail = String(target.dataset.rail || "favorites");
    render();
    return;
  }
  if (target.dataset.action === "toggle-model-fav") {
    const id = String(target.dataset.model || "");
    if (!id) return;
    const favs = new Set(state.modelFavorites || []);
    if (favs.has(id)) favs.delete(id);
    else favs.add(id);
    state.modelFavorites = [...favs];
    saveModelPrefs();
    render();
    return;
  }
  if (target.dataset.action === "pick-composer-model") {
    const path = String(state.route.project || "");
    const model = String(target.dataset.model || "");
    const provider = String(target.dataset.provider || "");
    state.modelByProject[path] = model;
    if (provider) state.providersByProject[path] = [provider];
    state.modelBoxOpen = false;
    saveModelPrefs();
    render();
    return;
  }
  if (target.dataset.action === "composer-route-mode") {
    state.modelBoxOpen = false;
    state.contextMenuOpen = false;
    state.routeMenuOpen = !state.routeMenuOpen;
    render();
    return;
  }
  if (target.dataset.action === "pick-route") {
    const route = String(target.dataset.route || "");
    if (!["auto", "deep", "fast", "private"].includes(route)) return;
    const path = String(state.route.project || "");
    state.routeChoicesByProject[path] = route;
    saveRouteChoice(path, route);
    state.routeMenuOpen = false;
    render();
    return;
  }
  if (target.dataset.action === "open-in-vscode") {
    const project = String(state.route.project || "");
    if (!project) return;
    state.workspaceBarBusy = true;
    render();
    api.post("/workbench/projects/open-editor", { project, editor: "vscode" })
      .then(() => { state.workspaceBarNotice = "Opened in VS Code."; })
      .catch((err) => { state.workspaceBarNotice = requestError(err); })
      .finally(() => { state.workspaceBarBusy = false; render(); });
    return;
  }
  if (target.dataset.action === "toggle-project-script") {
    state.projectScriptOpen = !state.projectScriptOpen;
    render();
    return;
  }
  if (target.dataset.action === "run-project-script") {
    const project = String(state.route.project || "");
    const name = String(target.dataset.script || "");
    if (!project || !name) return;
    const command = String(target.dataset.cmd || "");
    const question = `Run "${name}"${command ? ` (${command})` : ""} in this project folder? It runs on this computer, outside the sandbox.`;
    if (typeof globalThis.confirm === "function" && !globalThis.confirm(question)) return;
    state.workspaceBarBusy = true;
    state.workspaceBarNotice = `Running ${name}…`;
    render();
    api.post("/workbench/projects/scripts/run", { project, name })
      .then((res) => { state.workspaceBarNotice = res?.ok ? `${name}: passed` : `${name}: failed (${res?.exit_code ?? 1})`; })
      .catch((err) => { state.workspaceBarNotice = requestError(err); })
      .finally(() => { state.workspaceBarBusy = false; render(); });
    return;
  }
  if (target.dataset.action === "git-commit-push") {
    const project = String(state.route.project || "");
    if (!project) return;
    if (typeof globalThis.confirm === "function" && !globalThis.confirm("Commit every change in this project and push it to its remote?")) return;
    state.workspaceBarBusy = true;
    state.workspaceBarNotice = "Committing & pushing…";
    render();
    api.post("/workbench/projects/git-commit-push", { project })
      .then((res) => {
        state.projectGitStatus = res?.status || state.projectGitStatus;
        state.workspaceBarNotice = "Pushed to remote.";
      })
      .catch((err) => { state.workspaceBarNotice = requestError(err); })
      .finally(() => { state.workspaceBarBusy = false; render(); });
    return;
  }
  if (target.dataset.action === "open-model-shop") {
    state.modelShopTarget = String(target.dataset.targetSetting || "");
    if (state.modelCatalogue.length === 0) void loadModels();
    render();
    return;
  }
  if (target.dataset.action === "close-model-shop") {
    state.modelShopTarget = "";
    render();
    return;
  }
  if (target.dataset.action === "pick-shop-model") {
    const settingPath = String(target.dataset.targetSetting || "");
    const model = String(target.dataset.model || "");
    if (settingPath && model) {
      const selectEl = root.querySelector(`[data-dash-setting="${CSS.escape(settingPath)}"]`);
      if (selectEl) {
        selectEl.value = model;
        selectEl.dispatchEvent(new Event("change", { bubbles: true }));
      }
      state.modelShopTarget = "";
      render();
    }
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
      target.dataset.approved === "true",
      {
        grantRun: target.dataset.grantRun === "true",
        actionDigest: target.dataset.actionDigest || "",
      },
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
    const code = target.parentElement?.querySelector?.("code")?.textContent ?? target.parentElement?.parentElement?.querySelector?.("code")?.textContent ?? "";
    void copyTextToClipboard(code).then((ok) => {
      if (!ok) return;
      target.textContent = "Copied";
      globalThis.setTimeout?.(() => { target.textContent = "Copy"; }, 1500);
    });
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
  if (target.dataset.action === "dash-revert-settings") {
    const revisionId = String(target.dataset.revision || "");
    if (!revisionId || !state.dashboardData || state.dashboardData.settingsBusy) return;
    const expected = String(state.dashboardData.settingsRevisions?.confirm || "REVERT SETTINGS");
    const typed = globalThis.prompt?.(`Type ${expected} to restore this backup:`, "");
    if (String(typed || "").trim() !== expected) return;
    state.dashboardData.settingsBusy = true;
    state.dashboardData.settingsError = "";
    state.dashboardData.settingsNotice = "";
    render();
    api.post("/workbench/settings/revert", { revision: revisionId, confirm: expected }, { timeoutMs: 30000 })
      .then(() => loadDashboard())
      .then(() => {
        if (state.dashboardData) {
          state.dashboardData.settingsNotice = "Settings reverted.";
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
    focusNewProject(target);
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
  const hadError = Boolean(state.experienceError);
  state.experienceError = "";
  try {
    await api.put("/workbench/preferences", { experience_level: level });
    await loadSetup();
    if (hadError) render();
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

globalThis.document?.addEventListener?.("keydown", (event) => {
  if (!state.activeModal) return;
  if (event.key === "Escape") {
    event.preventDefault?.();
    closeActiveModal();
    return;
  }
  if (event.key !== "Tab") return;
  const dialog = activeModalDialog();
  if (!dialog) return;
  const focusables = modalFocusableElements(dialog);
  if (!focusables.length) {
    event.preventDefault?.();
    if (!dialog.hasAttribute?.("tabindex")) dialog.setAttribute?.("tabindex", "-1");
    dialog.focus?.({ preventScroll: true });
    return;
  }
  const doc = root?.ownerDocument || globalThis.document;
  const active = doc?.activeElement;
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  if (event.shiftKey) {
    if (!dialog.contains?.(active) || active === first || active === dialog) {
      event.preventDefault?.();
      last.focus?.({ preventScroll: true });
    }
  } else if (!dialog.contains?.(active) || active === last) {
    event.preventDefault?.();
    first.focus?.({ preventScroll: true });
  }
});

globalThis.addEventListener?.("keydown", (event) => {
  if (state.route.tab !== "build" || state.activeModal) return;
  if (!event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  if (!["1", "2", "3", "4"].includes(event.key)) return;
  if (pickFavoriteModelByIndex(Number(event.key) - 1)) {
    event.preventDefault();
  }
});

globalThis.addEventListener?.("hashchange", () => {
  state.route = parseAppRoute(globalThis.location?.hash || "");
  applyLegacyRouteRedirect(state.route);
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

// A details element's toggle event does not bubble, so listen in the capture phase.
root?.addEventListener("toggle", (event) => {
  const group = event.target?.closest?.("details.fa-market-group");
  if (!group) return;
  const id = group.dataset.marketGroup || "";
  const others = state.marketOpenGroups.filter((item) => item !== id);
  state.marketOpenGroups = group.open ? [...others, id] : others;
}, true);

root?.addEventListener("click", (event) => {
  chatCtl.onClick(event);
});

root?.addEventListener("input", (event) => {
  chatCtl.onInput(event);
});

bindThemeBuilder({ root, state, render: () => render(), save: () => saveUiPrefs(state) });

root?.addEventListener("click", (event) => {
  if (closeComposerMenusOnOutsideClick(state, event.composedPath())) render();
});

applyLegacyRouteRedirect(state.route);
loadModelPrefs();
render();
if (state.route.tab === "dashboard") loadDashboardSection(state.route.section);
if (state.route.tab === "connections") void loadAddonsSummary();
void loadProjects();
void chatCtl.load().finally(() => {
  if (state.route.project) {
    void loadPreview(false);
    void reattachProjectRun(state.route.project);
  }
});
void loadStatus();
void loadSetup();
void loadPreferences();
void loadQuotas();
void loadModels();
globalThis.setInterval(() => void loadStatus(), 30_000);
globalThis.setInterval(() => void loadSetup(), 60_000);
schedulePeriodicTutorTip(PERIODIC_TIP_INITIAL_MS);
