import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, sectionCard } from "../ui.js";

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function sectionsOf(settings) {
  return Array.isArray(settings?.sections)
    ? settings.sections
    : Array.isArray(settings?.schema)
      ? settings.schema
      : [];
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner settings</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Settings request failed."
  }</strong> <span>${escapeHtml(message)}</span></div>`;
}

function control(field, value) {
  const path = escapeAttr(field.path || "");
  const kind = String(field.type || field.kind || "string");
  const label = escapeHtml(field.label || field.path || "");
  const description = field.description
    ? `<span class="fw-muted">${escapeHtml(field.description)}</span>`
    : "";
  const common = `data-setting-path="${path}" data-setting-kind="${escapeAttr(kind)}"`;
  if (kind === "boolean") {
    return `<label class="fw-check">${label}<input type="checkbox" ${common}${value === true ? " checked" : ""}></label>`;
  }
  if (kind === "enum") {
    const options = (field.options || [])
      .map(
        (option) =>
          `<option value="${escapeAttr(option)}"${String(value ?? "") === String(option) ? " selected" : ""}>${escapeHtml(
            option
          )}</option>`
      )
      .join("");
    return `<label>${label}<select ${common}>${options}</select>${description}</label>`;
  }
  if (kind === "list") {
    const text = Array.isArray(value) ? value.join("\n") : "";
    return `<label class="fw-form-wide">${label}<textarea ${common} rows="3" spellcheck="false">${escapeHtml(
      text
    )}</textarea>${description}</label>`;
  }
  const numeric = kind === "integer" || kind === "number";
  const min = field.min !== undefined ? ` min="${escapeAttr(field.min)}"` : "";
  const max = field.max !== undefined ? ` max="${escapeAttr(field.max)}"` : "";
  const step = field.step !== undefined ? ` step="${escapeAttr(field.step)}"` : numeric ? ` step="${kind === "integer" ? "1" : "0.1"}"` : "";
  const placeholder = kind === "color" ? "#RRGGBB" : "";
  return `<label>${label}<input type="${numeric ? "number" : "text"}" ${common} value="${escapeAttr(
    value ?? ""
  )}"${min}${max}${step} placeholder="${placeholder}" autocomplete="off">${description}</label>`;
}

function sectionsForm(settings, busy) {
  const sections = sectionsOf(settings);
  if (!sections.length) return emptyState("No editable sections", "The service returned an empty settings schema.");
  return `<form id="fw-settings-form" class="fw-settings-form">
    ${sections
      .map(
        (section) =>
          `<fieldset class="fw-settings-section"><legend>${escapeHtml(section.title || section.id)}</legend>${
            section.description ? `<p class="fw-muted">${escapeHtml(section.description)}</p>` : ""
          }<div class="fw-form-grid">${(Array.isArray(section.fields) ? section.fields : [])
            .map((field) => control(field, field.value))
            .join("")}</div></fieldset>`
      )
      .join("")}
    <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="settings-preview"${
      busy ? " disabled" : ""
    }>Preview changes</button><button type="button" class="fw-btn" data-action="refresh">Reset form</button></div>
    <p class="fw-muted">Only declared fields are sent. The raw YAML below is read-only; the service validates, diffs and confirms before an atomic write.</p>
  </form>`;
}

function previewCard(preview, busy) {
  if (!preview) return "";
  const changes = Array.isArray(preview.changes) ? preview.changes : [];
  const warnings = Array.isArray(preview.warnings) ? preview.warnings : [];
  return sectionCard(
    "Preview changes",
    `${changes
      .map(
        (change) =>
          `<p class="fw-muted"><code>${escapeHtml(change.path)}</code>: ${escapeHtml(
            JSON.stringify(change.old)
          )} → <strong>${escapeHtml(JSON.stringify(change.new))}</strong></p>`
      )
      .join("")}
    ${warnings.map((warning) => `<p class="fw-form-warning">${escapeHtml(warning)}</p>`).join("")}
    <pre class="fw-code fw-code--diff">${escapeHtml(preview.diff || "No rendered diff.")}</pre>
    <form id="fw-settings-apply" class="fw-form-actions">
      <input type="hidden" name="preview_id" value="${escapeAttr(preview.preview_id || "")}">
      <label>Type <code>${escapeHtml(preview.confirm || "APPLY SETTINGS")}</code> to apply<input name="confirm" autocomplete="off" required></label>
      <button type="submit" class="fw-btn fw-btn--danger" data-action="settings-apply"${
        busy ? " disabled" : ""
      }>Apply settings</button>
      <button type="button" class="fw-btn" data-action="settings-discard">Discard</button>
    </form>`,
    { meta: preview.expires_at ? `single use · expires ${fmtTime(preview.expires_at)}` : "single use" }
  );
}

