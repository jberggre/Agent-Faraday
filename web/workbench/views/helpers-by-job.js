/** Helpers by job: which helper Faraday hands each kind of job to, and in what order.
 *
 * A list of jobs on the left; the picked job's helpers on the right as a numbered list, then
 * the helpers that could be added, then the ones that can't (each reason said once). Every
 * press saves at once to routing.json through POST /v1/workbench/roster; the last change can
 * be undone.
 * Nothing here decides who can do what: the server's grid says so, and this page shows it.
 */

import { escapeAttr, escapeHtml } from "../ui.js";

const rows = (value) => (Array.isArray(value) ? value : []);

/** The two tabs at the top of the Dashboard's Team section. */
export function renderTeamTabs(tab = "positions") {
  const current = tab === "jobs" ? "jobs" : "positions";
  const button = (id, label) =>
    `<button type="button" role="tab" id="fa-team-tab-${id}" class="fa-connections-tab${current === id ? " is-active" : ""}" data-action="hj-tab" data-hj-tab="${id}" aria-selected="${current === id}" aria-controls="fa-team-panel-${id}">${escapeHtml(label)}</button>`;
  return `<div class="fa-jobs-subtabs" role="tablist" aria-label="Team views">${button("positions", "Positions")}${button("jobs", "Helpers by job")}</div>`;
}

/** The job's order with *helper* switched on (added last) or off. */
export function toggledOrder(order, helper) {
  const list = rows(order).map(String);
  return list.includes(helper) ? list.filter((name) => name !== helper) : [...list, helper];
}

/** The job's order with *helper* moved one place up (dir < 0) or down. */
export function movedOrder(order, helper, dir) {
  const list = rows(order).map(String);
  const index = list.indexOf(helper);
  const target = index + (Number(dir) < 0 ? -1 : 1);
  if (index < 0 || target < 0 || target >= list.length) return list;
  [list[index], list[target]] = [list[target], list[index]];
  return list;
}

/** The POST body for one press on the page, or null when the press changes nothing. */
export function saveBody(grid, { action, role, helper = "", dir = 0 }) {
  const row = rows(grid?.roles).find((item) => item.role === role);
  if (!row) return null;
  if (action === "hj-reset") return row.custom ? { role, reset: true } : null;
  if (action === "hj-toggle") return { role, helpers: toggledOrder(row.order, helper) };
  if (action === "hj-move") {
    const next = movedOrder(row.order, helper, dir);
    return next.join("\n") === rows(row.order).join("\n") ? null : { role, helpers: next };
  }
  return null;
}

/** The body that puts *role* back the way it was before a save. */
export function undoBody(grid, role) {
  const row = rows(grid?.roles).find((item) => item.role === role);
  if (!row) return null;
  return row.custom ? { role, helpers: rows(row.order).map(String) } : { role, reset: true };
}

function ordinal(place) {
  const n = Number(place) || 0;
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"}`;
}

const STATUS = Object.freeze({
  ready: ["Ready", "ok"],
  resting: ["Resting", "warn"],
  needs_sign_in: ["Needs sign-in", "warn"],
  not_installed: ["Not installed", "warn"],
  blocked: ["Blocked", "bad"],
});

const capital = (text) => (text ? text[0].toUpperCase() + text.slice(1) : "");

function helperStatus(helper) {
  if (helper.off_everywhere) return '<span class="fa-status">Off everywhere</span>';
  const [word, tone] = STATUS[helper.state] || [capital(String(helper.state || "unknown")), ""];
  return `<span class="fa-status${tone ? ` fa-status--${tone}` : ""}" title="${escapeAttr(helper.reason || word)}">${escapeHtml(word)}</span>`;
}

function helperLine(helper, why) {
  if (why) return capital(why);
  const worked = helper.last_ok ? `last worked ${helper.last_ok_words}` : "never run here";
  return [helper.family, worked].filter(Boolean).join(" · ");
}

/** The job the page shows: the one picked, else the first. */
export function pickedRole(grid, job = "") {
  const roles = rows(grid?.roles);
  return roles.find((row) => row.role === job) || roles[0] || null;
}

/** "3 on, qwen first", or "Nobody on". */
export function jobSummary(row) {
  const order = rows(row?.order);
  const words = order.length ? `${order.length} on, ${order[0]} first` : "Nobody on";
  return row?.custom ? `${words} · your order` : words;
}

function jobList(grid, current) {
  const items = rows(grid.roles).map((row) => {
    const picked = row === current;
    return `<button type="button" class="fa-hj-jobbtn" data-action="hj-job" data-role="${escapeAttr(row.role)}" aria-current="${picked}"><strong>${escapeHtml(row.label)}</strong><span>${escapeHtml(jobSummary(row))}</span></button>`;
  }).join("");
  return `<nav class="fa-hj-joblist" aria-label="Jobs">${items}</nav>`;
}

