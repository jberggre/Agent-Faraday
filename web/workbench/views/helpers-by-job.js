/** Helpers by job: which helper Faraday hands each kind of job to, and in what order.
 *
 * One row per job, one column per helper. A cell is a switch: on (with its place in the
 * order), off, or "can't" with the reason the server gave. Every press saves at once to
 * routing.json through POST /v1/workbench/roster; the last change can be undone.
 * Nothing here decides who can do what: the server's grid says so, and this page shows it.
 */

import { escapeAttr, escapeHtml } from "../ui.js";

const rows = (value) => (Array.isArray(value) ? value : []);

/** The two tabs at the top of the Dashboard's Team section. */
export function renderTeamTabs(tab = "positions") {
  const current = tab === "jobs" ? "jobs" : "positions";
  const button = (id, label) =>
    `<button type="button" role="tab" class="fa-connections-tab${current === id ? " is-active" : ""}" data-action="hj-tab" data-hj-tab="${id}" aria-selected="${current === id}">${escapeHtml(label)}</button>`;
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

function helperHeader(helper) {
  const state = helper.off_everywhere ? "off everywhere" : helper.reason || helper.state || "";
  const worked = helper.last_ok ? `last worked ${helper.last_ok_words}` : "never run here";
  return `<th scope="col" class="fa-hj-helper" title="${escapeAttr(`${helper.family}: ${state}`)}">
    <span class="fa-hj-name">${escapeHtml(helper.name)}</span>
    <span class="fa-hj-meta">${escapeHtml(helper.family)}</span>
    <span class="fa-hj-meta">${escapeHtml(state)}</span>
    <span class="fa-hj-meta">${escapeHtml(worked)}</span>
  </th>`;
}

function cell(row, name, value, busy) {
  const data = `data-role="${escapeAttr(row.role)}" data-helper="${escapeAttr(name)}"`;
  const disabled = busy ? " disabled" : "";
  const on = value?.state === "on";
  const label = on ? `${ordinal(value.place)}` : value?.state === "cant" ? "can't" : "off";
  const toggle = `<button type="button" class="fa-hj-switch${on ? " is-on" : ""}" data-action="hj-toggle" ${data} aria-pressed="${on}" aria-label="${escapeAttr(`${name} for ${row.label}: ${on ? "on" : "off"}`)}"${disabled}>${escapeHtml(label)}</button>`;
  const moves = on && row.order.length > 1
    ? `<button type="button" class="fa-hj-move" data-action="hj-move" data-dir="-1" ${data} aria-label="${escapeAttr(`Try ${name} earlier for ${row.label}`)}"${disabled}>↑</button><button type="button" class="fa-hj-move" data-action="hj-move" data-dir="1" ${data} aria-label="${escapeAttr(`Try ${name} later for ${row.label}`)}"${disabled}>↓</button>`
    : "";
  const reason = value?.reason ? `<span class="fa-hj-reason">${escapeHtml(value.reason)}</span>` : "";
  return `<td class="fa-hj-cell is-${escapeAttr(value?.state || "off")}">${toggle}${moves}${reason}</td>`;
}

/** The whole tab: the grid, its notes, and the undo note after a save. */
export function renderHelpersByJob({ grid = null, error = "", busy = false, notice = "", undo = null } = {}) {
  if (error) return `<section class="fa-dash-card"><p class="fa-dash-quiet" role="alert">${escapeHtml(error)}</p></section>`;
  if (!grid) return '<section class="fa-dash-card"><p class="fa-dash-quiet">Reading the helpers…</p></section>';
  const helpers = rows(grid.helpers);
  if (!helpers.length) return '<section class="fa-dash-card"><p class="fa-dash-quiet">No helpers are configured.</p></section>';
  const body = rows(grid.roles).map((row) => {
    const source = row.custom
      ? `<button type="button" class="fa-hj-reset" data-action="hj-reset" data-role="${escapeAttr(row.role)}"${busy ? " disabled" : ""}>Use Faraday's default</button>`
      : '<span class="fa-hj-meta">Faraday\'s default</span>';
    const cells = helpers.map((helper) => cell(row, helper.name, row.cells?.[helper.name], busy)).join("");
    return `<tr><th scope="row" class="fa-hj-job"><span class="fa-hj-name">${escapeHtml(row.label)}</span>${source}</th>${cells}</tr>`;
  }).join("");
  const warnings = rows(grid.warnings).map((line) => `<li>${escapeHtml(line)}</li>`).join("");
  const saved = notice
    ? `<p class="fa-hj-notice" role="status">${escapeHtml(notice)}${undo ? ' <button type="button" data-action="hj-undo">Undo</button>' : ""}</p>`
    : "";
  return `<section class="fa-dash-card fa-hj">
    <h2>Helpers by job</h2>
    <p class="fa-dash-quiet">Switch a helper on or off for each kind of job. Faraday tries the ones that are on in this order. A job you never change follows Faraday's default.</p>
    ${saved}
    <div class="fa-hj-scroll"><table class="fa-dash-table fa-hj-table"><thead><tr><th scope="col">Job</th>${helpers.map(helperHeader).join("")}</tr></thead><tbody>${body}</tbody></table></div>
    ${warnings ? `<ul class="fa-hj-warnings">${warnings}</ul>` : ""}
    <p class="fa-dash-quiet">Turning a helper on doesn't skip asking: a hand-off still needs your approval, or a permission you already gave in that project.</p>
  </section>`;
}
