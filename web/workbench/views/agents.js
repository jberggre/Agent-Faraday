import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, sectionCard, statusBadge } from "../ui.js";

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function rowsOf(value) {
  return Array.isArray(value?.agents) ? value.agents : [];
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner agent contract</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Agent request failed."
  }</strong> <span>${escapeHtml(message)}</span></div>`;
}

function table(headers, rows, empty) {
  if (!rows.length) return `<p class="fw-empty-inline">${escapeHtml(empty)}</p>`;
  return `<div class="fw-table-wrap"><table class="fw-table"><thead><tr>${headers
    .map((header) => `<th scope="col">${escapeHtml(header)}</th>`)
    .join("")}</tr></thead><tbody>${rows
    .map((row) => `<tr>${row.map((value) => `<td>${value}</td>`).join("")}</tr>`)
    .join("")}</tbody></table></div>`;
}

function taskOptions(agents) {
  return agents
    .flatMap((agent) => (Array.isArray(agent.tasks) ? agent.tasks : []).map((task) => ({ agent, task })))
    .map(
      ({ agent, task }) =>
        `<option value="${escapeAttr(`${agent.name}/${task.id}`)}">${escapeHtml(`${agent.name} · ${task.id}`)}</option>`
    )
    .join("");
}

function previewCard(preview, busy) {
  if (!preview) return "";
  return sectionCard(
    "Preview roster edit",
    `<pre class="fw-code fw-code--diff">${escapeHtml(preview.diff || "No rendered diff.")}</pre>
    <form id="fw-roster-apply" class="fw-form-actions">
      <input type="hidden" name="preview_id" value="${escapeAttr(preview.preview_id || "")}">
      <label>Type <code>${escapeHtml(preview.confirm || "APPLY ROSTER")}</code> to apply<input name="confirm" autocomplete="off" required></label>
      <button type="submit" class="fw-btn fw-btn--danger" data-action="roster-apply"${busy ? " disabled" : ""}>Apply roster</button>
      <button type="button" class="fw-btn" data-action="roster-discard">Discard</button>
    </form>`,
    { meta: preview.expires_at ? `single use · expires ${fmtTime(preview.expires_at)}` : "single use" }
  );
}

function customizationCard(customization, draft, preview, busy, notice) {
  if (!customization) return "";
  return `${notice ? alertBox(notice, "ok") : ""}${sectionCard(
    "Customize the contract",
    `<form id="fw-roster-form" class="fw-form-grid">
      <label class="fw-form-wide">config/agents.yaml<textarea id="fw-roster-draft" name="draft" rows="20" spellcheck="false">${escapeHtml(
        draft || customization.raw || ""
      )}</textarea></label>
      <p class="fw-muted fw-form-wide">This is the roster source, not a second schema. Unknown top-level keys are retained. The service parses every draft with the existing roster loader, runs the same lint as CI, and refuses an unknown tool, a task tool outside the agent's list or an owner-only tool.</p>
      <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="roster-preview"${
        busy ? " disabled" : ""
      }>Preview roster</button><button type="button" class="fw-btn" data-action="roster-discard">Reset editor</button></div>
    </form>`,
    { meta: customization.at ? `read ${fmtTime(customization.at)} · ${customization.path || "roster"}` : "roster" }
  )}${previewCard(preview, busy)}`;
}

function customizationRevisions(revisions, busy) {
  if (!revisions) return "";
  const rows = (Array.isArray(revisions.revisions) ? revisions.revisions : []).map((revision) => [
    escapeHtml(revision.id || "—"),
    escapeHtml(revision.kind || "—"),
    escapeHtml(revision.target || "—"),
    revision.created_at ? escapeHtml(fmtTime(revision.created_at)) : "—",
    revision.applied ? "applied" : "not applied",
    `<button type="button" class="fw-btn fw-btn--small" data-action="customization-revert" data-revision="${escapeAttr(
      revision.id || ""
    )}"${busy ? " disabled" : ""}>Revert</button>`,
  ]);
  return sectionCard(
    "Customization revisions",
    `${rows.length ? `<div class="fw-table-wrap"><table class="fw-table"><thead><tr><th scope="col">Revision</th><th scope="col">Kind</th><th scope="col">Target</th><th scope="col">Created</th><th scope="col">State</th><th scope="col">Action</th></tr></thead><tbody>${rows
      .map((row) => `<tr>${row.map((value) => `<td>${value}</td>`).join("")}</tr>`)
      .join("")}</tbody></table></div>` : `<p class="fw-empty-inline">No roster or skill revisions yet.</p>`}<p class="fw-muted">Reverting requires typing <code>REVERT CUSTOMIZATION</code> and restores the saved file exactly.</p>`,
    { meta: revisions.confirm || "REVERT CUSTOMIZATION" }
  );
}

