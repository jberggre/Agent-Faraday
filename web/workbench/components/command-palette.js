import { escapeAttr, escapeHtml } from "../ui.js";

export const PALETTE_ITEMS = [
  { label: "Go to Home", hint: "overview", hash: "#/home" },
  { label: "New chat", hint: "start a conversation", action: "new-chat" },
  { label: "Open Customize", hint: "layout & wallpaper", hash: "#/customize" },
  { label: "Website", hint: "site, store, knowledge", hash: "#/website" },
  { label: "Network", hint: "probes, tunnel, reachability", hash: "#/network" },
  { label: "Daemons", hint: "services, units, host health", hash: "#/daemons" },
  { label: "Automations", hint: "systemd units and cadence", hash: "#/automations" },
  { label: "Agents", hint: "agents, MCP, plugins, skills", hash: "#/agents" },
  { label: "Providers", hint: "models, routing, health", hash: "#/providers" },
  { label: "Logs", hint: "journal and run history", hash: "#/logs" },
  { label: "Settings", hint: "schema-backed system settings", hash: "#/settings" },
  { label: "Toggle wallpaper", hint: "off → nebula → sparky", action: "cycle-wallpaper" },
  { label: "Toggle sidebar", hint: "Ctrl+B", action: "toggle-sidebar" },
  { label: "Toggle inspector", hint: "Ctrl+R", action: "toggle-inspector" },
];

export function filterPalette(query, items = PALETTE_ITEMS) {
  const text = String(query || "").trim().toLowerCase();
  if (!text) return items;
  return items.filter((item) => `${item.label} ${item.hint}`.toLowerCase().includes(text));
}

export function renderPalette({ open = false, query = "", selected = 0, items = PALETTE_ITEMS } = {}) {
  if (!open) return "";
  const matches = filterPalette(query, items);
  if (!matches.length) {
    return `<div class="fw-palette-backdrop" data-action="palette-close"><div class="fw-palette" role="dialog" aria-modal="true" aria-label="Command palette" data-stop-click="true"><input id="fw-palette-input" placeholder="Type a command…" value="${escapeAttr(query)}" autocomplete="off"><p class="fw-empty-inline">No matching command.</p></div></div>`;
  }
  const rows = matches
    .map(
      (item, index) => `<button type="button" class="fw-palette-row${index === selected ? " is-selected" : ""}" data-action="palette-pick" data-hash="${escapeAttr(item.hash || "")}" data-command="${escapeAttr(item.action || "")}" role="option" aria-selected="${index === selected}">
        <span>${escapeHtml(item.label)}</span><small>${escapeHtml(item.hint)}</small>
      </button>`
    )
    .join("");
  return `<div class="fw-palette-backdrop" data-action="palette-close">
    <div class="fw-palette" role="dialog" aria-modal="true" aria-label="Command palette" data-stop-click="true">
      <input id="fw-palette-input" placeholder="Type a command…" value="${escapeAttr(query)}" autocomplete="off">
      <div class="fw-palette-list" role="listbox">${rows}</div>
      <p class="fw-palette-note">↑↓ move · Enter run · Esc close</p>
    </div>
  </div>`;
}
