import { escapeAttr, escapeHtml, fmtTime, icon, sectionCard } from "../ui.js";
import { WorkbenchApi } from "../api.js";

const connectorApi = new WorkbenchApi();

function reportConnectorFeedback(node, message, bad = false) {
  if (!node) return;
  node.textContent = message;
  node.className = message
    ? `fw-inline-alert fw-inline-alert--${bad ? "bad" : "ok"}`
    : "";
}

if (globalThis.document?.addEventListener) {
  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (form?.id !== "fw-connector-add-form") return;
    event.preventDefault();
    const feedback = document.querySelector("#fw-connectors-feedback");
    const button = form.querySelector('button[type="submit"]');
    const values = new FormData(form);
    const command = String(values.get("command") || "").trim();
    const url = String(values.get("url") || "").trim();
    const body = {
      name: String(values.get("name") || ""),
      summary: String(values.get("summary") || ""),
      needs: String(values.get("needs") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
      ...(url
        ? { url }
        : {
            command,
            args: String(values.get("args") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean),
          }),
    };
    reportConnectorFeedback(feedback, "");
    if (button) button.disabled = true;
    try {
      await connectorApi.post("/connectors/add", body);
      reportConnectorFeedback(
        feedback,
        "Added. Install it to write its local pack; enabling remains separate."
      );
      form.reset();
      document.querySelector('[data-action="refresh"]')?.click();
    } catch (error) {
      reportConnectorFeedback(
        feedback,
        error?.message || "The connector could not be added.",
        true
      );
    } finally {
      if (button) button.disabled = false;
    }
  });

  document.addEventListener("click", async (event) => {
    const button = event.target?.closest?.("[data-owner-connector]");
    const toggle = event.target?.closest?.("[data-connector-switch]");
    if (toggle) {
      const on = toggle.dataset.connectorSwitch === "enable";
      const id = toggle.dataset.connectorId || "";
      if (on && !globalThis.confirm?.(`Turn on "${id}"? This starts its program on this computer, or contacts its address.`)) return;
      const feedback = document.querySelector("#fw-connectors-feedback");
      toggle.disabled = true;
      reportConnectorFeedback(feedback, on ? "Starting it to see what it can do." : "");
      try {
        const reply = await connectorApi.post(`/connectors/${on ? "enable" : "disable"}`, { id }, { timeoutMs: 60000 });
        reportConnectorFeedback(feedback, on ? `On. It offers ${reply?.tools?.length || 0} tools; each use still asks you.` : "Off.");
        document.querySelector('[data-action="refresh"]')?.click();
      } catch (error) {
        reportConnectorFeedback(feedback, error?.message || "That did not work.", true);
      } finally {
        toggle.disabled = false;
      }
      return;
    }
    if (!button) return;
    const id = button.dataset.ownerConnector || "";
    if (!id || !globalThis.confirm?.(`Remove your connector "${id}"?`)) return;
    const feedback = document.querySelector("#fw-connectors-feedback");
    button.disabled = true;
    reportConnectorFeedback(feedback, "");
    try {
      await connectorApi.post("/connectors/remove", { id });
      reportConnectorFeedback(feedback, `Removed ${id}.`);
      document.querySelector('[data-action="refresh"]')?.click();
    } catch (error) {
      reportConnectorFeedback(
        feedback,
        error?.message || "The connector could not be removed.",
        true
      );
    } finally {
      button.disabled = false;
    }
  });
}

function rowsOf(value) {
  return Array.isArray(value?.rows) ? value.rows : [];
}

function stateBadge(state) {
  const value = String(state || "unknown");
  const tone =
    value === "ready"
      ? "ok"
      : value === "needs_setup" || value === "installed_disabled"
        ? "warn"
        : value === "missing-binary"
          ? "bad"
          : "muted";
  const label = value === "not-installed" ? "not installed" : value.replaceAll("_", " ").replaceAll("-", " ");
  return `<span class="fw-badge fw-badge--${tone}">${escapeHtml(label)}</span>`;
}

function envCell(row) {
  const needs = Array.isArray(row.needs) ? row.needs : [];
  if (!needs.length) return "—";
  const missing = new Set(Array.isArray(row.missing_env) ? row.missing_env : []);
  return needs
    .map(
      (name) =>
        `<code class="${missing.has(name) ? "fw-env-missing" : ""}" title="${
          missing.has(name) ? "not set in the control environment" : "set"
        }">${escapeHtml(name)}</code>`
    )
    .join(" ");
}

