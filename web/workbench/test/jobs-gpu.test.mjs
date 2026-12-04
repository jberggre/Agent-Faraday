import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { clickTarget } from "../click-target.js";
import { optimisticGpu, toggleJobGpu } from "../jobs-gpu.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

function fixture() {
  return {
    route: { tab: "dashboard", section: "jobs" },
    jobsData: {
      side_jobs: [{ id: "a", count_gpu: true }, { id: "b", count_gpu: true }],
      day_jobs: [],
      gpu_exempt: [],
    },
    automationsError: "",
  };
}

test("optimisticGpu flips only the named custom job", () => {
  const next = optimisticGpu(fixture().jobsData, "a", false);
  assert.equal(next.side_jobs[0].count_gpu, false);
  assert.equal(next.side_jobs[1].count_gpu, true);
});

test("optimisticGpu records a scheduled automation in gpu_exempt", () => {
  const off = optimisticGpu(fixture().jobsData, "nightly", false);
  assert.deepEqual(off.gpu_exempt, ["nightly"]);
  assert.deepEqual(optimisticGpu(off, "nightly", true).gpu_exempt, []);
});

test("toggling updates that job in place and never changes the route", async () => {
  const state = fixture();
  const route = state.route;
  const calls = [];
  const api = { post: async (path, body) => { calls.push([path, body]); return { ok: true, ...optimisticGpu(state.jobsData, body.id, body.count_gpu) }; } };
  let renders = 0;
  await toggleJobGpu({ state, api, render: () => { renders += 1; }, id: "a", countGpu: false });
  assert.deepEqual(calls, [["/workbench/jobs/toggle-gpu", { id: "a", count_gpu: false }]]);
  assert.equal(state.route, route);
  assert.deepEqual(state.route, { tab: "dashboard", section: "jobs" });
  assert.equal(state.jobsData.side_jobs[0].count_gpu, false);
  assert.equal(state.jobsData.side_jobs[1].count_gpu, true);
  assert.ok(renders >= 1);
});

test("a failed save puts the toggle back and says why", async () => {
  const state = fixture();
  const api = { post: async () => { throw new Error("offline"); } };
  await toggleJobGpu({ state, api, render() {}, id: "a", countGpu: false, requestError: (e) => e.message });
  assert.equal(state.jobsData.side_jobs[0].count_gpu, true);
  assert.match(state.automationsError, /offline/);
});

test("a click on the toggle never resolves to the shell, so it cannot navigate", () => {
  const shell = { classList: { contains: (c) => c === "fa-app-shell" }, closest: () => shell };
  const toggle = { classList: { contains: () => false }, closest: () => toggle };
  const span = { classList: { contains: () => false }, closest: () => shell };
  assert.equal(clickTarget(span, "[data-tab]"), null);
  assert.equal(clickTarget(toggle, '[data-action="jobs-toggle-gpu"]'), toggle);
});

test("app-main saves the toggle on change, and the click handler only stops the event", () => {
  const main = read("app-main.js");
  const click = main.slice(main.indexOf('target.dataset.action === "jobs-toggle-gpu"'));
  assert.match(click.slice(0, 200), /stopPropagation\(\)/);
  assert.doesNotMatch(click.slice(0, 300), /api\.post/);
  assert.match(main, /toggleJobGpu\(\{/);
});
