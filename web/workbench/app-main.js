import { WorkbenchApi } from "./api.js";
import { revertTurnFlow } from "./components/revert.js";
import { openReview } from "./components/review.js";
import { bringCopy, dropCopy, openCopy } from "./components/copy.js";
import { AddonsView } from "./views/addons.js";
import { DirectoriesView } from "./views/directories.js";
import { LessonsView } from "./views/lessons.js";
import { ServicesView } from "./views/services.js";
import { TrustCard } from "./views/trust.js";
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
import { findMark, focusMark, latest, once } from "./latest.js";

const diffTurn = latest();
const copyTurn = latest();
const touchTurn = latest();
const pressOnce = once();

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
  status: null,
  setup: null,
  quotas: null,
  dashboardData: null,
  dashboardSection: "overview",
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
  newTemplate: "",
  sideTab: "changes",
  preview: null,
  previewRequest: 0,
  errors: { projects: "", status: "", touch: "", add: "", remove: "", create: "", find: "", found: "", chat: "" },
  turnsByProject: {},
  routeChoicesByProject: {},
  draftsByProject: {},
  advancedOpenByProject: {},
  addonsAdvancedOpen: false,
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

// The page is rebuilt on every render (a streamed answer renders many times a second).
// Without this, whoever is typing loses the caret on each one.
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
    // an input type without a selection range keeps its default caret
  }
}

function currentDraft(path = String(state.route.project || "")) {
  return path ? String(state.draftsByProject[path] || "") : "";
}

function setDraft(value, path = String(state.route.project || "")) {
  if (!path) return;
  state.draftsByProject[path] = String(value || "");
}

