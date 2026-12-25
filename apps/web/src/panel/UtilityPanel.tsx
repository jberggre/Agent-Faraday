import { useEffect, useRef, useState } from "react";
import { keepInView } from "../keepInView.ts";
import type { KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent } from "react";
import { Icon } from "../ui.tsx";
import { DockSection, EnvironmentSection } from "./PanelSections.tsx";
import { TabBody } from "./PanelTabs.tsx";
import type { PanelContext } from "./shared.ts";
import { PANEL_KEY_STEP, PANEL_KEY_STEP_LARGE, PANEL_MENU_TABS, PANEL_TABS, panelMaxWidth } from "./usePanelLayout.ts";
import type { PanelLayout, PanelTab } from "./usePanelLayout.ts";

// Narrow strip that reopens a collapsed sidebar. Shown by WorkPage for the left sidebar.
export function SidebarRail({ layout }: { layout: PanelLayout }) {
  if (!layout.leftCollapsed) return null;
  return (
    <button type="button" className="fa-panel-rail fa-panel-rail-left" onClick={layout.toggleLeft} title="Show sidebar (Ctrl+\)" aria-label="Show sidebar">
      <Icon name="chevron" size={14} />
    </button>
  );
}

type OpenMenu = null | "add" | "overflow" | "options";

