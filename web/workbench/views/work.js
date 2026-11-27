import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, sectionCard, statusBadge } from "../ui.js";

function rowsOf(value) {
  return Array.isArray(value?.rows) ? value.rows : [];
}

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner coding runs</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Workspace request failed."
  }</strong> <span>${escapeHtml(message)}</span></div>`;
}

function workspaceOptions(rows, selected) {
  return rows
    .map((row) => {
      const value = row.path || "";
      const active = selected ? value === selected : row.available !== false;
      return `<option value="${escapeAttr(value)}"${active ? " selected" : ""}>${escapeHtml(
        `${row.label || row.path}${row.branch ? ` · ${row.branch}` : ""}`
      )}</option>`;
    })
    .join("");
}

export function renderWork({
  workspaces = null,
  runs = [],
  loading = false,
  error = "",
  draft = "",
  workspace = "",
  mode = "build",
  perms = "smart",
  busy = false,
  notice = "",
} = {}) {
  const rows = rowsOf(workspaces);
  const ready = rows.filter((row) => row.available !== false);
  let content;
  if (!rows.length && loading) {
    content = emptyState("Reading workspaces…", "The control service is resolving the configured roots and their git state.");
  } else if (!rows.length && error) {
    content = `${alertBox(error)}${emptyState("Workspaces are unavailable", "No path is being guessed. Fix the configured roots or the control service, then refresh.")}`;
  } else if (!rows.length) {
    content = emptyState("No workspace roots", "Add roots under workbench.workspaces.roots (or offload.cwd_roots) before starting a coding run.");
  } else {
    const workspaceTable = `<div class="fw-table-wrap"><table class="fw-table"><thead><tr><th scope="col">Workspace</th><th scope="col">Branch</th><th scope="col">Status</th><th scope="col">Changes</th><th scope="col">Path</th></tr></thead><tbody>${rows
      .map(
        (row) => `<tr><td>${escapeHtml(row.label || row.id || "—")}</td><td>${escapeHtml(
          row.branch || "—"
        )}</td><td>${statusBadge(row.available === false ? "unavailable" : row.status || "unknown")}</td><td>${escapeHtml(
          row.changes ?? 0
        )}</td><td><code>${escapeHtml(row.path || "—")}</code></td></tr>`
      )
      .join("")}</tbody></table></div>`;
    const runRows = (Array.isArray(runs) ? runs : []).map((run) => [
      run.id || "—",
      run.agent || "builder",
      run.status || "—",
      run.reason || "—",
      run.workspace || "—",
      run.created_at ? fmtTime(run.created_at) : "—",
    ]);
    const runTable = runRows.length
      ? `<div class="fw-table-wrap"><table class="fw-table"><thead><tr><th scope="col">Run</th><th scope="col">Agent</th><th scope="col">Status</th><th scope="col">Reason</th><th scope="col">Workspace</th><th scope="col">Started</th></tr></thead><tbody>${runRows
          .map((row) => `<tr>${row.map((value) => `<td>${escapeHtml(value)}</td>`).join("")}</tr>`)
          .join("")}</tbody></table></div>`
      : `<p class="fw-empty-inline">No runs have been started from this workbench yet.</p>`;
    content = `${alertBox(notice, "ok")}${alertBox(error)}
      ${sectionCard("Workspaces", `${workspaceTable}<p class="fw-muted">A run is refused unless its canonical directory is inside one of these declared roots. Git state is read-only.</p>`, {
        meta: workspaces?.at ? `read ${fmtTime(workspaces.at)}` : "",
      })}
      ${sectionCard(
        "Start a coding run",
        `<form id="fw-work-form" class="fw-form-grid">
          <label>Workspace<select name="workspace" id="fw-work-workspace"${ready.length ? "" : " disabled"}>${workspaceOptions(
            ready,
            workspace
          )}</select></label>
          <label>Agent<select name="agent"><option value="builder" selected>builder</option><option value="architect">architect</option></select></label>
          <label>Mode<select name="mode"><option value="build"${mode === "build" ? " selected" : ""}>build</option><option value="ask"${mode === "ask" ? " selected" : ""}>ask</option></select></label>
          <label>Permissions<select name="perms"><option value="smart"${perms === "smart" ? " selected" : ""}>smart</option><option value="read"${perms === "read" ? " selected" : ""}>read only</option></select></label>
          <label class="fw-form-wide">Prompt<textarea id="fw-work-prompt" name="prompt" rows="5" maxlength="16000" placeholder="Describe the change and the verification you expect.">${escapeHtml(
            draft
          )}</textarea></label>
          <p class="fw-muted fw-form-wide">The browser sends a prompt, a declared agent and a workspace id. It never sends a shell command, environment value or arbitrary working directory.</p>
          <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="work-run"${
            busy || !ready.length ? " disabled" : ""
          }>Start run</button></div>
        </form>`,
        { meta: "typed boundary" }
      )}
      ${sectionCard("Recent runs", runTable, { meta: "read-only" })}`;
  }
  return `<div class="fw-page">${pageHeader(
    "Coding runs",
    "Start a bounded workbench run inside a declared workspace, or inspect the workspace roots and their git state.",
    workspaces?.at ? `read ${fmtTime(workspaces.at)}` : ""
  )}<nav class="fw-inline-actions" aria-label="Agent views"><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents">Roster</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/work">Coding runs</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/mcp">MCP registry</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/plugins">Plugins</button></nav>${content}</div>`;
}
