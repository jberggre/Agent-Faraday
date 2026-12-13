import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderUsageHub } from "../views/usage-hub.js";
import { renderUsageTab } from "../components/settings-modal.js";
import { renderDashboardUsage } from "../views/dashboard.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

const hub = {
  ok: true,
  at: "2026-12-04T19:30:00+00:00",
  codemode: { ok: false, reason: "the widget is not answering", how_to: "Start the CodeMode widget on this computer." },
  rows: [
    { id: "gpu", label: "Computer time (GPU)", check_cost: "free", auto: true, can_refresh: false, state: "ready", remaining_percent: 80, remaining_text: "96 min left today", resets_at: "2026-12-05T00:00", checked_at: "2026-12-04T19:30:00+00:00", detail: "" },
    { id: "codemode:claude", label: "Claude", check_cost: "free", auto: true, can_refresh: false, state: "ready", remaining_percent: 38, window: "5-hour", resets_at: "2026-12-04T21:25:00+00:00", checked_at: "2026-12-04T19:25:00+00:00", detail: "" },
    { id: "claude", label: "claude", check_cost: "paid", auto: false, can_refresh: true, state: "ready", remaining_percent: null, resets_at: "", checked_at: "2026-12-04T18:00:00+00:00", detail: "" },
    { id: "copilot", label: "copilot", check_cost: "paid", auto: false, can_refresh: true, state: "unknown", remaining_percent: null, resets_at: "", checked_at: "", detail: "Not checked yet." },
  ],
};

test("every connected provider shows remaining allowance and its reset time", () => {
  const html = renderUsageHub(hub);
  assert.match(html, /96 min left today/);
  assert.match(html, /38% left/);
  assert.match(html, /resets/i);
  assert.match(html, /5-hour/);
});

test("a free source refreshes by itself and has no Refresh button", () => {
  const html = renderUsageHub(hub);
  const row = html.match(/<tr[^>]*data-usage-id="codemode:claude"[\s\S]*?<\/tr>/)[0];
  assert.match(row, /Updates by itself/);
  assert.doesNotMatch(row, /data-action="usage-refresh"/);
});

test("a paid check is never polled: it shows the cached value, its time and a Refresh button", () => {
  const html = renderUsageHub(hub);
  const row = html.match(/<tr[^>]*data-usage-id="claude"[\s\S]*?<\/tr>/)[0];
  assert.match(row, /Checked/);
  assert.match(row, /data-action="usage-refresh"[^>]*data-provider="claude"/);
  assert.match(row, /uses a little of its allowance/i);
  const never = html.match(/<tr[^>]*data-usage-id="copilot"[\s\S]*?<\/tr>/)[0];
  assert.match(never, /Not checked yet/);
});

test("when the CodeMode widget is down the page says so and how to start it", () => {
  const html = renderUsageHub(hub);
  assert.match(html, /CodeMode/);
  assert.match(html, /CodeMode monitor:/);
  assert.match(html, /not answering/);
  assert.match(html, /Start the CodeMode widget/);
});

test("a refresh in progress disables only that provider's button", () => {
  const html = renderUsageHub(hub, { busy: "claude" });
  assert.match(html, /data-provider="claude"[^>]*disabled/);
  assert.doesNotMatch(html, /data-provider="copilot"[^>]*disabled/);
});

test("Settings and the Dashboard show the same hub", () => {
  const settings = renderUsageTab({ quotas: null, usageHub: hub });
  const dash = renderDashboardUsage(renderUsageTab({ quotas: null, usageHub: hub }));
  for (const html of [settings, dash]) assert.match(html, /data-action="usage-refresh"/);
});

test("the app loads the hub on open without a paid check and only refreshes on the click", () => {
  const main = read("app-main.js");
  assert.match(main, /api\.get\("\/workbench\/usage"\)/);
  const load = main.slice(main.indexOf("async function loadUsageHub"), main.indexOf("async function loadUsageHub") + 500);
  assert.doesNotMatch(load, /usage\/refresh/);
  assert.doesNotMatch(main, /setInterval\([^)]*usage[^)]*refresh/i);
  const click = main.slice(main.indexOf('target.dataset.action === "usage-refresh"'));
  assert.match(click.slice(0, 200), /refreshUsageProvider\(/);
  const refresh = main.slice(main.indexOf("async function refreshUsageProvider"));
  assert.match(refresh.slice(0, 600), /\/workbench\/usage\/refresh/);
});
