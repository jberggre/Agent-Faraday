import { escapeAttr, escapeHtml } from "../ui.js";
import { categoryOf, chipCounts, groupMarketRows } from "./market-groups.js";

const PAGE_SIZE = 8;

function array(value) {
  return Array.isArray(value) ? value : [];
}

function sourceLabel(value) {
  return String(value || "unknown");
}

function statesFor(row) {
  return array(row.tool_states);
}

export function filterMarketRows(rows, { query = "", source = "all", tool = "all", category = "all" } = {}) {
  const needle = String(query || "").trim().toLowerCase();
  return array(rows).filter((row) => {
    if (source !== "all" && sourceLabel(row.source) !== source) return false;
    if (category !== "all" && categoryOf(row) !== category) return false;
    if (needle && !`${row.name || ""} ${row.description || ""} ${row.source || ""}`.toLowerCase().includes(needle)) {
      return false;
    }
    if (tool === "not-checked") {
      return statesFor(row).some((item) => item.state === "unverified");
    }
    if (tool === "shared") {
      return row.status === "shared" || statesFor(row).some((item) => item.state === "shared");
    }
    if (tool !== "all") {
      return statesFor(row).some((item) => item.tool === tool && item.state === "shared");
    }
    return true;
  });
}

function makeRows({ found, enabled, shared, problems }) {
  const installed = new Map(array(enabled).map((row) => [String(row.name || ""), row]));
  const bySkill = new Map();
  for (const item of array(shared)) {
    const name = String(item.skill || "");
    if (!bySkill.has(name)) bySkill.set(name, []);
    bySkill.get(name).push({ tool: String(item.tool || ""), state: String(item.state || "") });
  }
  const issueBySkill = new Map();
  for (const item of array(problems)) {
    const name = String(item.name || "");
    if (!issueBySkill.has(name)) issueBySkill.set(name, []);
    issueBySkill.get(name).push(item);
  }
  const rows = [];
  for (const sourceRow of array(enabled)) {
    rows.push({
      ...sourceRow,
      source: "faraday",
      installed: true,
      status: sourceRow.changed ? "changed" : sourceRow.enabled ? "on" : "off",
      tool_states: bySkill.get(String(sourceRow.name || "")) || [],
      problems: issueBySkill.get(String(sourceRow.name || "")) || [],
    });
  }
  for (const sourceRow of array(found)) {
    if (installed.has(String(sourceRow.name || ""))) continue;
    rows.push({
      ...sourceRow,
      installed: false,
      status: sourceRow.ok ? "found" : "problem",
      tool_states: bySkill.get(String(sourceRow.name || "")) || [],
      problems: issueBySkill.get(String(sourceRow.name || "")) || [],
    });
  }
  return rows.sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
}

function friendlyFinding(warning) {
  const value = String(warning || "");
  if (value.includes("scripts present")) return "This skill folder contains scripts. Faraday does not run them.";
  if (value.includes("invisible Unicode")) return "This file contains invisible characters that can change how text reads.";
  if (value.includes("URL(s)")) return "This file contains web addresses.";
  if (value.includes("ignore earlier instructions")) return "This text asks the model to ignore earlier instructions.";
  if (value.includes("hide things from the user")) return "This text asks the model to hide information from you.";
  if (value.includes("read credentials")) return "This text asks the model to read credentials.";
  if (value.includes("send data somewhere")) return "This text asks the model to send data elsewhere.";
  return value;
}

function badge(row) {
  const state = row.changed ? "changed" : row.enabled ? "on" : row.installed ? "off" : row.ok ? "found" : "problem";
  return `<span class="fa-market-badge fa-market-badge--${escapeAttr(state)}">${escapeHtml(state === "changed" ? "changed" : state === "on" ? "on" : state === "off" ? "off" : state)}</span>`;
}

function actionButton(action, row, label, { disabled = false, extra = "" } = {}) {
  return `<button type="button" class="fa-app-secondary fa-market-action" data-market-action="${escapeAttr(action)}" data-market-name="${escapeAttr(row.name || "")}" data-market-source="${escapeAttr(row.source || "")}" data-market-path="${escapeAttr(row.path || "")}"${disabled ? " disabled" : ""}${extra}>${escapeHtml(label)}</button>`;
}