// Right-side utility panel. Tabs open from the "+" menu and close with their own button; the header
// scrolls and overflows into "...", and the left edge resizes the width. Environment and the
// instructions and memory dock sit below the tabs.
export function UtilityPanel({ ctx, layout }: { ctx: PanelContext; layout: PanelLayout }) {
  const [menu, setMenu] = useState<OpenMenu>(null);
  const [overflowing, setOverflowing] = useState(false);
  const stripRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ startX: number; startWidth: number } | null>(null);

  // Close any open popup on an outside click or Escape.
  useEffect(() => {
    if (!menu) return;
    const onDown = (event: MouseEvent) => {
      const target = event.target as Element | null;
      if (!target?.closest?.("[data-panel-menu]")) setMenu(null);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenu(null);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menu]);

  // Show the "..." overflow menu only when the tab strip is clipping.
  useEffect(() => {
    const strip = stripRef.current;
    if (!strip) return;
    const check = () => setOverflowing(strip.scrollWidth > strip.clientWidth + 1);
    check();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(check);
    observer.observe(strip);
    return () => observer.disconnect();
  }, [layout.openTabs.length, layout.rightCollapsed, layout.width]);

  // Keep the active tab in view when it changes.
  useEffect(() => {
    const active = stripRef.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    active?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [layout.rightTab, overflowing, layout.width]);

  // Collapsed means gone: no rail, no border, no width. The top bar button brings it back.
  if (layout.rightCollapsed) return null;

  const running = ctx.state.runs.filter((r) => !["done", "failed", "cancelled"].includes(r.status)).length;
  const failed = ctx.state.runs.filter((r) => r.status === "failed").length;
  const countLabel = `${running > 0 ? `${running} running` : ""}${running > 0 && failed > 0 ? " · " : ""}${failed > 0 ? `${failed} failed` : ""}`;
  const hasCount = running > 0 || failed > 0;
  const labelOf = (id: PanelTab) => PANEL_TABS.find((tab) => tab.id === id)?.label ?? id;
  const maxWidth = panelMaxWidth(typeof window === "undefined" ? 1280 : window.innerWidth);

  const onHandleDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    drag.current = { startX: event.clientX, startWidth: layout.width };
    event.currentTarget.setPointerCapture?.(event.pointerId);
    event.preventDefault();
  };
  const onHandleMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const start = drag.current;
    if (start) layout.setWidth(start.startWidth + (start.startX - event.clientX));
  };
  const onHandleUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    drag.current = null;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
  };
  const onHandleKey = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? PANEL_KEY_STEP_LARGE : PANEL_KEY_STEP;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      layout.setWidth(layout.width + step);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      layout.setWidth(layout.width - step);
    }
  };

  return (
    <aside className="fa-panel" aria-label="Utility panel" style={{ width: layout.width }}>
      <div
        className="fa-panel-resize"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize utility panel"
        aria-valuemin={320}
        aria-valuemax={maxWidth}
        aria-valuenow={layout.width}
        tabIndex={0}
        title="Drag to resize. Double-click to reset. Left and Right arrows also resize."
        onPointerDown={onHandleDown}
        onPointerMove={onHandleMove}
        onPointerUp={onHandleUp}
        onPointerCancel={onHandleUp}
        onDoubleClick={layout.resetWidth}
        onKeyDown={onHandleKey}
      />
      <div className="fa-panel-head">
        <div className="fa-panel-add" data-panel-menu>
          <button
            type="button"
            className="fa-panel-add-btn"
            aria-haspopup="menu"
            aria-expanded={menu === "add"}
            aria-label="Open a tool in this panel"
            title="Open a tool"
            onClick={() => setMenu(menu === "add" ? null : "add")}
          >
            <Icon name="plus" size={14} />
          </button>
          {menu === "add" && (
            <div className="fa-panel-menu fa-panel-menu-add" role="menu" aria-label="Tools" ref={keepInView}>
              {PANEL_MENU_TABS.map((tab) => (
                <button
                  type="button"
                  role="menuitem"
                  key={tab.id}
                  onClick={() => {
                    layout.openTab(tab.id);
                    setMenu(null);
                  }}
                >
                  <Icon name={tab.icon} size={14} />
                  <span className="fa-panel-menu-name">{tab.label}</span>
                  {tab.id === "tasks" && hasCount && <span className="fa-panel-count">{countLabel}</span>}
                  {tab.shortcut && <kbd>{tab.shortcut}</kbd>}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="fa-panel-tabs" role="tablist" aria-label="Open tools" ref={stripRef}>
          {layout.openTabs.map((id) => {
            const active = layout.rightTab === id;
            return (
              <div
                key={id}
                role="tab"
                aria-selected={active}
                tabIndex={0}
                title={labelOf(id)}
                className={`fa-panel-tab ${active ? "is-active" : ""}`}
                onClick={() => layout.selectTab(id)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    layout.selectTab(id);
                  }
                }}
              >
                <span className="fa-panel-tab-label">{labelOf(id)}</span>
                <button
                  type="button"
                  className="fa-panel-tab-close"
                  aria-label={`Close ${labelOf(id)}`}
                  title={`Close ${labelOf(id)}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    layout.closeTab(id);
                  }}
                >
                  <Icon name="x" size={14} />
                </button>
              </div>
            );
          })}
        </div>
        {overflowing && (
          <div className="fa-panel-more" data-panel-menu>
            <button type="button" className="fa-panel-icon-btn" aria-haspopup="menu" aria-expanded={menu === "overflow"} aria-label="All open tools" title="All open tools" onClick={() => setMenu(menu === "overflow" ? null : "overflow")}>
              ...
            </button>
            {menu === "overflow" && (
              <div className="fa-panel-menu" role="menu" aria-label="Open tools" ref={keepInView}>
                {layout.openTabs.map((id) => (
                  <button
                    type="button"
                    role="menuitem"
                    key={id}
                    className={layout.rightTab === id ? "is-current" : ""}
                    onClick={() => {
                      layout.selectTab(id);
                      setMenu(null);
                    }}
                  >
                    <span className="fa-panel-menu-name">{labelOf(id)}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        <div className="fa-panel-more" data-panel-menu>
          <button type="button" className="fa-panel-icon-btn" aria-haspopup="menu" aria-expanded={menu === "options"} aria-label="Panel options" title="Panel options" onClick={() => setMenu(menu === "options" ? null : "options")}>
            <Icon name="gear" size={14} />
          </button>
          {menu === "options" && (
            <div className="fa-panel-menu" role="menu" aria-label="Panel options" ref={keepInView}>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  layout.resetWidth();
                  setMenu(null);
                }}
              >
                <span className="fa-panel-menu-name">Reset width</span>
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={layout.openTabs.length === 0}
                onClick={() => {
                  layout.closeAllTabs();
                  setMenu(null);
                }}
              >
                <span className="fa-panel-menu-name">Close all tabs</span>
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenu(null);
                  layout.toggleRight();
                }}
              >
                <span className="fa-panel-menu-name">Hide panel</span>
                <kbd>Ctrl+Shift+\</kbd>
              </button>
            </div>
          )}
        </div>
      </div>
      <div className="fa-panel-body" role="tabpanel">
        {layout.rightTab ? (
          <TabBody tab={layout.rightTab} ctx={ctx} />
        ) : (
          <p className="fa-panel-empty">Nothing open. Use + to open a tool.</p>
        )}
      </div>
      <div className="fa-panel-sections">
        <EnvironmentSection ctx={ctx} />
        <DockSection ctx={ctx} />
      </div>
    </aside>
  );
}