function revisionsCard(revisions, busy) {
  if (!revisions) return "";
  const rows = (Array.isArray(revisions.revisions) ? revisions.revisions : []).map((revision) => [
    escapeHtml(revision.id || "—"),
    escapeHtml(revision.section || "—"),
    revision.created_at ? escapeHtml(fmtTime(revision.created_at)) : "—",
    revision.applied ? "applied" : "not applied",
    `<button type="button" class="fw-btn fw-btn--small" data-action="settings-revert" data-revision="${escapeAttr(
      revision.id || ""
    )}"${busy ? " disabled" : ""}>Revert</button>`,
  ]);
  const table = rows.length
    ? `<div class="fw-table-wrap"><table class="fw-table"><thead><tr><th scope="col">Revision</th><th scope="col">Section</th><th scope="col">Created</th><th scope="col">State</th><th scope="col">Action</th></tr></thead><tbody>${rows
        .map((row) => `<tr>${row.map((value) => `<td>${value}</td>`).join("")}</tr>`)
        .join("")}</tbody></table></div>`
    : `<p class="fw-empty-inline">No settings revisions yet. Every apply stores the previous bytes before the atomic write.</p>`;
  return sectionCard(
    "Revisions",
    `${table}<p class="fw-muted">Reverting requires typing <code>REVERT SETTINGS</code> and restores the backup exactly. It creates another revision first.</p>`,
    { meta: revisions.confirm || "REVERT SETTINGS" }
  );
}

function preferencesCard(preferences, busy) {
  const prefs = object(preferences);
  return sectionCard(
    "Layout and wallpaper",
    `<dl class="fw-kv"><dt>Wallpaper</dt><dd>${escapeHtml(prefs.wallpaper || "off")}</dd><dt>Reduced motion</dt><dd>${
      prefs.reduced_motion ? "on" : "off"
    }</dd><dt>Sidebar sections</dt><dd>${Array.isArray(prefs.sidebar) ? prefs.sidebar.length : "—"}</dd><dt>Home widgets</dt><dd>${
      Array.isArray(prefs.home_widgets) ? prefs.home_widgets.length : "—"
    }</dd></dl><div class="fw-inline-actions"><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/customize">Open Customize</button><button type="button" class="fw-btn fw-btn--small" data-action="reset-preferences"${
      busy ? " disabled" : ""
    }>Reset layout defaults</button></div><p class="fw-muted">Layout preferences are a separate saved document; settings below are the system declaration.</p>`
  );
}

export function renderSettings({
  settings = null,
  revisions = null,
  loading = false,
  error = "",
  busy = false,
  notice = "",
  preview = null,
  preferences = null,
} = {}) {
  let content;
  if (!settings && loading) {
    content = emptyState("Reading settings…", "The control service is validating config/config.yaml against the editable schema.");
  } else if (!settings && error) {
    content = `${alertBox(error)}${emptyState("Settings are unavailable", "No editor is shown when the declaration cannot be read.")}`;
  } else {
    const secrets = Array.isArray(settings?.secrets) ? settings.secrets : [];
    content = `${alertBox(error)}${notice ? alertBox(notice, "ok") : ""}
      ${sectionCard(
        "Editable settings",
        sectionsForm(settings, busy),
        { meta: settings?.at ? `read ${fmtTime(settings.at)}` : "" }
      )}
      ${previewCard(preview, busy)}
      ${revisionsCard(revisions, busy)}
      ${preferencesCard(preferences, busy)}
      ${sectionCard(
        "Secrets",
        secrets.length
          ? `<p class="fw-muted">These keys are declared in the config. Their values are never read into this page.</p><div class="fw-inline-actions">${secrets
              .map((name) => `<code>${escapeHtml(name)}</code>`)
              .join(" ")}</div>`
          : `<p class="fw-empty-inline">No secret-valued keys are declared in this config.</p>`,
        { meta: "names only" }
      )}
      ${sectionCard(
        "Raw declaration",
        `<details><summary>Read-only config.yaml (redacted)</summary><pre class="fw-code fw-code--diff">${escapeHtml(
          settings?.raw || ""
        )}</pre></details><p class="fw-muted">Raw YAML is not editable here. Use the form above so every change is validated, diffed and revisioned.</p>`,
        { meta: "read-only" }
      )}`;
  }
  return `<div class="fw-page">${pageHeader(
    "Settings",
    "Schema-backed system settings with preview, typed confirmation, atomic writes and exact revisions.",
    settings?.at ? `read ${fmtTime(settings.at)}` : ""
  )}${content}</div>`;
}