function resultCard(run, busy) {
  if (!run) return "";
  const result = object(run.result);
  const text = result.text || result.reply || result.output || "";
  const tools = Array.isArray(result.tool_calls) ? result.tool_calls : [];
  return sectionCard(
    `Scoped run · ${run.agent} / ${run.task}`,
    `<p class="fw-muted">The runner answered one bounded turn. It did not run a shell command, edit a file or inherit an arbitrary environment.</p>
    <pre class="fw-code">${escapeHtml(text || "The runner returned no text.")}</pre>
    ${tools.length ? `<p class="fw-muted">Tool calls requested: ${escapeHtml(tools.map((item) => item.name || item).join(", "))}</p>` : ""}
    ${result.ok === false ? `<p class="fw-form-error">The runner reported a failed turn.</p>` : ""}`,
    { meta: busy ? "running" : "unverified model output" }
  );
}

export function renderAgents({
  agents = null,
  loading = false,
  error = "",
  agentRun = null,
  busy = false,
  draft = "",
  customization = null,
  customizationDraft = "",
  customizationPreview = null,
  customizationRevisions: revisions = null,
  customizationNotice = "",
  customizationBusy = false,
} = {}) {
  const rows = rowsOf(agents);
  const lintProblems = Array.isArray(agents?.lint) ? agents.lint : [];
  const lintErrors = lintProblems;
  const lintWarnings = [];
  let content;
  if (!rows.length && loading) {
    content = emptyState("Reading the roster…", "The control service is loading config/agents.yaml and its skills.");
  } else if (!rows.length && error) {
    content = `${alertBox(error)}${emptyState("The roster is unavailable", "No agent is invented when config/agents.yaml cannot be read.")}`;
  } else {
    const tableRows = rows.map((agent) => {
      const tools = Array.isArray(agent.tools) ? agent.tools : [];
      const tasks = Array.isArray(agent.tasks) ? agent.tasks : [];
      return [
        `<strong>${escapeHtml(agent.name)}</strong><br><span class="fw-muted">${escapeHtml(agent.display_name || "")}</span>`,
        escapeHtml(agent.kind || "—"),
        statusBadge(agent.status || "unknown"),
        escapeHtml(agent.mandate || "—"),
        escapeHtml(`${tools.length} ${tools.length === 1 ? "tool" : "tools"} · ${tasks.length} ${tasks.length === 1 ? "task" : "tasks"}`),
        `<span class="fw-inline-actions">${tasks
          .map((task) => `<code>${escapeHtml(task.id)}</code>`)
          .join(" ")}</span>`,
      ];
    });
    const ownerOnly = Array.isArray(agents?.owner_only_tools) ? agents.owner_only_tools : [];
    content = `${alertBox(error)}
      ${lintErrors.length ? `<div class="fw-inline-alert" role="alert"><strong>Roster lint failed.</strong> ${escapeHtml(lintErrors.join(" · "))}</div>` : ""}
      ${sectionCard(
        "Roster",
        `${table(["Agent", "Kind", "Status", "Mandate", "Scope", "Tasks"], tableRows, "No agents are declared.")}<p class="fw-muted">The roster is the authority for task and tool scope. Owner-only tools are never callable by an agent.</p>`,
        { meta: agents?.at ? `read ${fmtTime(agents.at)} · v${agents.version || "?"}` : "" }
      )}
      ${customizationCard(
        customization,
        customizationDraft,
        customizationPreview,
        customizationBusy,
        customizationNotice
      )}
      ${sectionCard(
        "Owner-only tools",
        ownerOnly.length
          ? `<div class="fw-inline-actions">${ownerOnly.map((name) => `<code>${escapeHtml(name)}</code>`).join(" ")}</div><p class="fw-muted">These tools require the owner and are not exposed to the scoped agent runner.</p>`
          : `<p class="fw-empty-inline">No owner-only tools are declared.</p>`,
        { meta: "roster" }
      )}
      ${sectionCard(
        "Start a scoped agent turn",
        `<form id="fw-agent-form" class="fw-form-grid">
          <label class="fw-form-wide">Agent and task<select name="scope" id="fw-agent-scope">${taskOptions(rows)}</select></label>
          <label class="fw-form-wide">Prompt<textarea id="fw-agent-prompt" name="prompt" rows="5" maxlength="16000" placeholder="Ask for one task the selected agent is allowed to run.">${escapeHtml(
            draft
          )}</textarea></label>
          <p class="fw-muted fw-form-wide">The task id is checked against the roster before the model is called. The workbench does not accept a free-form agent name or tool list here.</p>
          <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="agent-run"${
            busy ? " disabled" : ""
          }>Start scoped run</button></div>
        </form>`,
        { meta: "one bounded turn" }
      )}
      ${resultCard(agentRun, busy)}
      ${customizationRevisions(revisions, customizationBusy)}
      ${lintWarnings.length ? sectionCard("Roster warnings", `<ul class="fw-alert-list">${lintWarnings.map((warning) => `<li>${escapeHtml(warning)}</li>`).join("")}</ul>`) : ""}`;
  }
  return `<div class="fw-page">${pageHeader(
    "Agents",
    "The closed roster of agents, their tasks, tools and escalation rules, with one scoped owner-triggered turn.",
    agents?.at ? `read ${fmtTime(agents.at)}` : ""
  )}<nav class="fw-inline-actions" aria-label="Agent views"><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents">Roster</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/work">Coding runs</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/mcp">MCP registry</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/plugins">Plugins</button></nav>${content}</div>`;
}
