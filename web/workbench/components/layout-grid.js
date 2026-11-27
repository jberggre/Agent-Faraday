import { escapeAttr, escapeHtml, icon } from "../ui.js";

export function renderWidgetGrid({ widgets, collapsed = [], renderers }) {
  if (!widgets.length) {
    return `<div class="fw-empty"><h3>Home is empty</h3><p>Open Customize and add a panel.</p><button class="fw-btn" type="button" data-action="navigate" data-hash="#/customize">Customize Home</button></div>`;
  }
  return `<div class="fw-widget-grid">${widgets
    .map((key, index) => {
      const isCollapsed = collapsed.includes(key);
      const render = renderers[key];
      return `<section class="fw-widget${isCollapsed ? " is-collapsed" : ""}" data-widget="${escapeAttr(key)}">
        <header class="fw-widget-head">
          <div><span class="fw-widget-index">${String(index + 1).padStart(2, "0")}</span><h2>${escapeHtml(render?.title || key)}</h2></div>
          <div class="fw-widget-tools">
            <button type="button" class="fw-icon-btn" data-action="widget-up" data-widget="${escapeAttr(key)}" aria-label="Move ${escapeAttr(key)} up" ${index === 0 ? "disabled" : ""}>${icon("arrow-up")}</button>
            <button type="button" class="fw-icon-btn" data-action="widget-down" data-widget="${escapeAttr(key)}" aria-label="Move ${escapeAttr(key)} down" ${index === widgets.length - 1 ? "disabled" : ""}>${icon("arrow-down")}</button>
            <button type="button" class="fw-icon-btn" data-action="widget-collapse" data-widget="${escapeAttr(key)}" aria-label="${isCollapsed ? "Expand" : "Collapse"} ${escapeAttr(key)}" aria-expanded="${!isCollapsed}">${icon(isCollapsed ? "chevron-down" : "chevron-up")}</button>
          </div>
        </header>
        ${isCollapsed ? "" : `<div class="fw-widget-body">${render ? render.body : "No renderer."}</div>`}
      </section>`;
    })
    .join("")}</div>`;
}
