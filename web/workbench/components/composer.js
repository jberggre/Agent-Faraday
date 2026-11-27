import { escapeAttr, escapeHtml } from "../ui.js";

export function renderComposer({ draft = "", workspace = "", workspaces = [], mode = "build", perms = "smart", busy = false, error = "" }) {
  const options = (workspaces || [])
    .map((item) => `<option value="${escapeAttr(item.path || item)}">${escapeHtml(item.label || item.path || item)}</option>`)
    .join("");
  return `<form class="fw-composer" id="fw-composer" data-action="submit-run">
    ${error ? `<p class="fw-form-error" role="alert">${escapeHtml(error)}</p>` : ""}
    <label class="fw-sr-only" for="fw-prompt">Message the workbench</label>
    <textarea id="fw-prompt" name="prompt" rows="3" maxlength="16000" placeholder="Ask Faraday to inspect, explain or change a workspace…" ${busy ? "disabled" : ""}>${escapeHtml(draft)}</textarea>
    <div class="fw-composer-row">
      <label class="fw-field fw-field--wide"><span>Workspace</span><input id="fw-workspace" name="workspace" list="fw-workspaces" value="${escapeAttr(workspace)}" placeholder="/path/to/project" ${busy ? "disabled" : ""}><datalist id="fw-workspaces">${options}</datalist></label>
      <label class="fw-field"><span>Mode</span><select id="fw-mode" name="mode" ${busy ? "disabled" : ""}><option value="build"${mode === "build" ? " selected" : ""}>Build</option><option value="plan"${mode === "plan" ? " selected" : ""}>Plan</option></select></label>
      <label class="fw-field"><span>Permissions</span><select id="fw-perms" name="perms" ${busy ? "disabled" : ""}><option value="smart"${perms === "smart" ? " selected" : ""}>Smart</option><option value="manual"${perms === "manual" ? " selected" : ""}>Manual</option></select></label>
      <button type="submit" class="fw-btn fw-btn--primary" ${busy ? "disabled" : ""}>${busy ? "Starting…" : "Send"}</button>
    </div>
    <p class="fw-composer-note">Enter sends · Shift+Enter adds a line. Mutating tools wait for your approval.</p>
  </form>`;
}
