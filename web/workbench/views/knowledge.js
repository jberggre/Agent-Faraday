import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, sectionCard, statusBadge } from "../ui.js";

function rowsOf(skills) {
  return Array.isArray(skills?.skills) ? skills.skills : [];
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner skill files</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Skill request failed."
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

function skillRows(rows, selected, busy) {
  return rows.map((row) => {
    const key = `${row.agent}/${row.name}`;
    return [
      `<strong>${escapeHtml(row.name)}</strong><br><span class="fw-muted">${escapeHtml(row.agent)}</span>`,
      row.exists ? statusBadge("present") : statusBadge("missing"),
      escapeHtml((row.tasks || []).join(", ") || "—"),
      escapeHtml((row.tools || []).join(", ") || "—"),
      row.updated_at ? escapeHtml(fmtTime(row.updated_at)) : "—",
      `<button type="button" class="fw-btn fw-btn--small" data-action="skill-select" data-agent="${escapeAttr(
        row.agent
      )}" data-skill="${escapeAttr(row.name)}"${busy ? " disabled" : ""}>${
        selected === key ? "Selected" : "Edit"
      }</button>`,
    ];
  });
}

function previewCard(preview, busy) {
  if (!preview) return "";
  return sectionCard(
    "Preview skill edit",
    `<pre class="fw-code fw-code--diff">${escapeHtml(preview.diff || "No rendered diff.")}</pre>
    <form id="fw-skill-apply" class="fw-form-actions">
      <input type="hidden" name="preview_id" value="${escapeAttr(preview.preview_id || "")}">
      <label>Type <code>${escapeHtml(preview.confirm || "APPLY SKILL")}</code> to apply<input name="confirm" autocomplete="off" required></label>
      <button type="submit" class="fw-btn fw-btn--danger" data-action="skill-apply"${busy ? " disabled" : ""}>Apply skill</button>
      <button type="button" class="fw-btn" data-action="skill-discard">Discard</button>
    </form>`,
    { meta: preview.expires_at ? `single use · expires ${fmtTime(preview.expires_at)}` : "single use" }
  );
}

function editorCard(selected, skill, draft, busy, selectedKey) {
  if (!selectedKey) return "";
  const text = draft || skill?.text || "";
  return sectionCard(
    `Skill editor · ${selectedKey}`,
    `<form id="fw-skill-form" class="fw-form-grid">
      <label class="fw-form-wide">Declared skill file<textarea id="fw-skill-draft" name="text" rows="20" spellcheck="false">${escapeHtml(
        text
      )}</textarea></label>
      <p class="fw-muted fw-form-wide">The frontmatter must keep its skill name, agent, task ids and roster tools. The service parses it with the existing skill loader and runs the roster lint before it offers a preview.</p>
      <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="skill-preview"${
        busy ? " disabled" : ""
      }>Preview edit</button><button type="button" class="fw-btn" data-action="skill-discard">Reset editor</button></div>
    </form>`,
    { meta: skill?.path || "declared skill" }
  );
}

function revisionsCard(revisions, busy) {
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
    `${table(
      ["Revision", "Kind", "Target", "Created", "State", "Action"],
      rows,
      "No roster or skill revisions yet. Every apply stores the previous bytes before the atomic write."
    )}<p class="fw-muted">Reverting requires typing <code>REVERT CUSTOMIZATION</code> and restores the saved file exactly.</p>`,
    { meta: revisions.confirm || "REVERT CUSTOMIZATION" }
  );
}

export function renderKnowledge({
  skills = null,
  selected = "",
  skill = null,
  loading = false,
  error = "",
  busy = false,
  notice = "",
  draft = "",
  preview = null,
  revisions = null,
} = {}) {
  const rows = rowsOf(skills);
  const selectedKey = skill ? `${skill.agent}/${skill.name}` : selected;
  let content;
  if (!rows.length && loading) {
    content = emptyState("Reading skill files…", "Only skills declared in config/agents.yaml are considered.");
  } else if (!rows.length && error) {
    content = `${alertBox(error)}${emptyState("Skill files are unavailable", "No editor is shown when the roster cannot name its skills.")}`;
  } else {
    const lint = Array.isArray(skills?.lint) ? skills.lint : [];
    const presentCount = rows.filter((row) => row.exists).length;
    const revCount = Array.isArray(revisions?.revisions) ? revisions.revisions.length : 0;
    content = `${alertBox(error)}${notice ? alertBox(notice, "ok") : ""}
      <div class="fa-plug-kpis" aria-label="Skills summary">
        <div class="fa-plug-kpi"><span>Declared skills</span><strong>${rows.length}</strong><small>${presentCount} files present</small></div>
        <div class="fa-plug-kpi"><span>Lint status</span><strong>${lint.length ? `${lint.length} issue${lint.length === 1 ? "" : "s"}` : "Clean"}</strong><small>roster validated</small></div>
        <div class="fa-plug-kpi"><span>Saved revisions</span><strong>${revCount}</strong><small>atomic rollback points</small></div>
      </div>
      ${sectionCard(
        "Declared skills",
        `${table(
          ["Skill", "File", "Tasks", "Tools", "Updated", "Action"],
          skillRows(rows, selectedKey, busy),
          "config/agents.yaml declares no skill files."
        )}<p class="fw-muted">These are local repository files. Skills are not imported or executed here.</p>`,
        { meta: skills?.at ? `read ${fmtTime(skills.at)}` : "" }
      )}
      ${lint.length ? `<div class="fw-inline-alert" role="alert"><strong>Skill lint failed.</strong> ${escapeHtml(lint.join(" · "))}</div>` : ""}
      ${editorCard(selected, skill, draft, busy, selectedKey)}
      ${previewCard(preview, busy)}
      ${revisionsCard(revisions, busy)}`;
  }
  return `<div class="fw-page">${pageHeader(
    "Agent Skills",
    "The declared skill procedures on disk, with a validated editor, diff, typed confirmation and exact revisions.",
    skills?.at ? `read ${fmtTime(skills.at)}` : ""
  )}${content}</div>`;
}