function toolActions(row, busy) {
  const states = new Map(statesFor(row).map((item) => [item.tool, item.state]));
  const skillBusy = String(busy || "").startsWith(`${row.name}:`);
  return ["claude", "agents"].map((tool) => {
    const state = states.get(tool) || "missing";
    if (state === "shared") {
      return actionButton("unshare", { ...row, tool }, "Stop sharing", {
        disabled: skillBusy,
        extra: ` data-market-tool="${escapeAttr(tool)}"`,
      });
    }
    return actionButton("share", { ...row, tool }, `Share with ${tool}`, {
      disabled: !row.enabled || row.changed || skillBusy,
      extra: ` data-market-tool="${escapeAttr(tool)}"`,
    });
  }).join("");
}

function toolSummary(row) {
  const states = statesFor(row);
  const shared = states.filter((item) => item.state === "shared").map((item) => item.tool);
  const unchecked = states.filter((item) => item.state === "unverified").map((item) => item.tool);
  if (!states.length) return '<p class="fa-market-tools">No sharing status yet.</p>';
  return `<p class="fa-market-tools">${shared.length
    ? `Works with ${shared.map((tool) => escapeHtml(tool)).join(", ")}`
    : "Not shared with a checked tool yet"}${unchecked.length
      ? ` · Not checked: ${unchecked.map((tool) => escapeHtml(tool)).join(", ")}`
      : ""}</p>`;
}

function previewHtml(preview, row, sendAlong, busy) {
  if (!preview || preview.name !== row.name || (preview.path && preview.path !== row.path)) return "";
  const warnings = array(preview.warnings);
  const findings = warnings.length
    ? `<ul class="fa-market-findings">${warnings.map((item) => `<li>${escapeHtml(friendlyFinding(item))}</li>`).join("")}</ul>`
    : '<p class="fa-market-clear">No scan findings. A clean scan is not an approval.</p>';
  const body = String(preview.body || "");
  const changedNote = row.changed
    ? `<p class="fa-market-changed">The files changed since they were approved. Review the current text below before approving.</p><p>Approved checksum: <code>${escapeHtml(row.approved_sha256 || "unavailable")}</code><br>Current checksum: <code>${escapeHtml(preview.digest || "unavailable")}</code></p>`
    : "";
  const next = row.changed
    ? actionButton("approve", row, "Approve changes", {
        disabled: Boolean(busy),
        extra: ` data-market-digest="${escapeAttr(preview.digest || "")}"`,
      })
    : row.installed
      ? row.enabled
        ? ""
        : actionButton("enable", row, "Turn on", {
            disabled: Boolean(busy),
            extra: ` data-market-digest="${escapeAttr(preview.digest || "")}"`,
          })
      : actionButton("enable", row, "Turn on", {
          disabled: Boolean(busy),
          extra: ` data-market-digest="${escapeAttr(preview.digest || "")}"`,
        });
  return `<section class="fa-market-review" aria-label="Skill review">
    <h4>Read the skill text before turning it on</h4>
    ${changedNote}${findings}
    <pre class="fa-market-text">${escapeHtml(body)}</pre>
    <label class="fa-market-send"><input type="checkbox" data-market-send-along="${escapeAttr(row.name || "")}"${sendAlong ? " checked" : ""}${row.changed ? " disabled" : ""}> Send this skill text along when a matching task goes to an allowed helper</label>
    ${next ? `<div class="fa-market-actions">${next}</div>` : ""}
  </section>`;
}

function truncateDesc(text, limit) {
  const s = String(text || "");
  return s.length > limit ? `${s.slice(0, limit)}…` : s;
}

function facts(row) {
  const bytes = Number(row.bytes);
  const items = [
    ["Source", sourceLabel(row.source)],
    ["Folder", row.path ? `<code>${escapeHtml(row.path)}</code>` : ""],
    ["Files", Number.isFinite(Number(row.files)) && row.files !== undefined ? String(row.files) : ""],
    ["Size", Number.isFinite(bytes) && row.bytes !== undefined ? `${Math.max(1, Math.round(bytes / 1024))} KB` : ""],
    ["License", row.license ? escapeHtml(row.license) : ""],
  ].filter(([, value]) => value);
  return `<dl class="fa-market-facts">${items.map(([name, value]) => `<dt>${name}</dt><dd>${name === "Source" ? escapeHtml(value) : value}</dd>`).join("")}</dl>`;
}