function setupNote(row) {
  if (row.state !== "needs_setup") return "";
  const missing = Array.isArray(row.missing_env) ? row.missing_env : [];
  if (!missing.length) return "";
  return `<br>${secretForms(missing, row.id || "")}`;
}

function secretForms(names, id = "", scope = "") {
  const connectorId = escapeAttr(id);
  const scopePrefix = scope ? `${escapeAttr(scope)}-` : "";
  return names
    .map(
      (name) => {
        const env = escapeAttr(name);
        const inputId = `fw-secret-${scopePrefix}${connectorId}-${env}`;
        return `<span class="fw-secret-entry"><label class="fw-muted" for="${inputId}">${escapeHtml(name)}</label>
          <span class="fw-inline-actions fw-secret-row"><input id="${inputId}" type="password" autocomplete="off" placeholder="Paste key" data-connector-id="${connectorId}" data-env="${env}">
          <button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-connector-id="${connectorId}" data-action="connector-save-secret" data-env="${env}">Save key</button></span></span>`;
      }
    )
    .join("<br>");
}

function stateNote(row) {
  if (row.state === "not-installed" && row.optional) {
    return `<br><span class="fw-muted">${escapeHtml(
      row.reason || "Optional provider; install it only if you want to use it."
    )}</span>`;
  }
  return setupNote(row);
}

function actionCell(row, busy) {
  if (!row.can_install) return `<span class="fw-muted">built in</span>`;
  const id = escapeAttr(row.id || "");
  const disabled = busy === row.id ? " disabled" : "";
  const label = row.installed ? "Reinstall" : "Install";
  return `<span class="fw-inline-actions"><button type="button" class="fw-btn fw-btn--small fw-btn--primary" data-action="connector-install" data-connector="${id}"${disabled}>${icon(
    "plug-circle-plus"
  )} ${label}</button>${row.installed ? `<span class="fw-muted">${row.enabled ? "on" : "installed, off"}</span><button type="button" class="fw-btn fw-btn--small" data-connector-switch="${row.enabled ? "disable" : "enable"}" data-connector-id="${id}">${row.enabled ? "Turn off" : "Turn on"}</button>` : ""}${
    row.owner
      ? `<span class="fw-badge fw-badge--muted">yours</span><button type="button" class="fw-btn fw-btn--small" data-owner-connector="${id}">Remove</button>`
      : ""
  }</span>`;
}

function catalogTable(rows, busy) {
  if (!rows.length) {
    return `<p class="fw-empty-inline">The catalog is empty. <code>config/connectors.yaml</code> declares what can be installed.</p>`;
  }
  return `<div class="fw-table-wrap"><table class="fw-table"><thead><tr>
      <th scope="col">Connector</th><th scope="col">Kind</th><th scope="col">State</th>
      <th scope="col">Environment names</th><th scope="col">Action</th>
    </tr></thead><tbody>${rows
      .map(
        (row) => `<tr>
          <td><strong>${escapeHtml(row.name || row.id)}</strong>${row.owner ? ' <span class="fw-badge fw-badge--muted">yours</span>' : ""}<br><span class="fw-muted">${escapeHtml(
            row.summary || ""
          )}</span><br><code>${escapeHtml(row.id || "")}</code></td>
          <td>${escapeHtml(row.kind || "—")}</td>
          <td>${stateBadge(row.state)}${row.missing_env?.length ? `<br><span class="fw-muted">${row.missing_env.length} missing</span>` : ""}${stateNote(row)}</td>
          <td>${envCell(row)}</td>
          <td>${actionCell(row, busy)}</td>
        </tr>`
      )
      .join("")}</tbody></table></div>`;
}

