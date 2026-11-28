import { escapeAttr, escapeHtml } from "./ui.js";

const EMPTY_ROUTE = { tab: "build", project: "" };

export function parseAppRoute(hash = "") {
  const raw = String(hash || "").replace(/^#/, "");
  if (raw === "/dashboard") return { tab: "dashboard", project: "" };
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
  const path = String(project || "");
  return path ? `#/build/${encodeURIComponent(path)}` : "#/build";
}

export function renderShell({
  route = EMPTY_ROUTE,
  projects = [],
  status = null,
  addPath = "",
  addingProject = false,
} = {}) {
  const tab = route?.tab === "dashboard" ? "dashboard" : "build";
  const projectPath = String(route?.project || "");
  const project = projects.find((item) => item?.path === projectPath);
  const projectName = project ? String(project.name ?? "") : projectPath;
  const selectedProjectName = projectPath
    ? escapeHtml(projectName || projectPath)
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
  const remaining = status && status.remaining !== undefined && status.remaining !== null
    ? Number(status.remaining)
    : Number.NaN;
  const statusText = Number.isFinite(remaining)
    ? `${escapeHtml(Math.max(0, Math.floor(remaining)))} min left today`
    : "GPU budget unavailable";
  const body = tab === "dashboard"
    ? '<iframe class="fa-app-dashboard" src="/faraday/" title="Dashboard" sandbox="allow-scripts allow-same-origin allow-forms allow-popups"></iframe>'
    : `<div class="fa-app-build">
        <nav class="fa-app-projects" aria-label="Projects">
          <h2>Projects</h2>
          <form class="fa-app-add" data-action="add-project">
            <input type="text" name="path" placeholder="/path/to/your/project" autocomplete="off" aria-label="Project folder path" value="${escapeAttr(addPath)}">
            <button type="submit"${addingProject ? " disabled" : ""}>Add</button>
          </form>
          ${projectRows}
        </nav>
        <main class="fa-app-workspace">
          <section class="fa-app-build-empty" aria-label="Build">
            ${projectPath
              ? `<p>${selectedProjectName}: the chat for this project arrives in the next step</p>`
              : "<p>Open a project to start building</p>"}
          </section>
        </main>
        <aside class="fa-app-changes" aria-label="Changes">
          <h2>Changes</h2>
          <p>Changes for a project will appear here in a later step.</p>
        </aside>
      </div>`;
  return `<div class="fa-app-shell">
    <header class="fa-app-topbar">
      <nav class="fa-app-tabs" aria-label="App sections">
        <button type="button" class="fa-app-tab${tab === "build" ? " is-active" : ""}" data-tab="build"${tab === "build" ? ' aria-current="page"' : ""}>Build</button>
        <button type="button" class="fa-app-tab${tab === "dashboard" ? " is-active" : ""}" data-tab="dashboard"${tab === "dashboard" ? ' aria-current="page"' : ""}>Dashboard</button>
      </nav>
      <strong class="fa-app-project-title">${selectedProjectName}</strong>
    </header>
    <div class="fa-app-status" role="status">${statusText}</div>
    <p class="fa-app-error" id="app-error" role="alert" hidden></p>
    <section class="fa-app-body">${body}</section>
  </div>`;
}
