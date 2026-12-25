import { panelToggleLabel, toggleRightCollapsed, useRightCollapsed } from "./rightPanelStore.ts";

// Sidebar-right glyph: a square with a right column. The column fills when the panel is open.
function SidebarRightIcon({ filled }: { filled: boolean }) {
  return (
    <svg width={18} height={18} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {filled && <rect x="15" y="4" width="6" height="16" rx="1" fill="currentColor" stroke="none" />}
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M15 4v16" />
    </svg>
  );
}

// Top bar toggle for the right utility panel. Rendered on the Work page only.
export function PanelToggleButton() {
  const open = !useRightCollapsed();
  const label = panelToggleLabel(open);
  return (
    <button
      type="button"
      className={`fa-icon-button fa-panel-toggle-button ${open ? "is-active" : ""}`}
      onClick={toggleRightCollapsed}
      aria-label={label}
      aria-pressed={open}
      title={`${label} (Ctrl+Shift+\\)`}
    >
      <SidebarRightIcon filled={open} />
    </button>
  );
}
