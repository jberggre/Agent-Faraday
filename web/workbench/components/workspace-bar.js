import { escapeHtml, escapeAttr } from "../ui.js";

/**
 * Render DeepAI Code-style top-right Workspace & Git action bar:
 * Open in VS Code, + Add project script, Git branch + changes + Commit & push.
 */
export function renderWorkspaceBar({
  projectPath = "",
  gitStatus = null,
  scripts = [],
  scriptOpen = false,
  busy = false,
  notice = "",
  showDevTools = true,
} = {}) {
  if (!projectPath) return "";
  const scriptPills = (Array.isArray(scripts) ? scripts : []).map((sc) => {
    const name = typeof sc === "string" ? sc : String(sc?.name || "");
    if (!name) return "";
    const cmd = typeof sc === "string" ? "" : String(sc?.cmd || "");
    return `<button type="button" class="fa-wb-script-pill" data-action="run-project-script" data-script="${escapeAttr(name)}" data-cmd="${escapeAttr(cmd)}" title="Run ${escapeAttr(name)}"${busy ? " disabled" : ""}>▶ ${escapeHtml(name)}</button>`;
  }).filter(Boolean).join("");

  if (!showDevTools) {
    if (!scriptPills && !notice) return "";
    return `<div class="fa-workspace-bar" data-project-path="${escapeAttr(projectPath)}">
      ${scriptPills}
      ${notice ? `<span class="fa-wb-notice">${escapeHtml(notice)}</span>` : ""}
    </div>`;
  }

  const hasGit = Boolean(
    gitStatus
    && gitStatus.is_git !== false
    && !gitStatus.error
    && (gitStatus.is_git === true || gitStatus.branch),
  );
  const branch = hasGit ? (gitStatus.branch || "HEAD") : "";
  const ins = Number(gitStatus?.insertions || 0);
  const del = Number(gitStatus?.deletions || 0);
  const changed = Number(gitStatus?.changed || 0);
  const changesText = hasGit
    ? (changed > 0 || ins > 0 || del > 0 ? `+${ins} -${del} (${changed})` : "clean")
    : "";

  const scriptForm = scriptOpen
    ? `<form class="fa-wb-script-form" data-action="add-project-script">
        <input type="text" name="name" placeholder="name (e.g. test)" aria-label="Script name" autocomplete="off" required>
        <input type="text" name="cmd" placeholder="command (e.g. npm test)" aria-label="Script command" autocomplete="off" required>
        <button type="submit" class="fa-app-primary">Add</button>
      </form>`
    : "";

  const gitControls = hasGit
    ? `<span class="fa-wb-git-pill" title="Current git branch">⎇ ${escapeHtml(branch)}</span>
    <span class="fa-wb-changes" title="Uncommitted changes">${escapeHtml(changesText)}</span>
    <button type="button" class="fa-wb-btn" data-action="git-commit-push"${busy ? " disabled" : ""} title="Stage, commit, and push changes in this project">Commit &amp; push</button>`
    : "";

  return `<div class="fa-workspace-bar" data-project-path="${escapeAttr(projectPath)}">
    <button type="button" class="fa-wb-btn" data-action="open-in-vscode" title="Open this project folder in VS Code">Open in VS Code</button>
    <button type="button" class="fa-wb-btn" data-action="toggle-project-script" aria-expanded="${scriptOpen}">+ Add project script</button>
    ${scriptPills}
    ${gitControls}
    ${notice ? `<span class="fa-wb-notice">${escapeHtml(notice)}</span>` : ""}
    ${scriptForm}
  </div>`;
}
