import { useCallback, useEffect, useState } from "react";
import { setRightCollapsed, toggleRightCollapsed, useRightCollapsed } from "./rightPanelStore.ts";

export type PanelTab = "changes" | "checks" | "plan" | "browser" | "files" | "terminal" | "side" | "tasks" | "logs" | "artifacts" | "context";

export const PANEL_TABS: Array<{ id: PanelTab; label: string; shortcut?: string; icon: string; inMenu?: boolean }> = [
  { id: "changes", label: "Changes", shortcut: "Ctrl+Shift+D", icon: "pencil" },
  { id: "browser", label: "Browser", shortcut: "Ctrl+Shift+B", icon: "eye" },
  { id: "files", label: "Files", shortcut: "Ctrl+Shift+F", icon: "folder" },
  { id: "terminal", label: "Terminal", shortcut: "Ctrl+`", icon: "terminal" },
  { id: "side", label: "Side chat", shortcut: "Ctrl+;", icon: "children", inMenu: false },
  { id: "checks", label: "Checks", icon: "check" },
  { id: "plan", label: "Plan", icon: "book" },
  { id: "tasks", label: "Background tasks", icon: "clock" },
  { id: "logs", label: "Logs", icon: "title" },
  { id: "artifacts", label: "Artifacts", icon: "download" },
  { id: "context", label: "Context", icon: "spark" },
];

// Tabs offered in the "+" menu. Side chat is reached by its shortcut only.
export const PANEL_MENU_TABS = PANEL_TABS.filter((tab) => tab.inMenu !== false);

export const PANEL_MIN_WIDTH = 320;
export const PANEL_DEFAULT_WIDTH = 340;
export const PANEL_MAX_FRACTION = 0.7;
export const PANEL_KEY_STEP = 16;
export const PANEL_KEY_STEP_LARGE = 64;

const KEY_LEFT = "faraday.panel.leftCollapsed";
const KEY_TABS = "faraday.panelTabs";
const KEY_WIDTH = "faraday.panelWidth";

// ---- Open tabs: pure state transitions ----

export interface PanelTabState {
  open: PanelTab[];
  active: PanelTab | null;
}

const KNOWN: PanelTab[] = PANEL_TABS.map((tab) => tab.id);

// Keeps the canonical tab order so the strip never reshuffles.
export function orderPanelTabs(tabs: PanelTab[]): PanelTab[] {
  return KNOWN.filter((id) => tabs.includes(id));
}

export function openPanelTab(state: PanelTabState, tab: PanelTab): PanelTabState {
  const open = state.open.includes(tab) ? state.open : orderPanelTabs([...state.open, tab]);
  return { open, active: tab };
}

// Closing the active tab activates its neighbour (right, else left); closing the last tab leaves the pane empty.
export function closePanelTab(state: PanelTabState, tab: PanelTab): PanelTabState {
  const index = state.open.indexOf(tab);
  if (index === -1) return state;
  const open = state.open.filter((id) => id !== tab);
  if (state.active !== tab) return { open, active: state.active };
  const neighbour = open[index] ?? open[index - 1] ?? null;
  return { open, active: neighbour };
}

// Ctrl+` style toggle: closes the tab when it is already the active one, otherwise opens it.
export function togglePanelTab(state: PanelTabState, tab: PanelTab): PanelTabState {
  return state.active === tab ? closePanelTab(state, tab) : openPanelTab(state, tab);
}

export function closeAllPanelTabs(): PanelTabState {
  return { open: [], active: null };
}

// Stored values may be hand-edited or from an older build: unknown or duplicate ids are dropped.
export function sanitizePanelTabState(raw: unknown): PanelTabState {
  const empty: PanelTabState = { open: [], active: null };
  if (!raw || typeof raw !== "object") return empty;
  const record = raw as { open?: unknown; active?: unknown };
  const listed = Array.isArray(record.open) ? record.open : [];
  const open = orderPanelTabs(listed.filter((id): id is PanelTab => typeof id === "string" && KNOWN.includes(id as PanelTab)));
  const active = typeof record.active === "string" && open.includes(record.active as PanelTab) ? (record.active as PanelTab) : (open[0] ?? null);
  return { open, active };
}