function detailBody(row, ctx) {
  const { preview, sendAlong, busy } = ctx || {};
  const messages = [
    ...array(row.problems).flatMap((problem) => [
      problem.reason,
      ...array(problem.warnings),
    ]),
    ...array(row.warnings),
  ].filter(Boolean);
  const issueText = messages.length
    ? `<ul class="fa-market-findings">${messages.map((item) => `<li>${escapeHtml(friendlyFinding(item))}</li>`).join("")}</ul>`
    : "";
  const changedText = row.changed
    ? '<p class="fa-market-changed">The files changed since it was approved. Scan the current text before approving it.</p>'
    : "";
  const scanned = preview?.name === row.name && (!preview.path || preview.path === row.path);
  const scanLabel = row.changed ? "Scan changes" : "Scan";
  const scan = actionButton("scan", row, scanLabel, {
    disabled: busy === `${row.name}:scan`,
  });
  const skillBusy = String(busy || "").startsWith(`${row.name}:`);
  const share = row.installed ? toolActions(row, busy) : "";
  const turnOff = row.installed && row.approved
    ? actionButton("disable", row, "Turn off", { disabled: skillBusy })
    : "";
  const usePreview = scanned ? previewHtml(preview, row, sendAlong, skillBusy ? row.name : "") : "";
  return `<p class="fa-market-detail-text">${escapeHtml(row.description || "No description provided.")}</p>${facts(row)}${changedText}${issueText}${toolSummary(row)}<div class="fa-market-actions">${scan}${turnOff}${share}</div>${usePreview}`;
}

function catalogHtml(catalog) {
  const entries = array(catalog?.entries);
  if (!entries.length && !catalog?.reason) return "";
  const reason = catalog?.reason ? `<p>${escapeHtml(catalog.reason)}</p>` : "";
  return `<details class="fa-market-catalog"><summary>Catalog (${entries.length})</summary><ul>${entries.map((item) =>
    `<li><strong>${escapeHtml(item.name || item.id || "Unnamed")}</strong> — ${escapeHtml(item.summary || item.error || "No summary.")}<small>Source: ${escapeHtml(item.source_url || "not listed")}</small><small>${escapeHtml(item.license || "License not listed")} · pinned revision ${escapeHtml(item.commit || "not listed")}</small></li>`
  ).join("")}</ul>${reason}<p>Catalog entries are listings only; Faraday does not download them.</p></details>`;
}

function chipGroup(label, rows, key, current) {
  const counts = chipCounts(rows, key);
  const chip = (value, text, count) =>
    `<button type="button" class="fa-market-chip" data-market-chip="${escapeAttr(key)}" data-value="${escapeAttr(value)}" aria-pressed="${current === value ? "true" : "false"}">${escapeHtml(text)} <span>${count}</span></button>`;
  const all = chip("all", "All", rows.length);
  return `<div class="fa-market-chip-group" role="group" aria-label="${escapeAttr(label)}"><span class="fa-market-chip-label">${escapeHtml(label)}</span>${all}${counts.map((entry) => chip(entry.value, entry.label, entry.count)).join("")}</div>`;
}

function rowKey(row) {
  return `${row.source}:${row.name}`;
}

function itemHtml(row, selected) {
  const key = rowKey(row);
  const current = key === selected ? ' aria-current="true"' : "";
  return `<button type="button" class="fa-market-item" data-market-select="${escapeAttr(key)}"${current}><span class="fa-market-item-name">${escapeHtml(row.name || "")}</span><span class="fa-market-item-desc">${escapeHtml(truncateDesc(row.description, 110))}</span>${badge(row)}</button>`;
}

