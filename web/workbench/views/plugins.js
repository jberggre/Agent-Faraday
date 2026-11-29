import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, sectionCard, statusBadge } from "../ui.js";

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function pluginsOf(value) {
  return Array.isArray(value?.plugins) ? value.plugins : [];
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Owner plugin boundary</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Plugin request failed."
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

function pluginRows(plugins, selected, busy) {
  return plugins.map((plugin) => {
    const id = escapeAttr(plugin.id || "");
    return [
      `<strong>${escapeHtml(plugin.name || plugin.id || "—")}</strong><br><span class="fw-muted">${escapeHtml(
        plugin.id || ""
      )} · v${escapeHtml(plugin.version || "?")}</span>`,
      escapeHtml(plugin.kind || "—"),
      plugin.enabled ? statusBadge("enabled") : statusBadge("disabled"),
      plugin.healthy ? statusBadge("available") : statusBadge("unavailable"),
      escapeHtml((plugin.permissions || []).join(", ") || "—"),
      `<span class="fw-inline-actions">
        <button type="button" class="fw-btn fw-btn--small" data-action="plugin-select" data-plugin="${id}"${
          busy ? " disabled" : ""
        }>Inspect</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="plugin-${
          plugin.enabled ? "disable" : "enable"
        }" data-plugin="${id}"${busy ? " disabled" : ""}>${plugin.enabled ? "Disable" : "Enable"}</button>
        <button type="button" class="fw-btn fw-btn--small fw-btn--danger" data-action="plugin-remove" data-plugin="${id}"${
          busy ? " disabled" : ""
        }>Remove</button>
      </span>`,
    ];
  });
}

function manifestCard(plugin, busy) {
  if (!plugin) return "";
  const manifest = object(plugin.manifest);
  return sectionCard(
    `Plugin · ${plugin.id}`,
    `${alertBox("")}
    <dl class="fw-kv">
      <dt>Name</dt><dd>${escapeHtml(plugin.name || "—")}</dd>
      <dt>Version</dt><dd>${escapeHtml(plugin.version || "—")}</dd>
      <dt>Kind</dt><dd>${escapeHtml(plugin.kind || "—")}</dd>
      <dt>Status</dt><dd>${plugin.enabled ? statusBadge("enabled") : statusBadge("disabled")}</dd>
      <dt>Health</dt><dd>${plugin.healthy ? statusBadge("available") : statusBadge("unavailable")}</dd>
      <dt>Entrypoint</dt><dd><code>${escapeHtml(plugin.entrypoint || "—")}</code></dd>
      <dt>Path</dt><dd><code>${escapeHtml(plugin.path || "—")}</code></dd>
      <dt>Permissions</dt><dd>${(plugin.permissions || []).map((item) => `<code>${escapeHtml(item)}</code>`).join(" ") || "—"}</dd>
      <dt>Environment names</dt><dd>${(plugin.env_names || []).map((item) => `<code>${escapeHtml(item)}</code>`).join(" ") || "—"}</dd>
    </dl>
    <p class="fw-muted">${escapeHtml(plugin.detail || "The control process never imports plugin Python. MCP, skill and automation boundaries are the only execution paths.")}</p>
    <details><summary>Manifest (values are redacted)</summary><pre class="fw-code">${escapeHtml(
      JSON.stringify(manifest, null, 2)
    )}</pre></details>
    <div class="fw-inline-actions">
      <button type="button" class="fw-btn fw-btn--small" data-action="plugin-${plugin.enabled ? "disable" : "enable"}" data-plugin="${escapeAttr(
        plugin.id
      )}"${busy ? " disabled" : ""}>${plugin.enabled ? "Disable" : "Enable"}</button>
      <button type="button" class="fw-btn fw-btn--danger fw-btn--small" data-action="plugin-remove" data-plugin="${escapeAttr(
        plugin.id
      )}"${busy ? " disabled" : ""}>Remove to trash</button>
    </div>`,
    { meta: plugin.healthy ? "local directory" : "files need attention" }
  );
}

export function renderPlugins({ plugins = null, selected = "", loading = false, error = "", busy = false, notice = "" } = {}) {
  const rows = pluginsOf(plugins);
  const current = rows.find((plugin) => plugin.id === selected) || null;
  let content;
  if (!rows.length && loading) {
    content = emptyState("Reading the plugin registry…", "Only local directories with a valid manifest are considered.");
  } else if (!rows.length && error) {
    content = `${alertBox(error)}${emptyState("The plugin registry is unavailable", "Nothing is installed or enabled when the registry cannot be read.")}`;
  } else {
    content = `${alertBox(error)}${notice ? alertBox(notice, "ok") : ""}
      ${sectionCard(
        "Installed plugins",
        `${table(
          ["Plugin", "Kind", "Enabled", "Health", "Permissions", "Actions"],
          pluginRows(rows, selected, busy),
          "No plugins are installed. A local plugin directory stays disabled until the owner enables it."
        )}<p class="fw-muted">Installing copies a local directory into <code>~/.faraday/plugins/&lt;id&gt;</code>. It does not import or run the entrypoint; enabling only grants the declared MCP, skill or automation boundary.</p>`,
        { meta: plugins?.at ? `read ${fmtTime(plugins.at)}` : "" }
      )}
      ${sectionCard(
        "Install from a local directory",
        `<form id="fw-plugin-install-form" class="fw-form-grid">
          <label class="fw-form-wide">Plugin directory<input type="text" name="path" id="fw-plugin-path" placeholder="/absolute/path/to/plugin" required autocomplete="off"></label>
          <p class="fw-muted fw-form-wide">The directory must contain <code>plugin.json</code> with an id, version, relative entrypoint and permissions from the fixed list. Symlinks and path traversal are refused. There is no upload or remote install here.</p>
          <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="plugin-install"${
            busy ? " disabled" : ""
          }>Validate and install</button></div>
        </form>`,
        { meta: "disabled by default" }
      )}
      ${manifestCard(current, busy)}`;
  }
  return `<div class="fw-page">${pageHeader(
    "Plugins",
    "Local plugin manifests, their permissions and health. Installation, enablement and removal are owner actions.",
    plugins?.at ? `read ${fmtTime(plugins.at)}` : ""
  )}<nav class="fw-inline-actions" aria-label="Agent views"><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents">Roster</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/work">Coding runs</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/mcp">MCP registry</button><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/agents/plugins">Plugins</button></nav>${content}</div>`;
}
