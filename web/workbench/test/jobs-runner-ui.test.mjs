import test from "node:test";
import assert from "node:assert/strict";

import { renderAppAutomations } from "../views/app-automations.js";

test("on_demand jobs render a Run button and awaiting_owner_done runs render an owner Mark done button", () => {
  const html = renderAppAutomations({
    jobsSubtab: "day",
    jobsData: {
      day_jobs: [
        {
          id: "job-day-1",
          kind: "day",
          title: "Chase unpaid invoices",
          prompt: "Draft polite invoice reminders",
          schedule: "on_demand",
          gate_mode: "shadow",
          count_gpu: true,
          enabled: true,
        },
      ],
      side_jobs: [],
      runs: [
        {
          run_id: "jr-1",
          job_id: "job-day-1",
          status: "awaiting_owner_done",
          summary: "Drafted 2 reminders in shadow mode",
        },
        {
          run_id: "jr-2",
          job_id: "job-day-1",
          status: "done",
          summary: "Previous batch",
        },
      ],
    },
  });
  assert.match(html, /data-action="job-run-now" data-job-id="job-day-1"/);
  assert.match(html, /data-action="job-mark-done" data-run-id="jr-1"/);
  assert.doesNotMatch(html, /data-action="job-mark-done" data-run-id="jr-2"/);
});
