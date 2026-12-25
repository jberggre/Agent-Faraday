// Workspace chips on the Work landing: which chips show in the row, and when each workspace was last used.
// The row shows at most MAX_CHIPS workspaces; the rest sit behind a "+N more" chip.

export const MAX_CHIPS = 4;
export const RECENTS_KEY = "faraday.workspaceRecents";

export interface ChipWorkspace {
  id: string;
  name: string;
  path: string;
  private?: boolean;
}

export type RecentMap = Record<string, number>;

export function isSampleWorkspace(ws: Pick<ChipWorkspace, "path" | "name">): boolean {
  return ws.path === "fixtures/calc-demo" || ws.name === "calc-demo" || ws.name === "Calc demo (sample)";
}

// The sample, then the selected workspace, then the most recently used others, until MAX_CHIPS.
// Chips keep the order workspaces were added in; hidden ones keep it too.
export function orderChipWorkspaces<T extends ChipWorkspace>(
  workspaces: T[],
  selectedId: string,
  recents: RecentMap,
  max: number = MAX_CHIPS,
): { visible: T[]; hidden: T[] } {
  const keep = new Set<string>();
  for (const ws of workspaces) if (isSampleWorkspace(ws)) keep.add(ws.id);
  if (workspaces.some((ws) => ws.id === selectedId)) keep.add(selectedId);
  const byRecency = workspaces
    .filter((ws) => !keep.has(ws.id) && (recents[ws.id] ?? 0) > 0)
    .sort((a, b) => (recents[b.id] ?? 0) - (recents[a.id] ?? 0));
  for (const ws of byRecency) {
    if (keep.size >= max) break;
    keep.add(ws.id);
  }
  // Fill any spare room with the remaining workspaces in their added order.
  for (const ws of workspaces) {
    if (keep.size >= max) break;
    keep.add(ws.id);
  }
  const visible = workspaces.filter((ws) => keep.has(ws.id));
  const hidden = workspaces.filter((ws) => !keep.has(ws.id));
  return { visible, hidden };
}

// Keeps only finite, positive timestamps for known workspaces. Anything else is dropped.
export function sanitizeRecents(value: unknown, knownIds: string[]): RecentMap {
  const known = new Set(knownIds);
  const out: RecentMap = {};
  if (!value || typeof value !== "object" || Array.isArray(value)) return out;
  for (const [id, stamp] of Object.entries(value as Record<string, unknown>)) {
    if (known.has(id) && typeof stamp === "number" && Number.isFinite(stamp) && stamp > 0) out[id] = stamp;
  }
  return out;
}

export function touchRecent(recents: RecentMap, id: string, now: number): RecentMap {
  return { ...recents, [id]: now };
}

export function readRecents(knownIds: string[]): RecentMap {
  try {
    const raw = window.localStorage.getItem(RECENTS_KEY);
    return sanitizeRecents(raw ? (JSON.parse(raw) as unknown) : {}, knownIds);
  } catch {
    return {};
  }
}

export function writeRecents(recents: RecentMap): void {
  try {
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(recents));
  } catch {
    // storage unavailable: chips still work, recency just resets on reload
  }
}

// Case-insensitive match of every word in the query against the name and path.
export function filterWorkspaces<T extends ChipWorkspace>(workspaces: T[], query: string): T[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return workspaces;
  return workspaces.filter((ws) => {
    const haystack = `${ws.name} ${ws.path}`.toLowerCase();
    return words.every((word) => haystack.includes(word));
  });
}
