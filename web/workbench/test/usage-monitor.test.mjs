import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderUsageHub } from "../views/usage-hub.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

const monitor = {
  enabled: true,
  settings: { auto_ping: false, auto_ping_every_min: 15, check_when_stalled_or_low: true, min_minutes_between_checks: 60, use_all_paid_usage: true },
  last_check: "2026-12-12T09:00:00+00:00",
  last_reason: "startup",
  checked: ["claude", "copilot"],
  pace: { claude: { verdict: "push", reason: "behind the weekly pace" }, copilot: { verdict: "hold", reason: "ahead of the weekly pace" } },
};
const hub = { ok: true, rows: [], codemode: { ok: true, reason: "", how_to: "", source: "built-in" }, monitor };

test("the built-in monitor says it starts with Faraday and how sparingly it checks", () => {
  const html = renderUsageHub(hub);
  assert.match(html, /data-usage-monitor/);
  assert.match(html, /starts with Faraday/i);
  assert.match(html, /at most once every 60 min/);
  assert.match(html, /Timer checks are off/);
  assert.match(html, /claude, copilot/);
  assert.match(html, /when Faraday started/i);
});

test("pacing shows each paid helper's verdict when Use all paid usage is on", () => {
  const html = renderUsageHub(hub);
  assert.match(html, /Use all paid usage is on/);
  assert.match(html, /claude[^<]*<\/strong>[^<]*use more/i);
  assert.match(html, /behind the weekly pace/);
  assert.match(html, /copilot[^<]*<\/strong>[^<]*ease off/i);
});

test("Check now asks the providers once, and is disabled while it runs", () => {
  assert.match(renderUsageHub(hub), /data-action="usage-check"/);
  assert.match(renderUsageHub(hub, { busy: "monitor" }), /data-action="usage-check"[^>]*disabled/);
});

test("a monitor that is off says so and offers no Check now", () => {
  const html = renderUsageHub({ ...hub, monitor: { ...monitor, enabled: false } });
  assert.match(html, /usage monitor is off/i);
  assert.doesNotMatch(html, /data-action="usage-check"/);
});

test("the app posts Check now to the usage check route", () => {
  const src = read("app-main.js");
  assert.match(src, /\[data-action="usage-check"\]/);
  assert.match(src, /api\.post\("\/workbench\/usage\/check"/);
});