// ---- Keyboard shortcuts: pure matching ----

export type PanelAction = { kind: "open"; tab: PanelTab } | { kind: "toggle-tab"; tab: PanelTab } | { kind: "toggle-left" } | { kind: "toggle-right" };

export interface KeyInput {
  key: string;
  code: string;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  metaKey: boolean;
}

// The panel shortcuts. Ctrl+` toggles the terminal; the others open their tab.
export function matchPanelShortcut(input: KeyInput): PanelAction | null {
  if (!input.ctrlKey || input.altKey || input.metaKey) return null;
  const key = input.key.toLowerCase();
  if (input.code === "Backslash") return { kind: input.shiftKey ? "toggle-right" : "toggle-left" };
  if (input.shiftKey) {
    const map: Record<string, PanelTab> = { d: "changes", b: "browser", f: "files" };
    const tab = map[key];
    return tab ? { kind: "open", tab } : null;
  }
  if (input.key === "`") return { kind: "toggle-tab", tab: "terminal" };
  if (input.key === ";") return { kind: "open", tab: "side" };
  return null;
}

// Shortcuts are ignored while typing in a field or inside the terminal.
export interface FocusLike {
  tagName?: string;
  isContentEditable?: boolean;
  closest?: (selector: string) => unknown;
}

export function isTypingTarget(target: FocusLike | null | undefined): boolean {
  if (!target) return false;
  const tag = (target.tagName ?? "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable) return true;
  return typeof target.closest === "function" && Boolean(target.closest(".fa-terminal, .xterm"));
}

// ---- Width: pure clamping ----

export function panelMaxWidth(viewportWidth: number): number {
  return Math.max(PANEL_MIN_WIDTH, Math.floor(viewportWidth * PANEL_MAX_FRACTION));
}

export function clampPanelWidth(width: number, viewportWidth: number): number {
  const max = panelMaxWidth(viewportWidth);
  if (!Number.isFinite(width)) return Math.min(max, PANEL_DEFAULT_WIDTH);
  return Math.min(max, Math.max(PANEL_MIN_WIDTH, Math.round(width)));
}

export function resizePanelWidth(width: number, delta: number, viewportWidth: number): number {
  return clampPanelWidth(width + delta, viewportWidth);
}

// ---- localStorage helpers ----

function readFlag(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === "1";
  } catch {
    return false;
  }
}

function writeValue(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // storage may be unavailable; the layout still works for this session
  }
}

function readTabState(): PanelTabState {
  try {
    const raw = window.localStorage.getItem(KEY_TABS);
    if (raw === null) return { open: ["changes"], active: "changes" };
    return sanitizePanelTabState(JSON.parse(raw) as unknown);
  } catch {
    return { open: ["changes"], active: "changes" };
  }
}

function readWidth(): number {
  try {
    const raw = window.localStorage.getItem(KEY_WIDTH);
    return raw === null ? PANEL_DEFAULT_WIDTH : Number(raw);
  } catch {
    return PANEL_DEFAULT_WIDTH;
  }
}

function viewport(): number {
  return typeof window === "undefined" ? 1280 : window.innerWidth;
}

export interface PanelLayout {
  leftCollapsed: boolean;
  rightCollapsed: boolean;
  openTabs: PanelTab[];
  rightTab: PanelTab | null;
  width: number;
  toggleLeft: () => void;
  toggleRight: () => void;
  openTab: (tab: PanelTab) => void;
  selectTab: (tab: PanelTab) => void;
  closeTab: (tab: PanelTab) => void;
  closeAllTabs: () => void;
  resetWidth: () => void;
  setWidth: (width: number) => void;
}