function orderRow(row, helper, index, busy) {
  const name = helper.name;
  const order = rows(row.order);
  const data = `data-role="${escapeAttr(row.role)}" data-helper="${escapeAttr(name)}"`;
  const why = row.cells?.[name]?.reason || "";
  const move = (dir, glyph, edge) =>
    `<button type="button" class="fa-btn fa-btn--quiet fa-btn--icon" data-action="hj-move" data-dir="${dir}" ${data} aria-label="${escapeAttr(`Try ${name} ${dir < 0 ? "earlier" : "later"} for ${row.label}`)}"${busy || edge ? " disabled" : ""}>${glyph}</button>`;
  const moves = order.length > 1 ? move(-1, "↑", index === 0) + move(1, "↓", index === order.length - 1) : "";
  return `<li class="fa-hj-row">
    <span class="fa-hj-place" aria-label="${escapeAttr(ordinal(index + 1))}">${index + 1}</span>
    <span class="fa-hj-who"><strong>${escapeHtml(name)}</strong><span class="fa-hj-sub${why ? " is-warn" : ""}">${escapeHtml(helperLine(helper, why))}</span></span>
    ${helperStatus(helper)}
    <span class="fa-hj-row-actions">${moves}<button type="button" class="fa-btn fa-btn--quiet fa-btn--icon" data-action="hj-toggle" ${data} aria-pressed="true" aria-label="${escapeAttr(`Switch ${name} off for ${row.label}`)}"${busy ? " disabled" : ""}>✕</button></span>
  </li>`;
}

/** Helpers that can't do *row*, grouped by the server's reason, so each reason is said once. */
export function cantGroups(row, helpers) {
  const groups = new Map();
  for (const helper of rows(helpers)) {
    const value = row?.cells?.[helper.name];
    if (value?.state !== "cant") continue;
    const why = capital(String(value.reason || "can't do this job"));
    groups.set(why, [...(groups.get(why) || []), helper.name]);
  }
  return groups;
}

function jobPanel(row, helpers, busy) {
  const byName = new Map(helpers.map((helper) => [helper.name, helper]));
  const order = rows(row.order).map(String);
  const source = row.custom
    ? `<button type="button" class="fa-btn fa-btn--quiet" data-action="hj-reset" data-role="${escapeAttr(row.role)}"${busy ? " disabled" : ""}>Use Faraday's default</button>`
    : '<span class="fa-hj-source">Faraday\'s default</span>';
  const list = order.length
    ? `<ol class="fa-hj-order">${order.map((name, index) => orderRow(row, byName.get(name) || { name, family: "", state: "" }, index, busy)).join("")}</ol>`
    : '<p class="fa-hj-empty">Nobody is on for this job, so Faraday won\'t hand it out.</p>';
  const addable = helpers.filter((helper) => !order.includes(helper.name) && row.cells?.[helper.name]?.state !== "cant");
  const add = addable.length
    ? `<div class="fa-hj-add"><span class="fa-hj-add-label">Add</span>${addable.map((helper) => `<button type="button" class="fa-hj-chip" data-action="hj-toggle" data-role="${escapeAttr(row.role)}" data-helper="${escapeAttr(helper.name)}" aria-pressed="false" aria-label="${escapeAttr(`Switch ${helper.name} on for ${row.label}`)}"${busy ? " disabled" : ""}>+ ${escapeHtml(helper.name)}</button>`).join("")}</div>`
    : "";
  const groups = cantGroups(row, helpers);
  const count = [...groups.values()].reduce((total, names) => total + names.length, 0);
  const cant = count
    ? `<details class="fa-hj-cant"><summary>${count === 1 ? "1 helper can't" : `${count} helpers can't`} do this job</summary><ul>${[...groups].map(([why, names]) => `<li><span class="fa-hj-cant-who">${escapeHtml(names.join(", "))}</span><span class="fa-hj-cant-why">${escapeHtml(why)}</span></li>`).join("")}</ul></details>`
    : "";
  return `<section class="fa-hj-job" aria-label="${escapeAttr(row.label)}">
    <header class="fa-hj-job-head"><h3>${escapeHtml(row.label)}</h3>${source}</header>
    <p class="fa-hj-hint">Faraday tries these from the top.</p>
    ${list}${add}${cant}
  </section>`;
}

/** The whole tab: a list of jobs, the picked job's helpers in order, and the undo note after a save. */
export function renderHelpersByJob({ grid = null, error = "", busy = false, notice = "", undo = null, job = "" } = {}) {
  if (error) return `<section class="fa-dash-card"><p class="fa-dash-quiet" role="alert">${escapeHtml(error)}</p></section>`;
  if (!grid) return '<section class="fa-dash-card"><p class="fa-dash-quiet">Reading the helpers…</p></section>';
  const helpers = rows(grid.helpers);
  if (!helpers.length) return '<section class="fa-dash-card"><p class="fa-dash-quiet">No helpers are configured.</p></section>';
  const current = pickedRole(grid, job);
  const warnings = rows(grid.warnings).map((line) => `<li>${escapeHtml(line)}</li>`).join("");
  const saved = notice
    ? `<p class="fa-hj-notice" role="status"><span>${escapeHtml(notice)}</span>${undo ? '<button type="button" class="fa-btn" data-action="hj-undo">Undo</button>' : ""}</p>`
    : "";
  return `<section class="fa-hj">
    <div class="fa-hj-head">
      <h2>Helpers by job</h2>
      <p>Pick a job to see which helpers Faraday hands it to, in order. Add, remove or reorder them; a job you never change keeps Faraday's default.</p>
    </div>
    ${saved}
    ${warnings ? `<ul class="fa-hj-warnings">${warnings}</ul>` : ""}
    <div class="fa-hj-split">${jobList(grid, current)}${current ? jobPanel(current, helpers, busy) : ""}</div>
    <p class="fa-hj-foot">Switching a helper on doesn't skip asking: a hand-off still needs your approval, or a permission you already gave in that project.</p>
  </section>`;
}
