import { escapeAttr, escapeHtml, fmtTime, icon, sectionCard } from "../ui.js";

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
  const names = missing.map((name) => `<code>${escapeHtml(name)}</code>`).join(", ");
  const guidance = missing.includes("GITHUB_TOKEN")
    ? `Needs a token: add ${names} to the control service environment, then restart the control service.`
    : `Needs setup: set ${names} in the control environment.`;
  return `<br><span class="fw-muted">${guidance}</span>`;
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
  )} ${label}</button>${row.installed ? '<span class="fw-muted">installed</span>' : ""}</span>`;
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
          <td><strong>${escapeHtml(row.name || row.id)}</strong><br><span class="fw-muted">${escapeHtml(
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
        ? `<div class="fw-inline-alert fw-inline-alert--warn" role="status"><strong>${missing.includes("GITHUB_TOKEN") ? "Needs a token." : "Needs setup."}</strong> <span>${
            missing.includes("GITHUB_TOKEN")
              ? `Add <code>GITHUB_TOKEN</code> to the control service environment, restart the service, then enable the plugin.`
              : `Set ${missing.map((name) => `<code>${escapeHtml(name)}</code>`).join(", ")} in the control environment, then enable the plugin.`
          } Values are never shown here.</span></div>`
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
        `${catalogTable(rows, busy)}<p class="fw-muted">One click writes a local plugin pack to <code>~/.faraday/plugins/&lt;id&gt;</code>. Installing never enables it and never reads a credential.</p>`,
        { meta: catalog?.at ? `read ${fmtTime(catalog.at)}` : "" }
      )}
      ${resultCard(result)}`;
  }
  return `<div class="fw-page">
    <header class="fw-page-head">
      <div><p class="fw-eyebrow">Owner connectors</p><h1>Connectors</h1><p class="fw-muted">Every service Faraday can use on this machine, with its install state and the environment names it still needs.</p></div>
      <div class="fw-page-actions"><span class="fw-card-meta">${installed}/${packs} packs installed · ${builtins} built in · ${needsSetup} need setup</span><button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button></div>
    </header>
    ${content}
  </div>`;
}
