import test from "node:test";
import assert from "node:assert/strict";

import { renderAppAutomations, formatAutomationSchedule } from "../views/app-automations.js";

const row = (over = {}) => ({
  name: "daily-reflection",
  unit: "faraday-daily-reflection",
  description: "Reflect on the day",
  enabled: true,
  cadence: { tier: "daily_light", at: "06:30" },
  runtime: { active: "inactive" },
  next_run: null,
  ...over,
});

test("rows show name, schedule and unit", () => {
  const html = renderAppAutomations({ data: { rows: [row()] } });
  assert.match(html, /daily-reflection/);
  assert.match(html, /Daily · 06:30/);
  assert.match(html, /<code class="fa-auto-unit">faraday-daily-reflection<\/code>/);
  assert.match(html, /data-action="app-automation-run"/);
  assert.match(html, /data-action="app-automation-history"/);
  assert.equal(
    formatAutomationSchedule(row({ cadence: { tier: "interval", interval: "30min" } })),
    "Every 30min"
  );
});

test("a continuous service is never offered Run now", () => {
  const html = renderAppAutomations({
    data: { rows: [row({ name: "control", cadence: { tier: "continuous" } })] },
  });
  assert.doesNotMatch(html, /app-automation-run/);
  assert.match(html, /Continuous service/);

  const disabled = renderAppAutomations({ data: { rows: [row({ enabled: false })] } });
  assert.doesNotMatch(disabled, /app-automation-run/);
});

test("pause and new automation are not offered", () => {
  const html = renderAppAutomations({ data: { rows: [row()] } });
  assert.doesNotMatch(html, /app-automation-toggle/);
  assert.doesNotMatch(html, /app-automation-create/);
  assert.doesNotMatch(html, /New automation/i);
  assert.doesNotMatch(html, /Pause\b/);
});

test("a failed list shows the error and Refresh", () => {
  const html = renderAppAutomations({ data: null, error: "Faraday is not answering" });
  assert.match(html, /Faraday is not answering/);
  assert.match(html, /data-action="app-automation-refresh"/);
  assert.doesNotMatch(html, /No automations/);
  assert.doesNotMatch(html, /fa-cmd-kpi-value">0</);
});

test("the counts come only from the list", () => {
  const html = renderAppAutomations({
    data: { rows: [row({ name: "a" }), row({ name: "b", enabled: false })] },
  });
  assert.match(html, /Total[\s\S]*?fa-cmd-kpi-value">2</);
  assert.match(html, /Active[\s\S]*?fa-cmd-kpi-value">1</);
  assert.match(html, /Paused[\s\S]*?fa-cmd-kpi-value">1</);
});

test("names are escaped", () => {
  const html = renderAppAutomations({ data: { rows: [row({ name: "<img src=x>" })] } });
  assert.doesNotMatch(html, /<img src=x>/);
  assert.match(html, /&lt;img/);
});

test("history shows entries, or why there are none", () => {
  const entries = renderAppAutomations({
    data: { rows: [row()] },
    history: {
      name: "daily-reflection",
      data: {
        available: true,
        entries: [{ at: "2026-12-01T06:30:00+00:00", message: "Reflection done" }],
      },
    },
  });
  assert.match(entries, /Reflection done/);
  assert.match(entries, /Run history/);

  const unavailable = renderAppAutomations({
    data: { rows: [row()] },
    history: {
      name: "daily-reflection",
      data: { available: false, detail: "journal unavailable: x", entries: [] },
    },
  });
  assert.match(unavailable, /journal unavailable: x/);

  const loading = renderAppAutomations({
    data: { rows: [row()] },
    history: { name: "daily-reflection", loading: true },
  });
  assert.match(loading, /Loading/);

  const errored = renderAppAutomations({
    data: { rows: [row()] },
    history: { name: "daily-reflection", error: "boom" },
  });
  assert.match(errored, /boom/);
});

test("an empty list without an error says there are no automations", () => {
  const html = renderAppAutomations({ data: { rows: [] } });
  assert.match(html, /No automations/);
});