function resultCard(result) {
  if (!result) return "";
  if (result.ok === false) {
    return sectionCard(
      "Install refused",
      `<div class="fw-inline-alert fw-inline-alert--bad" role="alert"><strong>Nothing was written.</strong> <span>${escapeHtml(
        result.reason || "the control service refused the install"
      )}</span></div>`,
      { meta: result.id || "" }
    );
  }
  const missing = Array.isArray(result.missing_env) ? result.missing_env : [];
  return sectionCard(
    `Installed · ${result.id}`,
    `<dl class="fw-kv">
      <dt>State</dt><dd>${stateBadge(result.state)}</dd>
      <dt>Status</dt><dd>${escapeHtml(result.status || "—")}</dd>
      <dt>Path</dt><dd><code>${escapeHtml(result.path || "—")}</code></dd>
      <dt>Environment names</dt><dd>${missing.length ? missing.map((name) => `<code>${escapeHtml(name)}</code>`).join(" ") : "—"}</dd>
    </dl>
    ${
      missing.length
        ? `<div class="fw-inline-alert fw-inline-alert--warn" role="status"><strong>Needs setup.</strong> ${secretForms(missing, result.id || "", "result")}</div>`
        : ""
    }
    <p class="fw-muted">${escapeHtml(result.next || "The plugin is installed disabled; enable it when you want it to run.")}</p>`,
    { meta: "written to the plugin directory" }
  );
}

export function renderConnectors({
  catalog = null,
  loading = false,
  error = "",
  busy = "",
  notice = "",
  result = null,
} = {}) {
  const rows = rowsOf(catalog);
  const packs = rows.filter((row) => row.kind !== "builtin").length;
  const installed = rows.filter((row) => row.installed && row.kind !== "builtin").length;
  const builtins = rows.length - packs;
  const needsSetup = rows.filter((row) => row.state === "needs_setup").length;
  let content;
  if (!rows.length && loading) {
    content = `<p class="fw-muted">Reading the connector catalog…</p>`;
  } else {
    content = `${
      error ? `<div class="fw-inline-alert fw-inline-alert--bad" role="alert"><strong>Request failed.</strong> <span>${escapeHtml(error)}</span></div>` : ""
    }${notice ? `<div class="fw-inline-alert fw-inline-alert--ok" role="status"><strong>Done.</strong> <span>${escapeHtml(notice)}</span></div>` : ""}
      ${sectionCard(
        "Catalog",
        `${catalog?.owner_file_error ? `<div class="fw-inline-alert fw-inline-alert--bad" role="alert">${escapeHtml(catalog.owner_file_error)}</div>` : ""}${catalogTable(rows, busy)}<p class="fw-muted">One click writes a local plugin pack to <code>~/.faraday/plugins/&lt;id&gt;</code>. Installing never enables it and never reads a credential.</p>`,
        { meta: catalog?.at ? `read ${fmtTime(catalog.at)}` : "" }
      )}
      <div id="fw-connectors-feedback" role="status" aria-live="polite"></div>
      ${sectionCard(
        "Add your own",
        `<p class="fw-muted">This runs a program on this computer. It stays off until you install its pack and enable it separately.</p>
        <form id="fw-connector-add-form" class="fw-form">
          <label>Name <input name="name" maxlength="80" required></label>
          <label>Command <input name="command" maxlength="512" placeholder="Program to run"></label>
          <label>Arguments <textarea name="args" rows="3" placeholder="One argument per line"></textarea></label>
          <label>Environment variable names <textarea name="needs" rows="2" placeholder="One name per line; enter values in the existing secret entry"></textarea></label>
          <label>Summary <input name="summary" maxlength="500"></label>
          <label>HTTPS MCP URL <input name="url" type="url" maxlength="2048" placeholder="Optional; use instead of command"></label>
          <button type="submit" class="fw-btn fw-btn--primary">Add connector</button>
        </form>`,
        { meta: "owner-only" }
      )}
      ${resultCard(result)}`;
  }
  return `<div class="fw-page">
    <header class="fw-page-head">
      <div><p class="fw-eyebrow">Owner connectors</p><h1>Connectors</h1><p class="fw-muted">Every service Faraday can use on this machine, with its install state and the environment names it still needs.</p></div>
      <div class="fw-page-actions"><span class="fw-card-meta">${installed}/${packs} packs installed · ${builtins} built in · ${needsSetup} need setup</span><button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div>
    </header>
    <p class="fw-muted">Add-ons have moved to the App. <button type="button" class="fw-btn fw-btn--small" data-action="open-connections">Open Connections</button></p>
    ${content}
  </div>`;
}
