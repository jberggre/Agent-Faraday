// Open/closed state of the right utility panel. The Work page and the top bar toggle both read it.
// The flag is stored under the same localStorage key as before.
import { useSyncExternalStore } from "react";

const KEY_RIGHT = "faraday.panel.rightCollapsed";
export const NARROW_PANEL_BREAKPOINT = 1280;

// Pure: the stored flag wins. A narrow window starts collapsed so the chat keeps room to read.
export function initialRightCollapsed(stored: string | null, viewportWidth: number): boolean {
  return stored === "1" || viewportWidth < NARROW_PANEL_BREAKPOINT;
}

// Pure: the label (and tooltip stem) for the top bar toggle.
export function panelToggleLabel(open: boolean): string {
  return open ? "Hide side panel" : "Show side panel";
}

function readStored(): string | null {
  try {
    return window.localStorage.getItem(KEY_RIGHT);
  } catch {
    return null;
  }
}

function writeStored(value: "0" | "1"): void {
  try {
    window.localStorage.setItem(KEY_RIGHT, value);
  } catch {
    // storage may be unavailable; the panel still works for this session
  }
}

let collapsed: boolean | null = null;
const listeners = new Set<() => void>();

export function getRightCollapsed(): boolean {
  if (collapsed === null) {
    collapsed = typeof window === "undefined" ? false : initialRightCollapsed(readStored(), window.innerWidth);
  }
  return collapsed;
}

export function setRightCollapsed(next: boolean): void {
  if (next === getRightCollapsed()) return;
  collapsed = next;
  writeStored(next ? "1" : "0");
  listeners.forEach((listener) => listener());
}

export function toggleRightCollapsed(): void {
  setRightCollapsed(!getRightCollapsed());
}

export function subscribeRight(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useRightCollapsed(): boolean {
  return useSyncExternalStore(subscribeRight, getRightCollapsed, getRightCollapsed);
}
