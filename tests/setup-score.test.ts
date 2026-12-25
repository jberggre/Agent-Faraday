import test from "node:test";
import assert from "node:assert/strict";
import type { ModelBenchRecord, SetupCategory } from "../packages/protocol/src/index.ts";
import { median, scoreSetup, starsFor } from "../packages/kernel/src/setup/score.ts";

function row(digest: string, taskId: string, category: SetupCategory, passed: boolean, seconds: number, extra: Partial<ModelBenchRecord> = {}): ModelBenchRecord {
  return { digest, model: digest === "d1" ? "alpha:latest" : "beta:latest", mode: "quick", taskId, category, run: 1, passed, seconds, tokensPerSec: 10, detail: "", at: 1, ...extra };
}

test("stars follow the pass rate", () => {
  assert.equal(starsFor(1), 5);
  assert.equal(starsFor(0.75), 4);
  assert.equal(starsFor(0.5), 3);
  assert.equal(starsFor(0.25), 2);
  assert.equal(starsFor(0), 0);
  assert.equal(starsFor(0.01), 1);
});

test("a model that passed nothing shows zero stars, not one", () => {
  const results = [row("d1", "a", "bugs", false, 1), row("d1", "b", "bugs", false, 1), row("d1", "c", "bugs", false, 1)];
  const bugs = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results }).models[0]!.categories.bugs;
  assert.equal(bugs.stars, 0);
  assert.equal(bugs.passed, 0);
});

test("median handles odd, even and empty lists", () => {
  assert.equal(median([3, 1, 2]), 2);
  assert.equal(median([1, 2, 3, 4]), 2.5);
  assert.equal(median([]), null);
});

test("category scores count passes, stars and medians", () => {
  const results = [row("d1", "a", "bugs", true, 10), row("d1", "b", "bugs", true, 30), row("d1", "c", "bugs", false, 20), row("d1", "x", "code", true, 5)];
  const scored = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results });
  const bugs = scored.models[0]!.categories.bugs;
  assert.deepEqual([bugs.passed, bugs.total, bugs.stars, bugs.medianSeconds], [2, 3, 3, 20]);
  assert.equal(scored.models[0]!.categories.tools.stars, null);
  assert.equal(scored.models[0]!.mode, "quick");
  assert.equal(scored.models[0]!.medianSeconds, 15);
  assert.equal(scored.models[0]!.medianTokensPerSec, 10);
});

test("results from another digest are stale and do not count", () => {
  const results = [row("old", "a", "bugs", true, 1, { model: "alpha:latest" }), row("d1", "a", "bugs", false, 1)];
  const scored = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results });
  assert.equal(scored.models[0]!.categories.bugs.passed, 0);
  assert.equal(scored.models[0]!.categories.bugs.total, 1);
  assert.equal(scored.models[0]!.staleResults, 1);
});

test("full results replace quick ones for the same digest", () => {
  const results = [row("d1", "a", "bugs", false, 1), row("d1", "a", "bugs", true, 2, { mode: "full", run: 1 }), row("d1", "a", "bugs", true, 3, { mode: "full", run: 2 })];
  const scored = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results });
  assert.equal(scored.models[0]!.mode, "full");
  assert.equal(scored.models[0]!.categories.bugs.total, 2);
  assert.equal(scored.models[0]!.categories.bugs.passed, 2);
});

test("recommendation is the best passing model, ties broken by speed, none when nothing passes", () => {
  const installed = [
    { name: "alpha:latest", digest: "d1" },
    { name: "beta:latest", digest: "d2" },
  ];
  const results = [
    row("d1", "a", "bugs", true, 50),
    row("d1", "b", "bugs", true, 50),
    row("d1", "c", "bugs", false, 50),
    row("d2", "a", "bugs", true, 10),
    row("d2", "b", "bugs", false, 10),
    row("d2", "c", "bugs", true, 10),
    row("d2", "x", "code", false, 10),
  ];
  const scored = scoreSetup({ installed, results });
  assert.equal(scored.recommendations.bugs.model, "beta:latest");
  assert.equal(scored.recommendations.bugs.medianSeconds, 10);
  assert.equal(scored.recommendations.code.model, null);
  assert.equal(scored.recommendations.tools.model, null);
  assert.equal(scored.recommendations.tools.passed, 0);
});