function render() {
  if (!root) return;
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
  const previousAddonsAdvanced = root.querySelector(".fa-app-addons-advanced");
  if (previousAddonsAdvanced) {
    state.addonsAdvancedOpen = Boolean(previousAddonsAdvanced.open);
  }
  const previousUntil = root.querySelector(".fa-app-until");
  if (previousUntil) state.untilOpen = Boolean(previousUntil.open);
  const savedFocus = captureFocus();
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
  }));
  services.attach(root.querySelector("#fa-app-services-mount"));
  lessons.attach(root.querySelector("#fa-app-lessons"));
  addons.attach(root.querySelector("#fa-app-addons"));
  directories.attach(root.querySelector("#fa-app-directories"));
  trust.attach(root.querySelector("#fa-app-trust"), projectPath);
  const advanced = root.querySelector(".fa-app-advanced");
  if (advanced && projectPath && state.advancedOpenByProject[projectPath]) {
    advanced.open = true;
  }
  const addonsAdvanced = root.querySelector(".fa-app-addons-advanced");
  if (addonsAdvanced && state.addonsAdvancedOpen) {
    addonsAdvanced.open = true;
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

async function loadProjects() {
  try {
    const payload = await api.get("/workbench/projects");
    if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
    state.projects = payload.projects;
    state.errors.projects = "";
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
  render();
  const found = await openReview({ api, runId, describe: requestError });
  // A later press, another project or Close wins over a slower answer.
  if (state.activeReview?.runId !== runId || state.activeReview?.project !== project) return;
  state.activeReview = { ...found, project };
  render();
}

// One step of the panel for a conversation's own copy; another project's answer never replaces this one's.
async function copyStep(step, details) {
  const project = String(state.route.project || "");
  const mine = copyTurn.begin();
  const next = await step({ api, confirm: globalThis.confirm?.bind(globalThis), describe: requestError, ...details });
  if (!mine() || project !== String(state.route.project || "")) return;
  state.activeCopy = next ? { ...next, project } : null;
  render();
}

async function loadPreview() {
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
  // A slower answer for an earlier project or an earlier click must not replace the current one.
  if (request !== state.previewRequest || project !== String(state.route.project || "")) return;
  state.preview = next;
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

function navigate(route) {
  const hash = appRouteHash(route);
  if (globalThis.location.hash === hash) {
    state.route = parseAppRoute(hash);
    render();
    return false;
  }
  globalThis.location.hash = hash;
  return true;
}

// A successful action clears the messages left by earlier failed ones.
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
  if (state.sideTab === "preview") void loadPreview();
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
  let answerNode = article.querySelector?.(".fa-app-turn-answer");
  if (!answerNode && typeof globalThis.document?.createElement === "function") {
    answerNode = globalThis.document.createElement("div");
    answerNode.className = "fa-app-turn-answer";
    const promptNode = article.querySelector?.(".fa-app-turn-prompt");
    if (promptNode?.parentNode === article) {
      promptNode.insertAdjacentElement("afterend", answerNode);
    } else {
      article.prepend?.(answerNode);
    }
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
    // The page already shows a finished run it has seen; replaying it would only add noise.
    if (known.length && !isActiveRunStatus(status)) return;
    state.turnsByProject[project] = mergeReattachedTurn(known, turn);
    if (isActiveRunStatus(status)) {
      state.chatBusy = true;
      state.errors.chat = "";
      const active = { id: String(picked.id), project, seenEvents: new Set((Array.isArray(detail.events) ? detail.events : []).map((e) => String(e?.id ?? e?.seq ?? "")).filter(Boolean)), stream: null, poll: null, stopped: false };
      state.activeRun = active;
      render();
      connectBuildStream(active);
      return;
    }
    state.chatBusy = false;
    state.errors.chat = status === "failed" ? terminalNote(status, detail?.run?.reason || picked.reason) : "";
    render();
  } catch {
    // no run to reattach; leave the page usable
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
  const path = String(state.route.project || "");
  if (!path || !files?.length) return;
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
      state.attachedImagesByProject[path] = [
        ...images,
        { name, path: String(payload.path) },
      ];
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
  const path = String(state.route.project || "");
  if (!path || !files?.length) return;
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
    const payload = await api.get("/workbench/projects/files", {
      project: path,
      q: query,
      limit: 50,
    });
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
  const path = String(state.route.project || "");
  const draft = currentDraft(path).trim();
  const attachments = state.attachedImagesByProject[path] || [];
  const contextItems = state.contextItemsByProject[path] || [];
  const attachmentLines = attachments.map((item) =>
    `[Attached image: ${item.path} — inspect with fs_view_image]`
  );
  const prompt = [draft, ...attachmentLines, ...contextPromptLines(contextItems)].filter(Boolean).join("\n");
  if (!path) {
    state.errors.chat = "Choose a project first.";
    render();
    return;
  }
  if (!prompt) {
    state.errors.chat = "Write a message first.";
    render();
    return;
  }
  if (state.chatBusy) {
    await talkToRun(path, prompt, draft);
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
      }),
      { timeoutMs: 150000 }, // a first turn may check out its own copy of a large project
    );
    const runId = String(payload.run_id || "");
    if (!runId) throw new Error("Faraday could not start the work.");
    state.attachedImagesByProject[path] = [];
    state.contextItemsByProject[path] = [];
    state.untilByProject[path] = ""; // one message's check is not the next one's
    state.untilOpen = false;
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
    setDraft(draft, path);
    if (error?.code === "worktree_choice") state.treeChoice = { project: path, message: requestError(error) };
    else state.errors.chat = friendlyRunError(error);
    render();
  }
}

// A run the server refused for lack of computer time offers one click: add the time, then send it again.
async function extendAndRetry(runId) {
  const path = String(state.route.project || "");
  const turns = state.turnsByProject[path] || [];
  const failed = turns.find((item) => item?.runId === runId && item.extend);
  if (!failed || state.chatBusy || state.extending) return;
  state.extending = true;
  try {
    await api.post("/gpu/extend", {});
  } catch (error) {
    // The button stays, so the person can try again.
    state.extending = false;
    state.errors.chat = friendlyRunError(error);
    render();
    return;
  }
  state.extending = false;
  state.turnsByProject[path] = (state.turnsByProject[path] || []).map((item) => (item === failed ? { ...item, extend: null } : item));
  setDraft(failed.prompt, path);
  await sendBuildMessage();
}

