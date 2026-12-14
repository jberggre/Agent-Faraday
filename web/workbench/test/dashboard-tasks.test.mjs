import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardTasks } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/tasks in primary navigation", () => {
  assert.equal(dashboardSection("tasks"), "tasks");
  assert.deepEqual(parseAppRoute("#/dashboard/tasks"), { tab: "dashboard", project: "", section: "tasks" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "tasks" }), "#/dashboard/tasks");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "tasks"));
});

test("renderDashboardTasks renders KPIs, scheduled cards, create form, and run history inside renderShell", () => {
  const jobs = {
    side_jobs: [
      { id: "job-1", title: "Daily repo check", prompt: "Run pytest and report failures", schedule: "daily 09:00", kind: "side", count_gpu: true },
    ],
    day_jobs: [],
    runs: [
      { run_id: "jrun-1", job_id: "job-1", title: "Daily repo check", status: "running", started_at: "2026-12-14T05:00:00Z" },
    ],
  };
  const html = renderDashboardTasks({ jobs, createOpen: true, selected: "job-1" });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /Daily repo check/);
  assert.match(html, /id="fw-tasks-create-form"/);
  assert.match(html, /data-action="tasks-run-now" data-job-id="job-1"/);
  assert.match(html, /data-action="tasks-mark-done" data-run-id="jrun-1"/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "tasks" },
    wbTasks: jobs,
    wbTasksTab: "history",
  });
  assert.match(shellHtml, /aria-label="Tasks"/);
  assert.match(shellHtml, /jrun-1/);
});

test("controller loads, creates, runs, toggles GPU, and marks tasks done", async () => {
  const calls = [];
  const state = { route: { tab: "dashboard", project: "", section: "tasks" } };
  const api = {
    async get(path) {
      calls.push({ method: "GET", path });
      if (path === "/workbench/jobs") {
        return {
          side_jobs: [{ id: "job-1", title: "Check", prompt: "Verify", schedule: "hourly", count_gpu: true }],
          day_jobs: [],
          runs: [{ run_id: "jrun-1", job_id: "job-1", status: "running" }],
        };
      }
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      return { ok: true, job: { id: "job-2", title: body.title || "New" } };
    },
  };
  const ctl = createDashboardWorkbenchController({ state, api, render: () => {} });
  assert.equal(ctl.handles("tasks"), true);

  await ctl.loadSection("tasks");
  assert.equal(state.wbTasks.side_jobs.length, 1);

  await ctl.runTask("job-1");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/jobs/run" && c.body.id === "job-1"));

  await ctl.toggleTaskGpu("job-1", false);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/jobs/toggle-gpu" && c.body.count_gpu === false));

  await ctl.markTaskDone("jrun-1");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/jobs/done" && c.body.run_id === "jrun-1"));
});
