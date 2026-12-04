import { SECTION_LABELS, TOOL_SECTIONS } from "../router.js";
import { escapeAttr, escapeHtml, icon } from "../ui.js";

const ICONS = {
  home: "house",
  website: "globe",
  network: "network-wired",
  daemons: "server",
  automations: "clock",
  agents: "robot",
  providers: "plug",
  logs: "file-lines",
  settings: "sliders",
  customize: "palette",
  connectors: "plug-circle-plus",
  autonomy: "gauge-high",
  screen: "display",
};

const TOOL_HINTS = {
  connectors: "Install a service",
  autonomy: "Cadence and focus",
  screen: "Watch the desktop",
};

export function renderNav({ activeSection = "home", activeRoute = "", preferences, collapsed = false }) {
  const order = preferences?.sidebar?.length ? preferences.sidebar : ["home", "website", "network", "daemons", "automations", "agents", "providers", "logs", "settings"];
  const links = order
    .map((section) => {
      const active = activeSection === section;
      const label = SECTION_LABELS[section] || section;
      return `<button type="button" class="fw-nav-link${active ? " is-active" : ""}" data-action="navigate" data-hash="#/${escapeAttr(section)}" aria-current="${active ? "page" : "false"}" aria-label="${escapeAttr(label)}" title="${escapeAttr(label)}">
        ${icon(ICONS[section] || "circle")}<span>${escapeHtml(label)}</span>
      </button>`;
    })
    .join("");
  return `<aside class="fw-sidebar${collapsed ? " is-collapsed" : ""}" aria-label="Workbench sections">
    <div class="fw-brand">
      <a class="fw-brand-mark" href="#/home" data-action="navigate" data-hash="#/home" aria-label="Faraday Home"><img src="/faraday/assets/media/faraday-mark-32.png" srcset="/faraday/assets/media/faraday-mark-32.png 1x, /faraday/assets/media/faraday-mark-192.png 2x" alt=""></a>
      <div class="fw-brand-copy"><strong>Faraday</strong><span>local workbench</span></div>
      <button type="button" class="fw-icon-btn fw-sidebar-toggle" data-action="toggle-sidebar" aria-label="${collapsed ? "Expand" : "Collapse"} sidebar" title="Ctrl+B">${icon(collapsed ? "chevron-right" : "chevron-left")}</button>
    </div>
    <nav class="fw-nav">${links}</nav>
    <div class="fw-nav fw-tools-nav" aria-label="Owner tools">
      <p class="fw-nav-label">Tools</p>
      ${TOOL_SECTIONS.map((name) => {
        const active = activeRoute === name;
        const label = SECTION_LABELS[name] || name;
        return `<button type="button" class="fw-nav-link${active ? " is-active" : ""}" data-action="navigate" data-hash="#/${name}" aria-current="${active ? "page" : "false"}" aria-label="${escapeAttr(label)}" title="${escapeAttr(TOOL_HINTS[name] || label)}">
          ${icon(ICONS[name] || "circle")}<span>${escapeHtml(label)}</span>
        </button>`;
      }).join("")}
    </div>
    <div class="fw-nav fw-nav--foot">
      <a class="fw-nav-link" href="/faraday/app.html#/dashboard" aria-label="Dashboard" title="Open the App Dashboard">${icon("display")}<span>Dashboard</span></a>
      <a class="fw-nav-link" href="/faraday/app.html" aria-label="Main App" title="Open Main App">${icon("sparkles")}<span>Main App</span></a>
      <a class="fw-nav-link" href="/faraday/live.html" aria-label="Live Voice" title="Open Live Voice">${icon("mic")}<span>Live Voice</span></a>
      <button type="button" class="fw-nav-link${activeSection === "customize" ? " is-active" : ""}" data-action="navigate" data-hash="#/customize" aria-current="${activeSection === "customize" ? "page" : "false"}" aria-label="Customize" title="Customize">
        ${icon(ICONS.customize)}<span>Customize</span>
      </button>
    </div>
    <p class="fw-sidebar-note">Owner-only. No cloud account, no telemetry.</p>
  </aside>`;
}
