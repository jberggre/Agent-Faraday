/**
 * API keys panel — renders a table of secrets with edit / remove flows.
 *
 * Never renders secret values; only names, labels and metadata are shown.
 */

import { escapeHtml as esc } from "../ui.js";

/**
 * @param {{
 *   keys?: Array<{name: string, used_by: Array<string>, set: boolean, changed_at: string|null, last_used_ok: string|null}>,
 *   log?: Array<{at: string, name: string, action: string}>,
 *   error?: string,
 *   editing?: string,
 *   confirmRemove?: string,
 *   notice?: string,
 *   loaded?: boolean,
 *   busy?: boolean
 * }} opts
 * @returns {string}
 */
/** A person-readable time: "3 Dec 2026, 21:42" (a bare date stays a date). */
function when(value) {
  const text = String(value || "");
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return esc(text);
  const day = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  if (!text.includes("T")) return esc(day);
  const time = date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return esc(`${day}, ${time}`);
}

export function renderApiKeys({
  keys = [],
  log = [],
  error = "",
  editing = "",
  confirmRemove = "",
  notice = "",
  loaded = true,
  busy = false,
} = {}) {
  // esc is the imported escapeHtml alias
  const disabledAttr = busy ? " disabled" : "";

  let html = '<section class="fa-keys" aria-label="API keys">\n';

  // Error / notice
  if (error) {
    html += `<p class="fa-keys-error">${esc(error)}</p>\n`;
  }
  if (notice) {
    html += `<p class="fa-keys-notice">${esc(notice)}</p>\n`;
  }

  // Loading state
  if (!loaded) {
    html += "<p>Loading keys.</p>\n";
    html += "</section>\n";
    return html;
  }

  // Heading and disclaimer
  html += '<h2>API keys</h2>\n';
  html += `<p>Keys are kept in ~/.config/faraday/secrets.env on this computer (owner-only). Faraday never shows them.</p>\n`;

  // Table
  html += '<table class="fa-keys-table">\n';
  html += "<thead><tr>";
  html += "<th>Key</th>";
  html += "<th>Used by</th>";
  html += "<th>Status</th>";
  html += "<th>Last changed</th>";
  html += "<th>Last worked</th>";
  html += "<th>Actions</th>";
  html += "</tr></thead>\n";
  html += "<tbody>\n";

  for (const key of keys) {
    const name = esc(key.name);
    const isEditing = editing === key.name;
    const isConfirming = confirmRemove === key.name;

    // Status cell
    const statusText = key.set ? "Set" : "Not set";

    // Last changed
    const lastChanged = key.changed_at ? when(key.changed_at) : "\u2014";

    // Last worked
    const lastWorked = key.last_used_ok ? when(key.last_used_ok) : "\u2014";

    // Used by labels
    const usedByLabels = (key.used_by || []).map((l) => esc(l)).join(", ");

    html += "<tr>\n";
    html += `<td data-label="Key">${name}</td>`;
    html += `<td data-label="Used by">${usedByLabels}</td>`;
    html += `<td class="fa-keys-status" data-label="Status">${statusText}</td>`;
    html += `<td data-label="Last changed">${lastChanged}</td>`;
    html += `<td data-label="Last worked">${lastWorked}</td>`;
    html += '<td>\n';

    // Edit button (always shown)
    html += `<button type="button" data-action="key-edit" data-key="${name}"${disabledAttr}>Add or replace</button>\n`;

    // Remove button (only when set)
    if (key.set) {
      html += `<button type="button" data-action="key-remove" data-key="${name}"${disabledAttr}>Remove</button>\n`;
    }

    html += "</td></tr>\n";

    // Edit form row
    if (isEditing) {
      html += `<tr><td colspan="6">\n`;
      html += `<form data-action="key-save" data-key="${name}">\n`;
      html += `<input type="password" name="value" autocomplete="new-password" aria-label="Value for ${name}"${disabledAttr}>\n`;
      html += `<button type="submit"${disabledAttr}>Save</button>\n`;
      html += `<button data-action="key-cancel" type="button"${disabledAttr}>Cancel</button>\n`;
      html += `</form>\n`;
      html += `</td></tr>\n`;
    }

    // Remove confirmation row
    if (isConfirming) {
      html += `<tr><td colspan="6">\n`;
      html += `<p>Remove the ${name} key?</p>\n`;
      html += `<button type="button" data-action="key-remove-yes" data-key="${name}"${disabledAttr}>Remove</button>\n`;
      html += `<button data-action="key-cancel" type="button"${disabledAttr}>Keep</button>\n`;
      html += `</td></tr>\n`;
    }
  }

  html += "</tbody>\n";
  html += "</table>\n";

  // Key log
  html += '<h3>Key log</h3>\n';
  html += '<ol class="fa-keys-log">\n';

  if (log.length === 0) {
    html += "<li>No changes yet.</li>\n";
  } else {
    for (const entry of log) {
      const time = when(entry.at);
      const name2 = esc(entry.name);
      const action = esc(entry.action);
      html += `<li>${time}  ${name2}  ${action}</li>\n`;
    }
  }

  html += "</ol>\n";
  html += "</section>\n";

  return html;
}