test("tied pass counts go to the faster model", () => {
  const installed = [
    { name: "alpha:latest", digest: "d1" },
    { name: "beta:latest", digest: "d2" },
  ];
  const results = [
    row("d1", "a", "bugs", true, 40), row("d1", "b", "bugs", true, 40), row("d1", "c", "bugs", true, 40),
    row("d2", "a", "bugs", true, 4), row("d2", "b", "bugs", true, 4), row("d2", "c", "bugs", true, 4),
  ];
  assert.equal(scoreSetup({ installed, results }).recommendations.bugs.model, "beta:latest");
});

test("quick results still count when a partial full run exists for the same digest", () => {
  const quick = ["a", "b", "c", "d"].map((id) => row("d1", id, "bugs", true, 2));
  const results = [...quick, row("d1", "a", "bugs", false, 9, { mode: "full", run: 1 })];
  const scored = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results }).models[0]!;
  assert.equal(scored.mode, "quick");
  assert.deepEqual([scored.categories.bugs.passed, scored.categories.bugs.total], [4, 4]);
});

test("the mode with the most completed tasks wins, and a tie goes to full", () => {
  const quick = [row("d1", "a", "bugs", true, 1), row("d1", "b", "bugs", true, 1)];
  const full = [row("d1", "a", "bugs", false, 1, { mode: "full", run: 1 }), row("d1", "b", "bugs", false, 1, { mode: "full", run: 1 }), row("d1", "c", "bugs", false, 1, { mode: "full", run: 1 })];
  const installed = [{ name: "alpha:latest", digest: "d1" }];
  assert.equal(scoreSetup({ installed, results: [...quick, ...full] }).models[0]!.mode, "full");
  assert.equal(scoreSetup({ installed, results: [...quick, ...full.slice(0, 2)] }).models[0]!.mode, "full");
});

test("error rows are not counted in pass rate or medians, and are reported as not counted", () => {
  const results = [
    row("d1", "a", "bugs", true, 10),
    row("d1", "b", "bugs", true, 30),
    row("d1", "c", "bugs", false, 999, { status: "error", tokensPerSec: undefined }),
  ];
  const scored = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results }).models[0]!;
  const bugs = scored.categories.bugs;
  assert.deepEqual([bugs.passed, bugs.total, bugs.stars, bugs.medianSeconds, bugs.notCounted], [2, 2, 5, 20, 1]);
  assert.equal(scored.medianSeconds, 20);
});

test("a model whose only rows are errors shows no numbers but reports them", () => {
  const results = [row("d1", "a", "tools", false, 1, { status: "error" })];
  const tools = scoreSetup({ installed: [{ name: "alpha:latest", digest: "d1" }], results }).models[0]!.categories.tools;
  assert.deepEqual([tools.passed, tools.total, tools.stars, tools.notCounted], [0, 0, null, 1]);
});

test("a recommendation needs at least three completed tasks in the category", () => {
  const installed = [{ name: "alpha:latest", digest: "d1" }];
  const two = [row("d1", "a", "bugs", true, 1), row("d1", "b", "bugs", true, 1)];
  assert.equal(scoreSetup({ installed, results: two }).recommendations.bugs.model, null);
  const twoPlusError = [...two, row("d1", "c", "bugs", true, 1, { status: "error" })];
  assert.equal(scoreSetup({ installed, results: twoPlusError }).recommendations.bugs.model, null);
  const three = [...two, row("d1", "c", "bugs", false, 1)];
  assert.equal(scoreSetup({ installed, results: three }).recommendations.bugs.model, "alpha:latest");
});