// Layout state for the Work screen: sidebars, which tool tabs are open, the panel width, and shortcuts.
// Everything persists in localStorage.
export function usePanelLayout(): PanelLayout {
  const [leftCollapsed, setLeftCollapsed] = useState<boolean>(() => readFlag(KEY_LEFT));
  const rightCollapsed = useRightCollapsed();
  const [tabState, setTabState] = useState<PanelTabState>(() => readTabState());
  const [width, setWidthState] = useState<number>(() => clampPanelWidth(readWidth(), viewport()));

  const commitTabs = useCallback((next: PanelTabState) => {
    setTabState(next);
    writeValue(KEY_TABS, JSON.stringify(next));
  }, []);

  const toggleLeft = useCallback(() => {
    setLeftCollapsed((value) => {
      writeValue(KEY_LEFT, value ? "0" : "1");
      return !value;
    });
  }, []);

  const toggleRight = useCallback(() => toggleRightCollapsed(), []);

  const expandRight = useCallback(() => setRightCollapsed(false), []);

  const openTab = useCallback(
    (tab: PanelTab) => {
      setTabState((current) => {
        const next = openPanelTab(current, tab);
        writeValue(KEY_TABS, JSON.stringify(next));
        return next;
      });
      expandRight();
    },
    [expandRight],
  );

  const selectTab = useCallback(
    (tab: PanelTab) => {
      setTabState((current) => {
        const next = { open: current.open.includes(tab) ? current.open : orderPanelTabs([...current.open, tab]), active: tab };
        writeValue(KEY_TABS, JSON.stringify(next));
        return next;
      });
    },
    [],
  );

  const closeTab = useCallback(
    (tab: PanelTab) => {
      setTabState((current) => {
        const next = closePanelTab(current, tab);
        writeValue(KEY_TABS, JSON.stringify(next));
        return next;
      });
    },
    [],
  );

  const closeAllTabs = useCallback(() => commitTabs(closeAllPanelTabs()), [commitTabs]);

  const setWidth = useCallback((next: number) => {
    const clamped = clampPanelWidth(next, viewport());
    setWidthState(clamped);
    writeValue(KEY_WIDTH, String(clamped));
  }, []);

  const resetWidth = useCallback(() => setWidth(PANEL_DEFAULT_WIDTH), [setWidth]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (isTypingTarget(event.target as FocusLike | null)) return;
      const action = matchPanelShortcut({ key: event.key, code: event.code, ctrlKey: event.ctrlKey, shiftKey: event.shiftKey, altKey: event.altKey, metaKey: event.metaKey });
      if (!action) return;
      event.preventDefault();
      if (action.kind === "toggle-left") toggleLeft();
      else if (action.kind === "toggle-right") toggleRight();
      else if (action.kind === "open") openTab(action.tab);
      else {
        const tab = action.tab;
        setTabState((current) => {
          const next = togglePanelTab(current, tab);
          writeValue(KEY_TABS, JSON.stringify(next));
          return next;
        });
        expandRight();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openTab, toggleLeft, toggleRight, expandRight]);

  // Keep the stored width inside the limits when the window shrinks.
  useEffect(() => {
    const onResize = (): void => setWidthState((current) => clampPanelWidth(current, viewport()));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  return {
    leftCollapsed,
    rightCollapsed,
    openTabs: tabState.open,
    rightTab: tabState.active,
    width,
    toggleLeft,
    toggleRight,
    openTab,
    selectTab,
    closeTab,
    closeAllTabs,
    resetWidth,
    setWidth,
  };
}

// True while the window is at least `px` wide. Updates on resize.
export function useMinWidth(px: number): boolean {
  const query = `(min-width: ${px}px)`;
  const [matches, setMatches] = useState<boolean>(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const media = window.matchMedia(query);
    const onChange = (): void => setMatches(media.matches);
    media.addEventListener("change", onChange);
    onChange();
    return () => media.removeEventListener("change", onChange);
  }, [query]);
  return matches;
}
