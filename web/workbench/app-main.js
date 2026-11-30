import { WorkbenchApi } from "./api.js";
import { revertTurnFlow } from "./components/revert.js";
import { appRouteHash, parseAppRoute, renderShell, shellProps } from "./app-shell.js";
import {
  applyRunEvent,
  buildRunRequest,
  friendlyRunError,
  loadRouteChoice,
  mergeReattachedTurn,
  pickActiveRun,
  saveRouteChoice,
  turnFromRun,
} from "./app-chat.js";
import { isActiveRunStatus, mergeApproval } from "./state.js";

const BUILD_EVENT_KINDS = [
  "run.started",
  "run.model_fallback",
  "run.delta",
  "run.tool",
  "run.approval",
  "run.done",
  "run.failed",
  "run.cancelled",
];
const TERMINAL_BUILD_EVENT_KINDS = new Set(["run.done", "run.failed", "run.cancelled"]);
const TERMINAL_RUN_STATUSES = new Set(["succeeded", "done", "failed", "cancelled"]);
const BUILD_POLL_MS = 2000;

const root = document.querySelector("#faraday-app");
const api = new WorkbenchApi();
const state = {
  route: parseAppRoute(globalThis.location?.hash || ""),
  projects: [],
  status: null,
  setup: null,
  quotas: null,
  dashboardData: null,
  dashboardSection: "overview",
  newTemplate: "",
  sideTab: "changes",
  preview: null,
  previewRequest: 0,
  errors: { projects: "", status: "", touch: "", add: "", remove: "", create: "", find: "", found: "", chat: "" },
  turnsByProject: {},
  routeChoicesByProject: {},
  draftsByProject: {},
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
  attachedImagesByProject: {},
};

// The page is rebuilt on every render (a streamed answer renders many times a second).
// Without this, whoever is typing loses the caret on each one.
function captureFocus() {
  const element = globalThis.document?.activeElement;
  if (!element || !root.contains(element) || !("selectionStart" in element)) return null;
  return { id: element.id, name: element.name, start: element.selectionStart, end: element.selectionEnd };
}

function restoreFocus(saved) {
  if (!saved) return;
  const escape = (value) => (globalThis.CSS?.escape ? globalThis.CSS.escape(value) : value);
  const next = (saved.id && root.querySelector(`#${escape(saved.id)}`))
    || (saved.name && root.querySelector(`[name="${escape(saved.name)}"]`));
  if (!next || next.disabled) return;
  next.focus();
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
  if (projectPath) state.lastProject = projectPath;
  const previousAdvanced = root.querySelector(".fa-app-advanced");
  if (previousAdvanced && projectPath) {
    state.advancedOpenByProject[projectPath] = Boolean(previousAdvanced.open);
  }
  const savedFocus = captureFocus();
  root.innerHTML = renderShell(shellProps({ ...state, draft: currentDraft(projectPath), routeChoice: selectedRoute() }));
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
  const [bootstrap, plugins, settings] = await Promise.all([
    api.get("/workbench/bootstrap").catch(() => null),
    api.get("/workbench/plugins").catch(() => null),
    api.get("/workbench/settings").catch(() => null),
  ]);
  state.dashboardData = {
    bootstrap,
    plugins: Array.isArray(plugins?.plugins) ? plugins.plugins : [],
    settings,
  };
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
      reader.onerror = () => reject(reader.error || new Error("Could not read the image."));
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
    reject(new Error("Could not read the image."));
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

async function sendBuildMessage() {
  const path = String(state.route.project || "");
  const draft = currentDraft(path).trim();
  const attachments = state.attachedImagesByProject[path] || [];
  const attachmentLines = attachments.map((item) =>
    `[Attached image: ${item.path} — inspect with fs_view_image]`
  );
  const prompt = [draft, ...attachmentLines].filter(Boolean).join("\n");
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
  if (state.chatBusy) return;
  const turns = state.turnsByProject[path] || [];
  const previousSession = [...turns].reverse().find((item) => item?.sessionId)?.sessionId || "";
  setDraft("", path);
  state.attachedImagesByProject[path] = [];
  state.chatBusy = true;
  state.errors.chat = "";
  render();
  try {
    const payload = await api.post(
      "/workbench/runs",
      buildRunRequest({
        prompt,
        workspace: path,
        sessionId: previousSession,
        route: selectedRoute(path),
      }),
    );
    const runId = String(payload.run_id || "");
    if (!runId) throw new Error("Faraday could not start the work.");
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
    setDraft(prompt, path);
    state.errors.chat = friendlyRunError(error);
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

async function decideBuildApproval(runId, approvalId, approved) {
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

async function stopBuildRun() {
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

async function touchProject(path) {
  try {
    const payload = await api.post("/workbench/projects/touch", { path });
    if (Array.isArray(payload.projects)) state.projects = payload.projects;
    clearActionErrors();
  } catch (error) {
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

async function addFoundProject(path) {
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
  if (input?.name === "prompt" && input.form?.dataset.action === "build-send") {
    setDraft(input.value);
  }
});

root?.addEventListener("change", (event) => {
  const fileInput = event.target;
  if (fileInput?.dataset?.action === "attach-file") {
    void attachImageFiles(fileInput.files);
    fileInput.value = "";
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
  const target = event.target?.closest?.('[data-action="remove-project"], [data-action="find-projects"], [data-action="add-found"], [data-action="focus-new-project"], [data-action="build-approve"], [data-action="build-stop"], [data-action="build-extend"], [data-action="copy-code"], [data-action="revert-turn"], [data-action="side-tab"], [data-action="pick-template"], [data-action="refresh-preview"], [data-action="fix-preview-error"], [data-action="set-experience"], [data-action="inspect-diff"], [data-action="close-diff"], [data-action="attach-image"], [data-action="remove-attachment"], [data-tab], [data-dash-section], [data-project-path]');
  if (!target || !root.contains(target)) return;
  if (target.dataset.dashSection) {
    state.dashboardSection = target.dataset.dashSection;
    render();
    return;
  }
  if (target.dataset.action === "attach-image") {
    root.querySelector('[data-action="attach-file"]')?.click();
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
    void api.get("/workbench/diff", { project, file })
      .then((payload) => {
        state.activeDiff = { file: String(payload.file || file), diff: String(payload.diff || "") };
        render();
      })
      .catch((error) => {
        state.errors.chat = requestError(error);
        render();
      });
    return;
  }
  if (target.dataset.action === "close-diff") {
    state.activeDiff = null;
    render();
    return;
  }
  if (target.dataset.action === "set-experience") {
    void setExperience(target.dataset.level || "");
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
    closeBuildRunForProject(nextProject);
    navigate({
      tab: target.dataset.tab,
      project: nextProject,
    });
    return;
  }
  const path = target.dataset.projectPath || "";
  closeBuildRunForProject(path);
  state.route = { tab: "build", project: path };
  state.lastProject = path;
  const changed = navigate(state.route);
  void touchProject(path);
  if (!changed) void reattachProjectRun(path);
});

async function setExperience(level) {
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
  void reattachProjectRun(state.route.project);
});

render();
if (state.route.tab === "dashboard") void loadDashboard();
void loadProjects();
void loadStatus();
void loadSetup();
void loadQuotas();
void reattachProjectRun(state.route.project);
globalThis.setInterval(() => void loadStatus(), 30_000);
globalThis.setInterval(() => void loadSetup(), 60_000);
