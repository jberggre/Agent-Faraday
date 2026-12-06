import { SECTIONS, SECTION_LABELS } from "../router.js";
import { WALLPAPERS, WIDGET_CATALOG, WIDGETS } from "../state.js";
import { escapeAttr, escapeHtml, icon, sectionCard } from "../ui.js";

function orderedRows(items, allowed, labels, kind) {
  return `<ul class="fw-order-list">${items
    .map((key, index) => `<li data-key="${escapeAttr(key)}">
      <span class="fw-order-name">${escapeHtml(labels[key] || WIDGET_CATALOG[key]?.title || key)}</span>
      <span class="fw-order-kind">${escapeHtml(allowed[key] || kind)}</span>
      <button type="button" class="fw-icon-btn" data-action="${kind}-up" data-key="${escapeAttr(key)}" aria-label="Move ${escapeAttr(key)} up" ${index === 0 ? "disabled" : ""}>${icon("arrow-up")}</button>
      <button type="button" class="fw-icon-btn" data-action="${kind}-down" data-key="${escapeAttr(key)}" aria-label="Move ${escapeAttr(key)} down" ${index === items.length - 1 ? "disabled" : ""}>${icon("arrow-down")}</button>
    </li>`)
    .join("")}</ul>`;
}

const WALLPAPER_LABELS = { off: "Off", nebula: "Nebula", sparky: "Sparky", vesper: "Vesper", bare: "Bare (TUI)" };

export function renderCustomize({ preferences, busy = false, error = "", saved = "" }) {
  const sidebar = preferences?.sidebar || [];
  const hiddenSections = SECTIONS.filter((section) => !sidebar.includes(section));
  const widgets = preferences?.home_widgets || [];
  const hiddenWidgets = WIDGETS.filter((widget) => !widgets.includes(widget));
  return `<div class="fw-customize">
    <header class="fw-page-head"><div><p class="fw-eyebrow">Fixed schema</p><h1>Customize Home</h1><p class="fw-muted">Panels are chosen from a catalogue. Nothing here is arbitrary HTML.</p></div><button type="button" class="fw-btn" data-action="reset-preferences" ${busy ? "disabled" : ""}>Reset defaults</button></header>
    ${error ? `<p class="fw-form-error" role="alert">${escapeHtml(error)}</p>` : ""}
    ${saved ? `<p class="fw-form-note" role="status">${escapeHtml(saved)}</p>` : ""}
    <div class="fw-customize-grid">
      ${sectionCard("Sidebar order", `${orderedRows(sidebar, Object.fromEntries(sidebar.map((key) => [key, "section"])), SECTION_LABELS, "section")}${hiddenSections.length ? `<p class="fw-muted">Hidden: ${hiddenSections.map((key) => escapeHtml(SECTION_LABELS[key])).join(", ")}</p><div class="fw-chip-row">${hiddenSections.map((key) => `<button type="button" class="fw-chip" data-action="add-section" data-key="${escapeAttr(key)}">+ ${escapeHtml(SECTION_LABELS[key])}</button>`).join("")}</div>` : ""}`)}
      ${sectionCard("Home widgets", `${orderedRows(widgets, Object.fromEntries(widgets.map((key) => [key, "widget"])), Object.fromEntries(WIDGETS.map((key) => [key, WIDGET_CATALOG[key].title])), "widget")}${hiddenWidgets.length ? `<div class="fw-chip-row">${hiddenWidgets.map((key) => `<button type="button" class="fw-chip" data-action="add-widget" data-key="${escapeAttr(key)}">+ ${escapeHtml(WIDGET_CATALOG[key].title)}</button>`).join("")}</div>` : ""}<p class="fw-muted">Collapse controls live on each Home panel. A panel can be removed here and restored from the catalogue.</p>`)}
      ${sectionCard("Wallpaper", `<div class="fw-choice-row" role="radiogroup" aria-label="Wallpaper">${WALLPAPERS.map((mode) => `<button type="button" class="fw-choice${preferences?.wallpaper === mode ? " is-active" : ""}" role="radio" aria-checked="${preferences?.wallpaper === mode}" data-action="set-wallpaper" data-mode="${escapeAttr(mode)}">${escapeHtml(WALLPAPER_LABELS[mode] || mode)}</button>`).join("")}</div><label class="fw-check"><input type="checkbox" id="fw-reduced-motion" data-action="toggle-reduced-motion" ${preferences?.reduced_motion ? "checked" : ""}> Respect reduced motion</label><p class="fw-muted">Off by default. Low contrast, no alerts, no customer data.</p>`)}
      ${sectionCard("Sidebar sections", `<p class="fw-muted">Collapse a section to keep the rail quiet. Order and collapsed state persist for this owner.</p><div class="fw-check-list">${SECTIONS.map((section) => `<label class="fw-check"><input type="checkbox" data-action="toggle-section-collapsed" data-key="${escapeAttr(section)}" ${(preferences?.collapsed || []).includes(section) ? "checked" : ""}> ${escapeHtml(SECTION_LABELS[section])}</label>`).join("")}</div>`)}
    </div>
    <p class="fw-footnote">Changes save through <code>/v1/workbench/preferences</code>. Invalid layouts are refused by the service; the browser never writes markup.</p>
  </div>`;
}