// While a run works, the composer answers its question or adds a note to it.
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

function decideBuildApproval(runId, approvalId, approved) {
  return pressOnce(`answer:${approvalId}`, () => decideBuildApprovalNow(runId, approvalId, approved));
}

async function decideBuildApprovalNow(runId, approvalId, approved) {
  if (!runId || !approvalId) return;
  try {
    await api.post(
      `/workbench/runs/${encodeURIComponent(runId)}/approvals/${encodeURIComponent(approvalId)}`,
      { approved }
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
  if (found) state.activeDiff = found;
  else state.errors.chat = failed;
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
  const input = root?.querySelector("#new-project-name");
  if (input) {
    input.focus();
    return;
  }
  closeBuildRunForProject("");
  state.route = { tab: "build", project: "" };
  state.pendingFocusNewProject = true;
  navigate(state.route);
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
    closeBuildRunForProject(path);
    state.route = { tab: "build", project: path };
    state.lastProject = path;
    clearActionErrors();
    void loadSetup();
    render();
    const changed = navigate(state.route);
    void touchProject(path);
    if (!changed) void reattachProjectRun(path);
    return;
  } catch {
    state.errors.found = "That project could not be added.";
  }
  render();
}

root?.addEventListener("input", (event) => {
  const input = event.target;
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
  const fileInput = event.target;
  if (fileInput?.dataset?.action === "attach-file") {
    void attachImageFiles(fileInput.files);
    fileInput.value = "";
    return;
  }
  if (fileInput?.dataset?.action === "context-file") {
    void attachContextFiles(fileInput.files);
    fileInput.value = "";
    state.contextMenuOpen = false;
    render();
    return;
  }
  const select = event.target;
  const path = String(state.route.project || "");
  const project = state.projects.find((item) => item?.path === path);
  if (select?.name !== "route" || !path || project?.private === true) return;
  const choice = String(select.value || "");
  if (!["auto", "deep", "fast", "private"].includes(choice)) return;
  state.routeChoicesByProject[path] = choice;
  saveRouteChoice(path, choice);
});

root?.addEventListener("keydown", (event) => {
  const input = event.target;
  // The box is inside the composer's form, where Enter would send the message.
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
  const items = event.clipboardData?.items
    ? Array.from(event.clipboardData.items)
    : [];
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
      // Only what the owner changed is sent: a field that could not be read must never be saved as blank.
      const now = kind === "boolean" ? String(Boolean(el.checked)) : String(el.value ?? "");
      if (now === String(el.dataset.dashWas ?? "")) continue;
      if (kind === "boolean") {
        patch[path] = Boolean(el.checked);
      } else if (kind === "integer") {
        const n = Number.parseInt(el.value, 10);
        if (Number.isFinite(n)) patch[path] = n;
      } else if (kind === "number") {
        const n = Number.parseFloat(el.value);
        if (Number.isFinite(n)) patch[path] = n;
      } else {
        patch[path] = String(el.value ?? "");
      }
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
    const payload = await api.post("/workbench/projects/create", state.newTemplate ? { name, template: state.newTemplate } : { name });
    if (!Array.isArray(payload.projects)) throw new Error("Faraday could not read the new project details.");
    const path = String(payload.created?.path ?? "");
    if (!path) throw new Error("Faraday could not read the new project details.");
    state.projects = payload.projects;
    state.newName = "";
    state.newTemplate = "";
    closeBuildRunForProject(path);
    state.route = { tab: "build", project: path };
    state.lastProject = path;
    clearActionErrors();
    void loadSetup();
    render();
    const changed = navigate(state.route);
    void touchProject(path);
    if (!changed) void reattachProjectRun(path);
  } catch (error) {
    state.errors.create = friendlyCreateError(error);
  } finally {
    state.creating = false;
    render();
  }
});

