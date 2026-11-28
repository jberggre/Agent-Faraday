import { WorkbenchApi } from "./api.js";
import { appRouteHash, parseAppRoute, renderShell } from "./app-shell.js";

const root = document.querySelector("#faraday-app");
const api = new WorkbenchApi();
const state = {
  route: parseAppRoute(globalThis.location?.hash || ""),
  projects: [],
  status: null,
  errors: { projects: "", status: "", touch: "", add: "", remove: "" },
  lastProject: "",
  addPath: "",
  addingProject: false,
};

function render() {
  if (!root) return;
  if (state.route.project) state.lastProject = state.route.project;
  root.innerHTML = renderShell(state);
  const errorLine = root.querySelector("#app-error");
  const errors = Object.values(state.errors).filter(Boolean);
  if (errorLine) {
    errorLine.textContent = errors.join(" ");
    errorLine.hidden = errors.length === 0;
  }
}

function requestError(error) {
  return error instanceof Error ? error.message : String(error);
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

function navigate(route) {
  const hash = appRouteHash(route);
  if (globalThis.location.hash === hash) {
    state.route = parseAppRoute(hash);
    render();
    return;
  }
  globalThis.location.hash = hash;
}

// A successful action clears the messages left by earlier failed ones (add, open, remove).
function clearActionErrors() {
  state.errors.add = "";
  state.errors.touch = "";
  state.errors.remove = "";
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

root?.addEventListener("input", (event) => {
  const input = event.target;
  if (input?.name === "path" && input.form?.dataset.action === "add-project") {
    state.addPath = input.value;
  }
});

root?.addEventListener("submit", async (event) => {
  const form = event.target;
  if (form?.dataset.action !== "add-project") return;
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
  } catch (error) {
    state.errors.add = requestError(error);
  } finally {
    state.addingProject = false;
    render();
  }
});

root?.addEventListener("click", (event) => {
  const target = event.target?.closest?.('[data-action="remove-project"], [data-tab], [data-project-path]');
  if (!target || !root.contains(target)) return;
  if (target.dataset.action === "remove-project") {
    void removeProject(target.dataset.path || "");
    return;
  }
  if (target.dataset.tab) {
    navigate({
      tab: target.dataset.tab,
      project: target.dataset.tab === "build" ? state.lastProject : "",
    });
    return;
  }
  const path = target.dataset.projectPath || "";
  state.route = { tab: "build", project: path };
  state.lastProject = path;
  navigate(state.route);
  void touchProject(path);
});

async function removeProject(path) {
  try {
    const payload = await api.post("/workbench/projects/remove", { path });
    if (!Array.isArray(payload.projects)) throw new Error("The project list response was invalid.");
    state.projects = payload.projects;
    clearActionErrors();
    if (state.route.project === path) {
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
  render();
});

render();
void loadProjects();
void loadStatus();
globalThis.setInterval(() => void loadStatus(), 30_000);