function groupHtml(group, { open, selected }) {
  const more = group.hidden > 0
    ? `<button type="button" class="fa-app-secondary" data-market-group-more="${escapeAttr(group.id)}">Show ${group.hidden} more</button>`
    : "";
  return `<details class="fa-market-group" data-market-group="${escapeAttr(group.id)}"${open ? " open" : ""}><summary>${escapeHtml(group.label)} (${group.count})</summary><div class="fa-market-items">${group.rows.map((row) => itemHtml(row, selected)).join("")}${more}</div></details>`;
}

function detailHtml(row, ctx) {
  const sendAlong = Object.hasOwn(ctx.sendAlong, row.name) ? ctx.sendAlong[row.name] : row.send_along === true;
  return `<aside class="fa-market-detail" aria-label="Skill details"><header><h3>${escapeHtml(row.name || "Unnamed skill")}</h3>${badge(row)}<button type="button" class="fa-app-secondary" data-market-close-detail>Close</button></header>${detailBody(row, { preview: ctx.preview, sendAlong, busy: ctx.busy })}</aside>`;
}

export function renderMarket({
  found = [],
  enabled = [],
  shared = [],
  problems = [],
  catalog = null,
  loading = false,
  error = "",
  notice = "",
  busy = "",
  preview = null,
  query = "",
  source = "all",
  tool = "all",
  category = "all",
  selected = "",
  openGroups = null,
  groupLimits = {},
  sendAlong = {},
} = {}) {
  const rows = makeRows({ found, enabled, shared, problems });
  const filtered = filterMarketRows(rows, { query, source, tool, category });
  const tools = [...new Set(array(shared).map((row) => String(row.tool || "")).filter(Boolean))].sort();
  const groups = groupMarketRows(filtered, { pageSize: PAGE_SIZE, limits: groupLimits });
  const narrowed = String(query || "").trim() !== "" || source !== "all" || tool !== "all" || category !== "all";
  const isOpen = (group) =>
    groups.length === 1 || narrowed || array(openGroups).includes(group.id)
    || filtered.some((row) => rowKey(row) === selected && categoryOf(row) === group.id);
  const chosen = rows.find((row) => rowKey(row) === selected)
    || (preview?.name ? rows.find((row) => row.name === preview.name) : null);

  const list = loading && !rows.length
    ? '<p class="fa-app-dash-empty">Reading installed and found skills…</p>'
    : groups.length
      ? groups.map((group) => groupHtml(group, { open: isOpen(group), selected: chosen ? rowKey(chosen) : selected })).join("")
      : '<p class="fa-app-dash-empty">No skills match these filters.</p>';
  const errorHtml = error ? `<p class="fa-market-message fa-market-error" role="alert">${escapeHtml(error)}</p>` : "";
  const noticeHtml = notice ? `<p class="fa-market-message" role="status">${escapeHtml(notice)}</p>` : "";
  return `<section class="fa-market" aria-label="Add-ons">
    <header class="fa-market-head"><div><h2>Skills</h2><p>Review the text and scan findings before turning a skill on. Scanning is information, not a safety verdict.</p></div><button type="button" class="fa-app-secondary" data-market-refresh>Refresh</button></header>
    ${errorHtml}${noticeHtml}
    <div class="fa-market-filters">
      <label>Search <input id="fa-market-search" type="search" value="${escapeAttr(query)}" placeholder="Name or description" autocomplete="off"></label>
      <label>Works with <select id="fa-market-tool"><option value="all">Any tool</option><option value="shared"${tool === "shared" ? " selected" : ""}>Shared</option><option value="not-checked"${tool === "not-checked" ? " selected" : ""}>Not checked</option>${tools.map((item) => `<option value="${escapeAttr(item)}"${item === tool ? " selected" : ""}>${escapeHtml(item)}</option>`).join("")}</select></label>
      <span class="fa-market-count">${filtered.length} of ${rows.length} skills · ${groups.length} ${groups.length === 1 ? "group" : "groups"}</span>
    </div>
    <div class="fa-market-chips">${chipGroup("Source", rows, "source", source)}${chipGroup("Category", rows, "category", category)}</div>
    <div class="fa-market-layout">
      <div class="fa-market-groups">${list}</div>
      ${chosen ? detailHtml(chosen, { preview, sendAlong, busy }) : ""}
    </div>
    ${catalogHtml(catalog)}
  </section>`;
}