root?.addEventListener("click", (event) => {
  const target = event.target?.closest?.('[data-action="remove-project"], [data-action="find-projects"], [data-action="add-found"], [data-action="focus-new-project"], [data-action="build-approve"], [data-action="build-answer"], [data-action="build-skip"], [data-action="build-stop"], [data-action="build-extend"], [data-action="copy-code"], [data-action="revert-turn"], [data-action="copy-open"], [data-action="review-open"], [data-action="review-close"], [data-action="copy-bring"], [data-action="copy-drop"], [data-action="copy-close"], [data-action="tree-choice"], [data-action="side-tab"], [data-action="pick-template"], [data-action="refresh-preview"], [data-action="fix-preview-error"], [data-action="set-experience"], [data-action="inspect-diff"], [data-action="close-diff"], [data-action="attach-image"], [data-action="remove-attachment"], [data-action="add-context"], [data-action="context-upload"], [data-action="context-pick"], [data-action="context-link"], [data-action="context-note"], [data-action="context-entry-add"], [data-action="context-entry-cancel"], [data-action="context-file-pick"], [data-action="remove-context-item"], [data-action="starter-prompt"], [data-action="dash-apply-settings"], [data-action="dash-cancel-settings"], [data-tab], [data-dash-section], [data-project-path], [data-market-action], [data-market-refresh], [data-market-more]');
  if (!target || !root.contains(target)) return;
  if (target.dataset.dashSection) {
    state.dashboardSection = target.dataset.dashSection;
    render();
    return;
  }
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
  if (target.dataset.action === "build-approve") {
    void decideBuildApproval(target.dataset.runId || "", target.dataset.approvalId || "", target.dataset.approved === "true");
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
    if (state.sideTab === "preview") void loadPreview();
    render();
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
    const composer = root.querySelector("#build-prompt");
    composer?.focus();
    return;
  }
  if (target.dataset.action === "review-open") {
    state.sideTab = "changes"; // the panel is there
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
    const code = target.parentElement?.querySelector?.("code")?.textContent ?? "";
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
    const project = String(state.route.project || state.lastProject || state.projects[0]?.path || "");
    if (!project) {
      focusNewProject();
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
    // Kept as it is typed: the page is redrawn often, and a redraw must not empty the box.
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
    const changed = navigate({
      tab: target.dataset.tab,
      project: nextProject,
    });
    if (!changed && state.route.tab === "addons") void loadMarket();
    return;
  }
  const path = target.dataset.projectPath || "";
  if (path !== state.route.project) state.errors.chat = "";
  closeBuildRunForProject(path);
  state.route = { tab: "build", project: path };
  state.lastProject = path;
  const changed = navigate(state.route);
  void touchProject(path);
  if (!changed) void reattachProjectRun(path);
});

root?.addEventListener("input", (event) => {
  const target = event.target;
  if (target?.id === "dash-settings-confirm" && state.dashboardData) {
    state.dashboardData.settingsConfirm = String(target.value || "");
    return;
  }
  if (target?.id === "fa-market-search") {
    state.marketQuery = target.value;
    state.marketLimit = 50;
    render();
  }
});

root?.addEventListener("change", (event) => {
  const target = event.target;
  if (target?.id === "fa-market-source") {
    state.marketSource = target.value || "all";
    state.marketLimit = 50;
    render();
  } else if (target?.id === "fa-market-tool") {
    state.marketTool = target.value || "all";
    state.marketLimit = 50;
    render();
  } else if (target?.matches?.("[data-market-send-along]")) {
    void changeMarketSendAlong(target);
  }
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

globalThis.addEventListener?.("hashchange", () => {
  state.route = parseAppRoute(globalThis.location?.hash || "");
  closeBuildRunForProject(state.route.project);
  render();
  if (state.route.tab === "dashboard") void loadDashboard();
  if (state.route.tab === "addons") void loadMarket();
  void reattachProjectRun(state.route.project);
});

render();
if (state.route.tab === "dashboard") void loadDashboard();
if (state.route.tab === "addons") void loadMarket();
void loadProjects();
void loadStatus();
void loadSetup();
void loadQuotas();
void reattachProjectRun(state.route.project);
globalThis.setInterval(() => void loadStatus(), 30_000);
globalThis.setInterval(() => void loadSetup(), 60_000);
