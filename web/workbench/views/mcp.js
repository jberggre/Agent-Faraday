import { emptyState, escapeAttr, escapeHtml, fmtTime, icon, sectionCard, statusBadge } from "../ui.js";

function object(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function pageHeader(title, detail, meta = "") {
  return `<header class="fw-page-head"><div><p class="fw-eyebrow">Model Context Protocol</p><h1>${escapeHtml(
    title
  )}</h1><p class="fw-muted">${escapeHtml(detail)}</p></div><div class="fw-page-actions">${
    meta ? `<span class="fw-card-meta">${escapeHtml(meta)}</span>` : ""
  }<button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div></header>`;
}

function alertBox(message, tone = "bad") {
  if (!message) return "";
  return `<div class="fw-inline-alert fw-inline-alert--${tone}" role="alert"><strong>${
    tone === "ok" ? "Done." : "MCP request failed."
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

function healthCell(health) {
  if (!health) return { html: statusBadge("not checked") };
  if (health.healthy) return { html: statusBadge("healthy") };
  return { html: statusBadge(health.status || "failed") };
}

function serverRows(servers, health, busy) {
  return servers.map((server) => {
    const name = escapeAttr(server.id || "");
    const healthy = health?.server === server.id ? health : null;
    return [
      `<strong>${escapeHtml(server.id || "—")}</strong><br><span class="fw-muted">${escapeHtml((server.command || []).join(" "))}</span>`,
      statusBadge(server.enabled === false ? "disabled" : server.status || "configured"),
      healthCell(healthy).html,
      escapeHtml((server.agents || []).join(", ") || "—"),
      escapeHtml(`${server.tools_cached || 0}`),
      `<span class="fw-inline-actions">
        <button type="button" class="fw-btn fw-btn--small" data-action="mcp-health" data-server="${name}"${busy ? " disabled" : ""}>Health</button>
        <button type="button" class="fw-btn fw-btn--small" data-action="mcp-select" data-server="${name}"${busy ? " disabled" : ""}>Inspect</button>
      </span>`,
    ];
  });
}

function detailCard({ selected, server, health, tools, toolsLoading, toolsError, tool, argumentsText, call, callLoading, callError, busy }) {
  if (!selected) return "";
  const list = Array.isArray(tools?.tools) ? tools.tools : [];
  const callable = list.filter((entry) => entry.read_only);
  const options = callable.length
    ? callable.map((entry) => `<option value="${escapeAttr(entry.name)}"${entry.name === tool ? " selected" : ""}>${escapeHtml(entry.name)}</option>`).join("")
    : `<option value="">No read-only tool selected</option>`;
  const toolRows = list.map((entry) => [
    `<code>${escapeHtml(entry.name || "—")}</code>`,
    entry.read_only ? statusBadge("read only") : statusBadge("gated"),
    escapeHtml(entry.description || "—"),
    `<details><summary>Schema</summary><pre class="fw-code">${escapeHtml(JSON.stringify(entry.input_schema || {}, null, 2))}</pre></details>`,
  ]);
  const structured = call?.result?.structured;
  const callText =
    call?.result?.text ||
    (structured === null || structured === undefined
      ? ""
      : typeof structured === "string"
        ? structured
        : JSON.stringify(structured, null, 2));
  return sectionCard(
    `MCP server · ${selected}`,
    `${alertBox(toolsError)}${alertBox(callError)}
    <div class="fw-inline-actions"><button type="button" class="fw-btn fw-btn--small" data-action="mcp-health" data-server="${escapeAttr(selected)}"${busy ? " disabled" : ""}>Check health</button><button type="button" class="fw-btn fw-btn--small" data-action="mcp-tools" data-server="${escapeAttr(selected)}"${busy ? " disabled" : ""}>Refresh tools</button></div>
    ${health?.server === selected ? `<p class="fw-muted">Health: ${escapeHtml(health.detail || health.status || "unknown")}${health.latency_ms ? ` · ${health.latency_ms} ms` : ""}</p>` : ""}
    ${toolsLoading ? `<p class="fw-empty-inline">Listing tools from ${escapeHtml(selected)}…</p>` : table(["Tool", "Access", "Description", "Input"], toolRows, "No tools were returned by this server.")}
    ${callable.length ? `<form id="fw-mcp-call-form" class="fw-form-grid" data-server="${escapeAttr(selected)}">
      <label class="fw-form-wide">Read-only tool<select name="tool" id="fw-mcp-tool">${options}</select></label>
      <label class="fw-form-wide">Arguments (JSON object)<textarea id="fw-mcp-arguments" name="arguments" rows="4">${escapeHtml(argumentsText || "{}")}</textarea></label>
      <p class="fw-muted fw-form-wide">This owner test path can call only tools listed as read-only in the registry. Mutating tools stay in agent runs behind the runtime approval gate.</p>
      <div class="fw-form-actions fw-form-wide"><button type="submit" class="fw-btn fw-btn--primary" data-action="mcp-call"${
        callLoading ? " disabled" : ""
      }>Call tool</button></div>
    </form>` : `<p class="fw-muted">No read-only tool is available for an owner test call. Use the tool list above for inspection only.</p>`}
    ${call ? `<div class="fw-form-wide"><p class="fw-muted">Result from <code>${escapeHtml(call.tool || tool || "")}</code>: ${call.success === false ? "tool error" : "ok"}</p><pre class="fw-code">${escapeHtml(String(callText || JSON.stringify(call.result || {}, null, 2)))}</pre></div>` : ""}`,
    { meta: server ? `${server.enabled === false ? "disabled" : "enabled"} · ${server.cwd || ""}` : "" }
  );
}

export function renderMcp({
  mcp = null,
  selected = "",
  server = null,
  health = null,
  tools = null,
  toolsLoading = false,
  toolsError = "",
  healthError = "",
  tool = "",
  argumentsText = "{}",
  call = null,
  callLoading = false,
  callError = "",
  loading = false,
  error = "",
  busy = false,
} = {}) {
  const servers = Array.isArray(mcp?.servers) ? mcp.servers : [];
  const enabledCount = servers.filter((s) => s.enabled !== false).length;
  const cachedTools = servers.reduce((acc, s) => acc + Number(s.tools_cached || 0), 0);
  let content;
  if (!servers.length && loading) {
    content = emptyState("Reading the MCP registry…", "The control service is validating config/mcp_servers.yaml.");
  } else if (!servers.length && error) {
    content = `${alertBox(error)}${emptyState("The MCP registry is unavailable", "No server command is run when its registry cannot be read.")}`;
  } else if (!servers.length) {
    content = emptyState("No MCP servers", "Declare local stdio servers in config/mcp_servers.yaml.");
  } else {
    content = `${alertBox(error)}${alertBox(healthError)}${alertBox(callError)}
      <div class="fa-plug-kpis" aria-label="MCP summary">
        <div class="fa-plug-kpi"><span>Configured servers</span><strong>${servers.length}</strong><small>${enabledCount} enabled</small></div>
        <div class="fa-plug-kpi"><span>Cached tools</span><strong>${cachedTools}</strong><small>${selected ? `inspecting ${escapeHtml(selected)}` : "select a server to inspect"}</small></div>
        <div class="fa-plug-kpi"><span>Health check</span><strong>${health?.server ? (health.healthy ? "Healthy" : escapeHtml(health.status || "Failed")) : "Ready"}</strong><small>${health?.latency_ms ? `${health.latency_ms} ms` : "owner-triggered"}</small></div>
      </div>
      ${sectionCard(
        "Configured servers",
        `${table(["Server", "State", "Health", "Agents", "Cached tools", "Actions"], serverRows(servers, health, busy), "No MCP servers are configured.")}<p class="fw-muted">Only fixed commands from this registry are started. Environment values are passed by name and are never returned by this view.</p>`,
        { meta: mcp?.at ? `read ${fmtTime(mcp.at)} · v${mcp.version || "?"}` : "" }
      )}
      ${detailCard({ selected, server, health, tools, toolsLoading, toolsError, tool, argumentsText, call, callLoading, callError, busy })}`;
  }
  return `<div class="fw-page">${pageHeader(
    "MCP registry",
    "Local tool servers, their available tools, and a read-only test runner.",
    mcp?.at ? `read ${fmtTime(mcp.at)}` : ""
  )}${content}</div>`;
}
