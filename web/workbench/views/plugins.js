import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, statusBadge } from "../ui.js";

const SOURCE_LABELS = {
  claude: "Claude",
  copilot: "Copilot",
  gemini: "Gemini",
};

const GROUP_LABELS = {
  email: "Email & Calendar",
  code: "Code",
  design: "Design",
  files: "Files & Notes",
  home: "Home",
  faraday: "Built-in",
  yours: "Yours",
};

const CATEGORIES = [
  ["all", "All"],
  ["verified", "Verified"],
  ["claude", "Claude"],
  ["copilot", "Copilot"],
  ["gemini", "Gemini"],
  ["needs_setup", "Needs setup"],
  ["builtin", "Built-in"],
];

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function list(value) {
  return Array.isArray(value) ? value : [];
}

function pluginsOf(value) {
  return list(value?.plugins);
}

function connectorSlug(item) {
  return String(item?.id || "").replace(/^connector:/, "");
}

function stateDot(tone = "muted", label = "") {
  const cleanTone = tone === "ok" || tone === "warn" || tone === "bad" ? tone : "muted";
  return `<span class="fa-plug-status"><span class="fa-plug-dot fa-plug-dot--${cleanTone}" aria-hidden="true"></span>${escapeHtml(label)}</span>`;
}

function curatedStatusMeta(item) {
  switch (item?.state) {
    case "on":
      return { tone: "ok", label: "Enabled" };
    case "needs_you":
      return { tone: "warn", label: "Needs setup" };
    case "built_in":
      return { tone: "ok", label: "Built in" };
    default:
      return { tone: "muted", label: "Available" };
  }
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "Plugin request failed."
  }</strong> <span>${escapeHtml(message)}</span></div>`;
}

function matchesSearch(haystackParts, query) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return true;
  const text = haystackParts.filter(Boolean).join(" ").toLowerCase();
  return q.split(/\s+/).every((word) => text.includes(word));
}

function filterCurated(items, search, category) {
  return items.filter((item) => {
    if (item?.kind !== "connector") return false;
    if (category === "claude" || category === "copilot" || category === "gemini") return false;
    if (category === "builtin" && item.state !== "built_in") return false;
    if (category === "needs_setup" && item.state !== "needs_you") return false;
    if (category === "verified" && item.state === "built_in") return false;
    return matchesSearch(
      [item.name, item.id, item.summary, item.publisher, item.group, ...(list(item.can)), ...(list(item.needs))],
      search,
    );
  });
}

function filterDirectories(results, search, category) {
  return results.filter((entry) => {
    if (category === "verified" || category === "builtin" || category === "needs_setup") return false;
    if ((category === "claude" || category === "copilot" || category === "gemini") && !list(entry.in).includes(category)) {
      return false;
    }
    return matchesSearch(
      [entry.name, entry.summary, entry.publisher, entry.repository, entry.path, entry.license],
      search,
    );
  });
}

function filterLocalPlugins(rows, search) {
  return rows.filter((plugin) =>
    matchesSearch([plugin.name, plugin.id, plugin.kind, plugin.detail, ...(list(plugin.permissions))], search),
  );
}

function secretFormsMarkup(names, id = "") {
  const connectorId = escapeAttr(id);
  return list(names)
    .map((name) => {
      const env = escapeAttr(name);
      const inputId = `fw-plug-secret-${connectorId}-${env}`;
      return `<div class="fa-plug-secret-field">
        <label class="fw-muted" for="${inputId}">${escapeHtml(name)}</label>
        <div class="fw-secret-row">
          <input id="${inputId}" type="password" autocomplete="off" placeholder="Paste key or token" data-connector-id="${connectorId}" data-env="${env}">
          <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-connector-id="${connectorId}" data-action="connector-save-secret" data-env="${env}">Save key</button>
        </div>
      </div>`;
    })
    .join("");
}

function renderKpiStrip({ localRows, curatedItems, dirResults, dirSources }) {
  const localEnabled = localRows.filter((p) => p.enabled).length;
  const curatedOn = curatedItems.filter((c) => c.kind === "connector" && c.state === "on").length;
  const syncedCount = list(dirSources).filter((d) => Number(d.count || 0) > 0).length;
  return `<div class="fa-plug-kpis" aria-label="Plugin summary">
    <div class="fa-plug-kpi"><span>Local plugins</span><strong>${localRows.length}</strong><small>${localEnabled} enabled</small></div>
    <div class="fa-plug-kpi"><span>Curated add-ons</span><strong>${curatedItems.filter((c) => c.kind === "connector").length}</strong><small>${curatedOn} active</small></div>
    <div class="fa-plug-kpi"><span>Marketplace index</span><strong>${dirResults.length}</strong><small>${syncedCount}/${Math.max(3, list(dirSources).length)} sources cached</small></div>
  </div>`;
}

function renderLocalInstallDrawer(busy) {
  return `<details class="fa-plug-local-details">
    <summary>${icon("folder")} Install local plugin folder (<code>plugin.json</code>)</summary>
    <div class="fa-plug-local-body">
      <form id="fw-plugin-install-form" class="fw-form-grid">
        <label class="fw-form-wide">Plugin directory<input type="text" name="path" id="fw-plugin-path" placeholder="/absolute/path/to/plugin" required autocomplete="off"></label>
        <p class="fw-muted fw-form-wide">Copies a local directory containing <code>plugin.json</code> into <code>~/.faraday/plugins/&lt;id&gt;</code>. Stays disabled until you enable it.</p>
        <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="plugin-install"${
          busy ? " disabled" : ""
        }>Validate and install</button></div>
      </form>
    </div>
  </details>`;
}

function renderCuratedCard(item, selectedItem, busy) {
  const slug = connectorSlug(item);
  const meta = curatedStatusMeta(item);
  const selected = selectedItem?.kind === "curated" && selectedItem?.id === item.id;
  const tags = [
    GROUP_LABELS[item.group] || item.group || "Add-on",
    item.details?.license,
    ...(list(item.can).slice(0, 2)),
  ].filter(Boolean);
  const canToggle = item.state === "on" || item.state === "off";
  const canInstall = item.state !== "built_in" && item.state !== "on";
  return `<article class="fa-plug-card${selected ? " is-selected" : ""}">
    <div class="fa-plug-card-head">
      <div>
        <h3 class="fa-plug-card-title">${escapeHtml(item.name || slug)}</h3>
        <span class="fa-plug-card-pub">${escapeHtml(item.publisher || "Faraday")}</span>
      </div>
      ${stateDot(meta.tone, meta.label)}
    </div>
    <p class="fa-plug-card-summary">${escapeHtml(item.summary || "Curated Model Context Protocol integration.")}</p>
    <div class="fa-plug-tags">${tags.map((t) => `<span class="fa-plug-tag">${escapeHtml(t)}</span>`).join("")}</div>
    <div class="fa-plug-card-foot">
      <button type="button" class="fw-btn fw-btn--small" data-action="plugins-inspect-item" data-kind="curated" data-id="${escapeAttr(item.id)}">Details</button>
      ${
        canToggle
          ? `<button type="button" class="fw-btn fw-btn--small${item.state === "off" ? " fw-btn--primary" : ""}" data-action="plugins-toggle-curated" data-connector="${escapeAttr(
              slug
            )}" data-enable="${item.state === "off" ? "true" : "false"}"${busy ? " disabled" : ""}>${item.state === "on" ? "Disable" : "Enable"}</button>`
          : canInstall && item.state !== "needs_you"
            ? `<button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="plugins-install-curated" data-connector="${escapeAttr(slug)}"${busy ? " disabled" : ""}>Install</button>`
            : ""
      }
    </div>
  </article>`;
}

function renderDirectoryCard(entry, selectedItem) {
  const key = String(entry?.key || "");
  const selected = selectedItem?.kind === "directory" && selectedItem?.id === key;
  const sources = list(entry?.in).map((id) => SOURCE_LABELS[id] || id);
  const parts = object(entry?.parts);
  const partTags = [
    parts.connections ? "MCP" : "",
    parts.skills ? "Skills" : "",
    parts.hooks ? "Hooks" : "",
  ].filter(Boolean);
  return `<article class="fa-plug-card${selected ? " is-selected" : ""}">
    <div class="fa-plug-card-head">
      <div>
        <h3 class="fa-plug-card-title">${escapeHtml(entry?.name || key)}</h3>
        <span class="fa-plug-card-pub">${escapeHtml(entry?.publisher || entry?.repository || "Community")}</span>
      </div>
      <div class="fa-plug-sources">${sources.map((s) => `<span class="fa-plug-source-pill">${escapeHtml(s)}</span>`).join("")}</div>
    </div>
    <p class="fa-plug-card-summary">${escapeHtml(entry?.summary || entry?.repository || "External directory entry.")}</p>
    <div class="fa-plug-tags">
      ${entry?.license ? `<span class="fa-plug-tag">${escapeHtml(entry.license)}</span>` : ""}
      ${partTags.map((t) => `<span class="fa-plug-tag">${escapeHtml(t)}</span>`).join("")}
      ${entry?.path ? `<span class="fa-plug-tag">${escapeHtml(entry.path)}</span>` : ""}
    </div>
    <div class="fa-plug-card-foot">
      <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="plugins-inspect-item" data-kind="directory" data-id="${escapeAttr(key)}">Inspect &amp; install</button>
    </div>
  </article>`;
}

function renderLocalPluginCard(plugin, selectedItem, selectedId, busy) {
  const id = String(plugin?.id || "");
  const isSelected = (selectedItem?.kind === "local" && selectedItem.id === id) || (!selectedItem && selectedId === id);
  return `<article class="fa-plug-card${isSelected ? " is-selected" : ""}">
    <div class="fa-plug-card-head">
      <div>
        <h3 class="fa-plug-card-title">${escapeHtml(plugin.name || id || "—")}</h3>
        <span class="fa-plug-card-pub"><code>${escapeHtml(id)}</code> · v${escapeHtml(plugin.version || "?")}</span>
      </div>
      ${stateDot(plugin.enabled ? (plugin.healthy ? "ok" : "warn") : "muted", plugin.enabled ? "Enabled" : "Disabled")}
    </div>
    <p class="fa-plug-card-summary">${escapeHtml(plugin.detail || `Local ${plugin.kind || "plugin"} package in ~/.faraday/plugins.`)}</p>
    <div class="fa-plug-tags">
      ${plugin.kind ? `<span class="fa-plug-tag">${escapeHtml(plugin.kind)}</span>` : ""}
      ${plugin.healthy ? `<span class="fa-plug-tag">healthy</span>` : `<span class="fa-plug-tag">needs attention</span>`}
      ${list(plugin.permissions).slice(0, 3).map((perm) => `<span class="fa-plug-tag">${escapeHtml(perm)}</span>`).join("")}
    </div>
    <div class="fa-plug-card-foot">
      <button type="button" class="fw-btn fw-btn--small" data-action="plugin-select" data-plugin="${escapeAttr(id)}"${busy ? " disabled" : ""}>Inspect</button>
      <button type="button" class="fw-btn fw-btn--small${plugin.enabled ? "" : " fw-btn--primary"}" data-action="plugin-${
        plugin.enabled ? "disable" : "enable"
      }" data-plugin="${escapeAttr(id)}"${busy ? " disabled" : ""}>${plugin.enabled ? "Disable" : "Enable"}</button>
      <button type="button" class="fw-btn fw-btn--small fw-btn--danger" data-action="plugin-remove" data-plugin="${escapeAttr(id)}"${busy ? " disabled" : ""}>Remove</button>
    </div>
  </article>`;
}

function renderToolsInventory(tools, dirBusy) {
  const rows = list(tools);
  return `<section class="fa-plug-section">
    <div class="fa-plug-section-head">
      <div>
        <h2>Installed in other AI tools</h2>
        <p class="fw-muted">Read-only inventory from local CLIs (Claude Code, Antigravity, Gemini CLI, Copilot, Qwen, OpenCode).</p>
      </div>
      <button type="button" class="fw-btn fw-btn--small" data-action="plugins-scan-tools"${dirBusy ? " disabled" : ""}>${icon("rotate")} ${
        dirBusy === "scan-tools" ? "Scanning…" : rows.length ? "Rescan CLI tools" : "Scan other CLI tools"
      }</button>
    </div>
    ${
      !rows.length
        ? `<p class="fw-empty-inline">Nothing is scanned automatically. Click <strong>Scan other CLI tools</strong> to check what extensions are installed elsewhere on this machine.</p>`
        : `<div class="fa-plug-tools-grid">${rows
            .map((tool) => {
              const plugins = list(tool.plugins);
              const connections = list(tool.connections);
              return `<div class="fa-plug-tool-card">
                <div class="fa-plug-tool-head"><strong>${escapeHtml(tool.name || tool.tool || "Tool")}</strong><span>${plugins.length} plugins · ${connections.length} MCP</span></div>
                ${
                  tool.error
                    ? `<p class="fw-muted">${escapeHtml(tool.error)}</p>`
                    : `<ul class="fa-plug-tool-list">${
                        plugins.length
                          ? plugins
                              .map(
                                (item) =>
                                  `<li>${stateDot(item.on === false ? "muted" : "ok", item.name || "")}${
                                    item.version ? `<span class="fw-muted">v${escapeHtml(item.version)}</span>` : ""
                                  }</li>`
                              )
                              .join("")
                          : `<li class="fw-muted">No plugins reported</li>`
                      }</ul>`
                }
              </div>`;
            })
            .join("")}</div>`
    }
  </section>`;
}

function renderLocalInspector(plugin, busy) {
  const manifest = object(plugin.manifest);
  const id = escapeAttr(plugin.id || "");
  return `<div class="fa-plug-inspector-head">
      <div>
        <span class="fw-eyebrow">Local plugin</span>
        <h2>${escapeHtml(plugin.name || plugin.id || "Plugin")}</h2>
      </div>
      <button type="button" class="fw-btn fw-btn--small" data-action="plugins-close-inspector" aria-label="Close inspector">Close</button>
    </div>
    <dl class="fw-kv">
      <dt>ID</dt><dd><code>${escapeHtml(plugin.id || "—")}</code></dd>
      <dt>Version</dt><dd>${escapeHtml(plugin.version || "—")}</dd>
      <dt>Kind</dt><dd>${escapeHtml(plugin.kind || "—")}</dd>
      <dt>Status</dt><dd>${plugin.enabled ? statusBadge("enabled") : statusBadge("disabled")}</dd>
      <dt>Health</dt><dd>${plugin.healthy ? statusBadge("available") : statusBadge("unavailable")}</dd>
      <dt>Entrypoint</dt><dd><code>${escapeHtml(plugin.entrypoint || "—")}</code></dd>
      <dt>Path</dt><dd><code>${escapeHtml(plugin.path || "—")}</code></dd>
      <dt>Permissions</dt><dd>${list(plugin.permissions).map((item) => `<code>${escapeHtml(item)}</code>`).join(" ") || "—"}</dd>
      <dt>Environment names</dt><dd>${list(plugin.env_names).map((item) => `<code>${escapeHtml(item)}</code>`).join(" ") || "—"}</dd>
    </dl>
    <p class="fw-muted">${escapeHtml(plugin.detail || "The control process never imports plugin Python. MCP, skill and automation boundaries are the only execution paths.")}</p>
    <details><summary>Manifest (values are redacted)</summary><pre class="fw-code">${escapeHtml(JSON.stringify(manifest, null, 2))}</pre></details>
    <div class="fw-inline-actions">
      <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="plugin-${plugin.enabled ? "disable" : "enable"}" data-plugin="${id}"${busy ? " disabled" : ""}>${plugin.enabled ? "Disable" : "Enable"}</button>
      <button type="button" class="fw-btn fw-btn--danger fw-btn--small" data-action="plugin-remove" data-plugin="${id}"${busy ? " disabled" : ""}>Remove to trash</button>
    </div>`;
}

function renderCuratedInspector(item, busy) {
  const slug = connectorSlug(item);
  const meta = curatedStatusMeta(item);
  const needs = list(item.needs);
  const command = String(item.details?.command || "");
  return `<div class="fa-plug-inspector-head">
      <div>
        <span class="fw-eyebrow">Curated add-on</span>
        <h2>${escapeHtml(item.name || slug)}</h2>
      </div>
      <button type="button" class="fw-btn fw-btn--small" data-action="plugins-close-inspector" aria-label="Close inspector">Close</button>
    </div>
    ${stateDot(meta.tone, meta.label)}
    <p>${escapeHtml(item.summary || "")}</p>
    <dl class="fw-kv">
      <dt>ID</dt><dd><code>${escapeHtml(slug)}</code></dd>
      <dt>Publisher</dt><dd>${escapeHtml(item.publisher || "Faraday")}</dd>
      <dt>Category</dt><dd>${escapeHtml(GROUP_LABELS[item.group] || item.group || "—")}</dd>
      <dt>Runtime</dt><dd><code>${escapeHtml(command || "built in")}</code></dd>
      <dt>Capabilities</dt><dd>${list(item.can).map((c) => `<code>${escapeHtml(c)}</code>`).join(" ") || "—"}</dd>
    </dl>
    ${needs.length ? `<div class="fa-plug-secrets"><h4>Required keys / environment</h4>${secretFormsMarkup(needs, slug)}</div>` : ""}
    <div class="fa-plug-inspector-actions">
      ${
        item.state === "on" || item.state === "off"
          ? `<button type="button" class="fw-btn fw-btn--primary" data-action="plugins-toggle-curated" data-connector="${escapeAttr(slug)}" data-enable="${
              item.state === "off" ? "true" : "false"
            }"${busy ? " disabled" : ""}>${item.state === "on" ? "Turn off" : "Turn on"}</button>`
          : item.state !== "built_in"
            ? `<button type="button" class="fw-btn fw-btn--primary" data-action="plugins-install-curated" data-connector="${escapeAttr(slug)}"${busy ? " disabled" : ""}>Install pack</button>`
            : ""
      }
    </div>`;
}

function renderDirectoryInspector(entry, dirDetail, dirTicked, dirBusy) {
  const key = String(entry?.key || "");
  const commit = String(entry?.commit || "");
  const detail = dirDetail?.entry?.key === key ? dirDetail : null;
  const connections = list(detail?.connections);
  const skills = list(detail?.skills);
  const tickedConns = new Set(list(dirTicked?.connections));
  const tickedSkills = new Set(list(dirTicked?.skills));
  const sources = list(entry?.in).map((id) => SOURCE_LABELS[id] || id);
  const isFetching = dirBusy === key;
  return `<div class="fa-plug-inspector-head">
      <div>
        <span class="fw-eyebrow">Community directory</span>
        <h2>${escapeHtml(entry?.name || key)}</h2>
      </div>
      <button type="button" class="fw-btn fw-btn--small" data-action="plugins-close-inspector" aria-label="Close inspector">Close</button>
    </div>
    <div class="fw-inline-alert fw-inline-alert--warn">
      <strong>Third-party repository.</strong> <span>Not verified by Faraday${sources.length ? ` · listed in ${escapeHtml(sources.join(", "))}` : ""}. Inspect its contents before installing.</span>
    </div>
    <p>${escapeHtml(entry?.summary || "No summary provided by directory.")}</p>
    <dl class="fw-kv">
      <dt>Publisher</dt><dd>${escapeHtml(entry?.publisher || "—")}</dd>
      <dt>Repository</dt><dd><code>${escapeHtml(entry?.repository || "—")}</code></dd>
      ${entry?.path ? `<dt>Subpath</dt><dd><code>${escapeHtml(entry.path)}</code></dd>` : ""}
      <dt>License</dt><dd>${escapeHtml(detail?.license || entry?.license || "unspecified")}</dd>
      <dt>Pinned commit</dt><dd><code>${escapeHtml(commit ? commit.slice(0, 12) : "unpinned")}</code></dd>
    </dl>
    ${
      !detail
        ? `<div class="fa-plug-inspector-actions">
            <button type="button" class="fw-btn fw-btn--primary" data-action="plugins-fetch-directory" data-key="${escapeAttr(key)}" data-commit="${escapeAttr(commit)}"${
              isFetching || !commit ? " disabled" : ""
            }>${isFetching ? "Fetching from GitHub…" : commit ? "Inspect repository parts" : "Sync directories to pin commit"}</button>
          </div>`
        : `<form id="fw-dir-parts-form" data-key="${escapeAttr(key)}" data-commit="${escapeAttr(commit)}" class="fa-plug-parts-form">
            ${
              connections.length
                ? `<div class="fa-plug-parts-group"><h4>MCP Connections (${connections.length})</h4>${connections
                    .map(
                      (row) => `<label class="fa-plug-part-check"><input type="checkbox" data-action="plugins-toggle-part" data-part-kind="connection" data-part-name="${escapeAttr(
                        row.name
                      )}"${tickedConns.has(row.name) ? " checked" : ""}><span><strong>${escapeHtml(row.name)}</strong> <small>${escapeHtml(
                        row.command || row.url || ""
                      )}</small></span></label>`
                    )
                    .join("")}</div>`
                : ""
            }
            ${
              skills.length
                ? `<div class="fa-plug-parts-group"><h4>Skills (${skills.length})</h4>${skills
                    .map(
                      (row) => `<label class="fa-plug-part-check"><input type="checkbox" data-action="plugins-toggle-part" data-part-kind="skill" data-part-name="${escapeAttr(
                        row.name
                      )}"${tickedSkills.has(row.name) ? " checked" : ""}><span><strong>${escapeHtml(row.name)}</strong> <small>${escapeHtml(
                        row.summary || ""
                      )}</small></span></label>`
                    )
                    .join("")}</div>`
                : ""
            }
            ${
              !connections.length && !skills.length
                ? `<p class="fw-muted">This repository has no Faraday-compatible MCP connections or SKILL.md files.</p>`
                : `<div class="fa-plug-inspector-actions"><button type="submit" class="fw-btn fw-btn--primary"${
                    isFetching ? " disabled" : ""
                  }>${isFetching ? "Installing…" : "Install selected parts"}</button></div>`
            }
          </form>`
    }`;
}

export function renderPlugins({
  plugins = null,
  selected = "",
  loading = false,
  error = "",
  busy = false,
  notice = "",
  tab = "marketplace",
  search = "",
  category = "all",
  addons = null,
  directories = null,
  tools = null,
  selectedItem = null,
  dirDetail = null,
  dirTicked = null,
  dirsLoading = false,
  dirBusy = "",
} = {}) {
  const localRows = pluginsOf(plugins);
  const curatedAll = list(addons?.items).filter((item) => item?.kind === "connector");
  const dirResults = list(directories?.results);
  const dirSources = list(directories?.directories);
  const activeTab = tab === "installed" ? "installed" : "marketplace";

  // Resolve active inspector target cleanly, preserving selected="<local-id>" compatibility.
  let inspectorHtml = "";
  if (selectedItem?.kind === "directory") {
    const entry = dirResults.find((r) => r.key === selectedItem.id) || (dirDetail?.entry?.key === selectedItem.id ? dirDetail.entry : null);
    if (entry) inspectorHtml = renderDirectoryInspector(entry, dirDetail, dirTicked, dirBusy);
  } else if (selectedItem?.kind === "curated") {
    const item = curatedAll.find((c) => c.id === selectedItem.id) || null;
    if (item) inspectorHtml = renderCuratedInspector(item, busy);
  } else {
    const targetLocalId = selectedItem?.kind === "local" ? selectedItem.id : selected;
    const localMatch = localRows.find((p) => p.id === targetLocalId) || null;
    if (localMatch) inspectorHtml = renderLocalInspector(localMatch, busy);
  }

  let body;
  if (!localRows.length && !curatedAll.length && !dirResults.length && loading) {
    body = emptyState("Reading the plugin registry…", "Loading local plugins, curated add-ons, and cached directories.");
  } else if (!localRows.length && !curatedAll.length && !dirResults.length && error) {
    body = `${alertBox(error)}${emptyState("The plugin registry is unavailable", "Check that the Faraday control service is running.")}`;
  } else {
    const filteredCurated = filterCurated(curatedAll, search, category);
    const filteredDirs = filterDirectories(dirResults, search, category);
    const filteredLocal = filterLocalPlugins(localRows, search);
    const installedCurated = curatedAll.filter((item) => item.state === "on" || item.state === "off" || item.state === "needs_you");

    const dirSummaryPills = dirSources.length
      ? `<div class="fa-plug-sync-bar">${dirSources
          .map(
            (src) =>
              `<span class="fa-plug-source-pill">${escapeHtml(src.name || src.id)}: ${Number(src.count || 0)}${
                src.failed ? " (error)" : ""
              }</span>`
          )
          .join("")}</div>`
      : "";

    const catalogMarkup =
      activeTab === "marketplace"
        ? `<div class="fa-plug-sections">
            ${
              filteredCurated.length
                ? `<section class="fa-plug-section">
                    <div class="fa-plug-section-head">
                      <div><h2>Verified &amp; Built-in Integrations</h2><p class="fw-muted">Curated MCP connectors managed safely inside Faraday's boundary.</p></div>
                    </div>
                    <div class="fa-plug-grid">${filteredCurated.map((item) => renderCuratedCard(item, selectedItem, busy)).join("")}</div>
                  </section>`
                : ""
            }
            <section class="fa-plug-section">
              <div class="fa-plug-section-head">
                <div>
                  <h2>Community Marketplace Directories</h2>
                  <p class="fw-muted">Plugins and extensions indexed from Claude, Copilot, and Gemini directories. Reviewed part-by-part before install.</p>
                </div>
                <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="plugins-sync-directories"${dirsLoading ? " disabled" : ""}>${icon("rotate")} ${
                  dirsLoading ? "Syncing…" : "Sync directories"
                }</button>
              </div>
              ${dirSummaryPills}
              ${
                filteredDirs.length
                  ? `<div class="fa-plug-grid">${filteredDirs.map((entry) => renderDirectoryCard(entry, selectedItem)).join("")}</div>`
                  : dirResults.length
                    ? `<p class="fw-empty-inline">No community plugins match your current search or filter.</p>`
                    : `<div class="fw-empty"><h3>Directory cache is empty</h3><p>Click <strong>Sync directories</strong> above to fetch the latest plugin catalogs from GitHub (Claude, Copilot, and Gemini).</p></div>`
              }
            </section>
            ${
              !filteredCurated.length && !filteredDirs.length && search
                ? `<p class="fw-empty-inline">No marketplace plugins match "${escapeHtml(search)}".</p>`
                : ""
            }
          </div>`
        : `<div class="fa-plug-sections">
            <section class="fa-plug-section">
              <div class="fa-plug-section-head">
                <div><h2>Installed in Faraday</h2><p class="fw-muted">Local plugin manifests in <code>~/.faraday/plugins</code> and installed curated packs.</p></div>
              </div>
              ${
                filteredLocal.length || installedCurated.length
                  ? `<div class="fa-plug-grid">${filteredLocal
                      .map((plugin) => renderLocalPluginCard(plugin, selectedItem, selected, busy))
                      .join("")}${installedCurated.map((item) => renderCuratedCard(item, selectedItem, busy)).join("")}</div>`
                  : `<p class="fw-empty-inline">No local plugins or connectors are installed yet. Browse Marketplace or install from a local folder below.</p>`
              }
            </section>
            ${renderToolsInventory(tools, dirBusy)}
          </div>`;

    const installedCount = localRows.length + installedCurated.length;
    const marketCount = curatedAll.length + dirResults.length;

    body = `${alertBox(error)}${notice ? alertBox(notice, "ok") : ""}
      ${renderKpiStrip({ localRows, curatedItems: curatedAll, dirResults, dirSources })}
      <div class="fa-plug-toolbar">
        <div class="fa-plug-tabs" role="tablist" aria-label="Plugin views">
          <button type="button" role="tab" aria-selected="${activeTab === "marketplace"}" class="fa-plug-tab${activeTab === "marketplace" ? " is-active" : ""}" data-action="plugins-tab" data-tab="marketplace">Marketplace <span class="fa-plug-tab-count">${marketCount}</span></button>
          <button type="button" role="tab" aria-selected="${activeTab === "installed"}" class="fa-plug-tab${activeTab === "installed" ? " is-active" : ""}" data-action="plugins-tab" data-tab="installed">Installed <span class="fa-plug-tab-count">${installedCount}</span></button>
        </div>
        <div class="fa-plug-search-wrap">
          <input type="search" id="fw-plugins-search" class="fa-plug-search" placeholder="Search plugins, publishers, capabilities…" value="${escapeAttr(search)}" autocomplete="off">
        </div>
        ${
          activeTab === "marketplace"
            ? `<div class="fa-plug-chips" role="group" aria-label="Filter by source">${CATEGORIES.map(
                ([id, label]) =>
                  `<button type="button" class="fa-plug-chip${category === id ? " is-active" : ""}" data-action="plugins-filter" data-category="${escapeAttr(id)}">${escapeHtml(label)}</button>`
              ).join("")}</div>`
            : ""
        }
      </div>
      <div class="fa-plug-workspace${inspectorHtml ? " has-inspector" : ""}">
        <div class="fa-plug-catalog">${catalogMarkup}</div>
        ${inspectorHtml ? `<aside class="fa-plug-inspector" data-plugins-inspector="true" aria-label="Plugin inspector">${inspectorHtml}</aside>` : ""}
      </div>`;
  }

  return `<div class="fw-page fa-plug-page">
    <header class="fw-page-head">
      <div>
        <p class="fw-eyebrow">Extensions &amp; Marketplace</p>
        <h1>Plugins</h1>
        <p class="fw-muted">Browse verified connectors, Claude/Copilot/Gemini plugin directories, and local Faraday plugins.</p>
      </div>
      <div class="fw-page-actions">
        ${plugins?.at ? `<span class="fw-card-meta">read ${escapeHtml(fmtTime(plugins.at))}</span>` : ""}
        <button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button>
      </div>
    </header>
    ${body}
    ${renderLocalInstallDrawer(busy)}
  </div>`;
}
