import test from "node:test";
import assert from "node:assert/strict";

import { renderDashboardOverview } from "../views/dashboard.js";

test("renderDashboardOverview renders Morning Brief card with triage, drafts, and schedule summary", () => {
  const html = renderDashboardOverview({
    morningBrief: {
      at: "2026-12-04T07:05:00+00:00",
      text: "Faraday — morning status\nAccount triage: 1 item\nDrafts prepared: 2 (unsent until approved)",
      draft_ids: ["d1", "d2"],
      counts: {
        needs_attention: 1,
        calendar_events: 3,
        job_runs: 2,
        needs_owner: 1,
        drafts: 2,
      },
    },
  });
  assert.match(html, /Morning Brief/);
  assert.match(html, /Drafts prepared: 2/);
  assert.match(html, /unsent until approved/i);
});
