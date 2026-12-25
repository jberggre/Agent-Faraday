// Baseline entries deliberately leave out line numbers, so moving code does not change them.
export interface BaselineEntry {
  path: string;
  rule: string;
  text: string;
}

export interface Hit extends BaselineEntry {
  line: number;
}

export interface Comparison {
  added: Hit[];
  removed: BaselineEntry[];
}

function keyOf(e: BaselineEntry): string {
  return `${e.path}\u0000${e.rule}\u0000${e.text}`;
}

function countByKey<T extends BaselineEntry>(items: readonly T[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const item of items) counts.set(keyOf(item), (counts.get(keyOf(item)) ?? 0) + 1);
  return counts;
}

// Multiset comparison: a repeated identical line needs one baseline entry per occurrence.
export function compareToBaseline(hits: readonly Hit[], baseline: readonly BaselineEntry[]): Comparison {
  const hitCounts = countByKey(hits);
  const baseCounts = countByKey(baseline);

  const added: Hit[] = [];
  const seen = new Map<string, number>();
  for (const hit of hits) {
    const k = keyOf(hit);
    const n = (seen.get(k) ?? 0) + 1;
    seen.set(k, n);
    if (n > (baseCounts.get(k) ?? 0)) added.push(hit);
  }

  const removed: BaselineEntry[] = [];
  const baseSeen = new Map<string, number>();
  for (const entry of baseline) {
    const k = keyOf(entry);
    const n = (baseSeen.get(k) ?? 0) + 1;
    baseSeen.set(k, n);
    if (n > (hitCounts.get(k) ?? 0)) removed.push({ path: entry.path, rule: entry.rule, text: entry.text });
  }

  return { added, removed };
}

export function toBaselineEntries(hits: readonly Hit[]): BaselineEntry[] {
  return hits
    .map((h) => ({ path: h.path, rule: h.rule, text: h.text }))
    .sort((a, b) => keyOf(a).localeCompare(keyOf(b)));
}
