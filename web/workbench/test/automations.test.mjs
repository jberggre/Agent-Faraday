import test from "node:test";
import assert from "node:assert/strict";

import { automationRows, renderAutomations } from "../views/automations.js";

const snapshot = {
  at: "2026-11-24T11:00:00+00:00",
  units: {
    at: "2026-11-24T11:00:00+00:00",
    declared: [
      {
        name: "daily-refresh",
        unit: "faraday-daily-refresh",
        description: "Daily upkeep",
        enabled: true,
        cadence: { tier: "daily_light", at: "06:30" },
        env_keys: ["API_TOKEN"],
      },
    ],
    runtime: [
      {
        name: "daily-refresh",
        unit: "faraday-daily-refresh.timer",
        active: "active",
        next_run: "Tue 2026-11-25 06:30:00 MST",
        service_result: "success",
      },
    ],
  },
  jobs: {
    available: true,
    at: "2026-11-24T10:59:00+00:00",
    needs_owner: { count: 1, items: [{ id: "job-7", title: "Approve the print", kind: "approval", created_at: "2026-11-24T09:00:00+00:00" }] },
    queue: { top: "job-7", counts: { queued: 2, running: 1 } },
    budget: { day: "2026-11-24", spent_minutes: 14, cap_minutes: 100, remaining_minutes: 86 },
    goals: { mode: "idle" },
  },
  journal: {
    rows: [
      {
        at: "2026-11-24T10:58:00+00:00",
        action: "run",
        job: "job-7",
        ok: true,
        dry_run: false,
        counts: { queued: 2 },
      },
    ],
  },
};

const payload = {
  at: "2026-11-24T11:00:00+00:00",
  confirm: "APPLY AUTOMATIONS",
  cadence_options: ["continuous", "daily_light", "weekly_heavy", "interval", "on_demand", "cron"],
  rows: [
    {
      name: "ticker",
      unit: "faraday-ticker",
      description: "Hourly ticker",
      enabled: true,
      cadence: { tier: "cron", on_calendar: "*-*-* *:00:00" },
      env_keys: ["TICKER_TOKEN"],
      runtime: {
        active: "active",
        next_run: "Tue 2026-11-25 04:15:00 MST",
        service_result: "success",
      },
    },
  ],
};

test("snapshot fallback keeps the read-only automation and work views", () => {
  const rows = automationRows(snapshot);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].runtime.service_result, "success");
  const html = renderAutomations({ snapshot });
  assert.match(html, /daily_light/);
  assert.match(html, /06:30/);
  assert.match(html, /job-7/);
  assert.match(html, /idle/);
  assert.match(html, /Approve the print/);
  assert.match(html, /86 min/);
});

test("a refused blocked journal entry is waiting, not failed", () => {
  const blocked = {
    ...snapshot,
    journal: {
      rows: [
        {
          ok: false,
          refused: true,
          outcome: "blocked",
          reason: "desk busy: interactive lease held",
          dashboard_state: "waiting",
        },
      ],
    },
  };
  const html = renderAutomations({ snapshot: blocked });

  assert.match(html, /fw-badge--muted">waiting/);
  assert.doesNotMatch(html, /fw-badge--bad">failed/);
});

test("the API list exposes edit, run-now and history without environment values", () => {
  const html = renderAutomations({ automations: payload, snapshot: null });
  assert.match(html, /Declared automations/);
  assert.match(html, /cron · \*-\*-\* \*:00:00/);
  assert.match(html, /data-action="automation-edit"/);
  assert.match(html, /data-action="automation-run"/);
  assert.match(html, /data-action="automation-history"/);
  assert.match(html, /Next run/);
  assert.doesNotMatch(html, /TICKER_TOKEN/);
});

test("continuous and disabled rows do not offer run-now", () => {
  const html = renderAutomations({
    automations: {
      ...payload,
      rows: [
        { ...payload.rows[0], name: "daemon", cadence: { tier: "continuous" } },
        { ...payload.rows[0], name: "paused", enabled: false },
      ],
    },
    snapshot: null,
  });
  assert.doesNotMatch(html, /data-action="automation-run"/);
});

test("the editor only sends description, enabled and cadence", () => {
  const html = renderAutomations({
    automations: payload,
    draft: {
      name: "ticker",
      description: "Hourly ticker",
      enabled: true,
      cadence: { tier: "cron", on_calendar: "*-*-* *:00:00" },
    },
    snapshot: null,
  });
  assert.match(html, /id="fw-automation-form"/);
  assert.match(html, /value="Hourly ticker"/);
  assert.match(html, /name="on_calendar" value="\*-\*-\* \*:00:00"/);
  assert.match(html, /Only the description, enabled state and cadence are editable/);
  assert.match(html, /Preview change/);
});

test("preview requires the typed confirmation and shows the redacted diff", () => {
  const html = renderAutomations({
    automations: payload,
    preview: {
      name: "ticker",
      preview_id: "preview-1",
      confirm: "APPLY AUTOMATIONS",
      expires_at: "2026-11-24T11:01:30+00:00",
      next_run: "Tue 2026-11-25 04:15:00 MST",
      warnings: ["timer will restart"],
      diff: "+ OnCalendar=Mon *-*-* 04:15:00\n+ Environment=TICKER_TOKEN=<redacted>",
    },
    snapshot: null,
  });
  assert.match(html, /id="fw-automation-apply"/);
  assert.match(html, /name="preview_id" value="preview-1"/);
  assert.match(html, /APPLY AUTOMATIONS<\/code> to apply/);
  assert.match(html, /timer will restart/);
  assert.match(html, /OnCalendar=Mon/);
  assert.match(html, /&lt;redacted&gt;/);
  assert.match(html, /Apply declaration/);
});

test("history distinguishes loading, available and unavailable", () => {
  const loading = renderAutomations({
    automations: payload,
    historyName: "ticker",
    historyLoading: true,
    snapshot: null,
  });
  assert.match(loading, /Reading journal history for ticker/);

  const available = renderAutomations({
    automations: payload,
    historyName: "ticker",
    history: { available: true, entries: [{ at: "2026-11-24T10:58:00+00:00", message: "ran fine", priority: "6" }] },
    snapshot: null,
  });
  assert.match(available, /ran fine/);

  const unavailable = renderAutomations({
    automations: payload,
    historyName: "ticker",
    history: { available: false, detail: "No journal files" },
    snapshot: null,
  });
  assert.match(unavailable, /No journal files/);
});

test("loading, error and empty states do not invent rows", () => {
  const loading = renderAutomations({ loading: true });
  assert.match(loading, /Reading automations/);

  const failed = renderAutomations({ error: "control unavailable" });
  assert.match(failed, /Automation request failed/);
  assert.match(failed, /control unavailable/);
  assert.match(failed, /Automations are unavailable/);

  const empty = renderAutomations({ automations: { rows: [] } });
  assert.match(empty, /No automations are declared/);
});
