// Command palette (Ctrl+K) logic: which commands exist, how a query narrows them, and where the
// highlight moves with the keyboard. Pure functions so the rules are tested without a browser.

export interface PaletteCommand {
  id: string;
  label: string;
  hint: string;
  icon: string;
}

export interface PaletteNavItem {
  id: string;
  label: string;
  hint: string;
  icon: string;
}

// Pages and actions only. Individual sessions and runs are never commands: recent runs live in Work.
export function paletteCommands(nav: PaletteNavItem[]): PaletteCommand[] {
  const pages = nav.map((item): PaletteCommand =>
    item.id === "work"
      ? { id: "open-work", label: "Open Work", hint: item.hint, icon: item.icon }
      : { id: `go-${item.id}`, label: `Go to ${item.label}`, hint: item.hint, icon: item.icon },
  );
  return [
    ...pages,
    { id: "go-control", label: "Go to Settings", hint: "Access, activity record, settings", icon: "control" },
    { id: "live", label: "Open Nebula Live", hint: "Presence layer", icon: "live" },
    { id: "refresh", label: "Refresh local state", hint: "Reload bootstrap", icon: "refresh" },
    { id: "sandbox", label: "Test sandbox now", hint: "Runs a real test of the sandbox on this machine", icon: "shield" },
  ];
}

// Every whitespace-separated word in the query must appear in the label or hint (case ignored).
export function filterCommands<T extends PaletteCommand>(commands: T[], query: string): T[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return commands;
  return commands.filter((command) => {
    const haystack = `${command.label} ${command.hint}`.toLowerCase();
    return words.every((word) => haystack.includes(word));
  });
}

export type PaletteKey = "ArrowDown" | "ArrowUp" | "Home" | "End" | "PageDown" | "PageUp";

export const PALETTE_PAGE_SIZE = 8;

// The new highlighted index. Arrows wrap at the ends; Home, End, PageUp and PageDown clamp.
export function movePaletteIndex(current: number, count: number, key: PaletteKey, pageSize: number = PALETTE_PAGE_SIZE): number {
  if (count <= 0) return 0;
  const last = count - 1;
  switch (key) {
    case "ArrowDown":
      return current >= last ? 0 : current + 1;
    case "ArrowUp":
      return current <= 0 ? last : current - 1;
    case "Home":
      return 0;
    case "End":
      return last;
    case "PageDown":
      return Math.min(last, current + pageSize);
    case "PageUp":
      return Math.max(0, current - pageSize);
  }
}

export function isPaletteKey(key: string): key is PaletteKey {
  return key === "ArrowDown" || key === "ArrowUp" || key === "Home" || key === "End" || key === "PageDown" || key === "PageUp";
}
