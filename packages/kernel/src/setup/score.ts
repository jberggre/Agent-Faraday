// Pure scoring for the setup results: per model and category, stars, medians, and a recommendation.
// Only results whose digest matches an installed model count. Older digests are reported as stale.
// Rows saved as status "error" (infrastructure failures) are never scored; they are reported as not counted.

import { BENCH_TASKS } from "./tasks.ts";
import type { ModelBenchRecord, SetupCategory, SetupCategoryScore, SetupModelScore, SetupRecommendation, SetupResults } from "@faraday/protocol";

export const SETUP_CATEGORIES: SetupCategory[] = ["bugs", "code", "tools", "instructions"];

/** A recommendation needs this many completed tasks in the category, so one lucky pass cannot decide it. */
export const MIN_RECOMMENDATION_TASKS = 3;

export function starsFor(passRate: number): number {
  if (passRate <= 0) return 0;
  if (passRate >= 0.9) return 5;
  if (passRate >= 0.75) return 4;
  if (passRate >= 0.5) return 3;
  if (passRate >= 0.25) return 2;
  return 1;
}

export function median(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid]! : (sorted[mid - 1]! + sorted[mid]!) / 2;
}

function round1(value: number | null): number | null {
  return value === null ? null : Math.round(value * 10) / 10;
}

function isScored(row: ModelBenchRecord): boolean {
  return row.status !== "error";
}

function emptyCategory(category: SetupCategory): SetupCategoryScore {
  return { category, passed: 0, total: 0, stars: null, medianSeconds: null, medianTokensPerSec: null, notCounted: 0 };
}

/**
 * The mode whose rows have the most completed tasks. A tie goes to full. Quick and full rows are never mixed,
 * so a partial full run cannot hide a complete quick run.
 */
function chooseMode(rows: ModelBenchRecord[]): SetupModelScore["mode"] {
  const candidates = (["full", "quick"] as const)
    .map((mode) => ({ mode, completed: rows.filter((r) => r.mode === mode && isScored(r)).length, any: rows.some((r) => r.mode === mode) }))
    .filter((c) => c.any);
  if (candidates.length === 0) return null;
  candidates.sort((a, b) => b.completed - a.completed);
  return candidates[0]!.mode;
}

export function scoreSetup(input: { installed: Array<{ name: string; digest: string }>; results: ModelBenchRecord[] }): SetupResults {
  const models: SetupModelScore[] = input.installed.map((model) => {
    const matching = input.results.filter((r) => r.digest === model.digest);
    const stale = input.results.filter((r) => r.model === model.name && r.digest !== model.digest).length;
    const mode = chooseMode(matching);
    const chosen = mode ? matching.filter((r) => r.mode === mode) : [];
    const scored = chosen.filter(isScored);
    const errors = chosen.filter((r) => !isScored(r));
    const categories = Object.fromEntries(SETUP_CATEGORIES.map((c) => [c, emptyCategory(c)])) as SetupModelScore["categories"];
    for (const category of SETUP_CATEGORIES) {
      const rows = scored.filter((r) => r.category === category);
      const notCounted = errors.filter((r) => r.category === category).length;
      if (rows.length === 0 && notCounted === 0) continue;
      const passed = rows.filter((r) => r.passed).length;
      categories[category] = {
        category,
        passed,
        total: rows.length,
        stars: rows.length > 0 ? starsFor(passed / rows.length) : null,
        medianSeconds: round1(median(rows.map((r) => r.seconds))),
        medianTokensPerSec: round1(median(rows.flatMap((r) => (typeof r.tokensPerSec === "number" ? [r.tokensPerSec] : [])))),
        notCounted,
      };
    }
    return {
      name: model.name,
      digest: model.digest,
      mode,
      medianSeconds: round1(median(scored.map((r) => r.seconds))),
      medianTokensPerSec: round1(median(scored.flatMap((r) => (typeof r.tokensPerSec === "number" ? [r.tokensPerSec] : [])))),
      categories,
      staleResults: stale,
      failures: scored.filter((r) => !r.passed).map((r) => ({ title: BENCH_TASKS.find((t) => t.id === r.taskId)?.title ?? r.taskId, category: r.category, run: r.run, detail: r.detail })),
    };
  });

  const recommendations = Object.fromEntries(
    SETUP_CATEGORIES.map((category): [SetupCategory, SetupRecommendation] => {
      const best = models
        .map((m) => ({ m, score: m.categories[category] }))
        .filter((entry) => entry.score.total >= MIN_RECOMMENDATION_TASKS && entry.score.passed > 0)
        .sort((a, b) => {
          const rateA = a.score.passed / a.score.total;
          const rateB = b.score.passed / b.score.total;
          if (rateA !== rateB) return rateB - rateA;
          return (a.score.medianSeconds ?? Infinity) - (b.score.medianSeconds ?? Infinity);
        })[0];
      return [
        category,
        {
          category,
          model: best?.m.name ?? null,
          digest: best?.m.digest ?? null,
          passed: best?.score.passed ?? 0,
          total: best?.score.total ?? 0,
          medianSeconds: best?.score.medianSeconds ?? null,
        },
      ];
    }),
  ) as Record<SetupCategory, SetupRecommendation>;

  return { models, recommendations };
}
