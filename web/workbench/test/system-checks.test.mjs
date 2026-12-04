import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderDashboardSystem } from "../views/dashboard.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

const checks = [
  {
    id: "helper-model:antigravity-sonnet",
    label: "antigravity-sonnet: model claude-sonnet-4-6",
    state: "warn",
    detail: "Antigravity does not list claude-sonnet-4-6, but it lists claude-sonnet-5-5-medium.",
    fix: { kind: "repoint", model: "claude-sonnet-5-5-medium", summary: "Use claude-sonnet-5-5-medium instead of claude-sonnet-4-6 for antigravity-sonnet and lift the block." },
    how_to: "",
    checked_at: "2026-12-04T19:30:00+00:00",
  },
  {
    id: "ollama",
    label: "Local model server",
    state: "bad",
    detail: "nothing answered at http://127.0.0.1:11434",
    fix: null,
    how_to: "Start it with `ollama serve`, or check models.local_ollama_host in Settings.",
    checked_at: "2026-12-04T19:30:00+00:00",
  },
];

test("a warning with a known fix has a Fix it button and no how-to text", () => {
  const html = renderDashboardSystem({ checks: { checks, at: "2026-12-04T19:30:00+00:00" } });
  const row = html.match(/<li class="fa-check[^"]*"[^>]*data-check-id="helper-model:antigravity-sonnet"[\s\S]*?<\/li>/)[0];
  assert.match(row, /data-action="system-fix-plan"[^>]*data-check-id="helper-model:antigravity-sonnet"[^>]*>Fix it</);
  assert.doesNotMatch(row, /How to fix/);
});

test("a warning without a safe fix shows how to fix it and no button", () => {
  const html = renderDashboardSystem({ checks: { checks } });
  const row = html.match(/<li class="fa-check[^"]*"[^>]*data-check-id="ollama"[\s\S]*?<\/li>/)[0];
  assert.match(row, /How to fix/);
  assert.match(row, /ollama serve/);
  assert.doesNotMatch(row, /Fix it/);
});

test("Fix it first shows what Faraday will do and asks to confirm", () => {
  const html = renderDashboardSystem({
    checks: { checks },
    fixPlan: { id: "helper-model:antigravity-sonnet", steps: ["Use claude-sonnet-5-5-medium instead of claude-sonnet-4-6 for antigravity-sonnet and lift the block.", "Then Faraday checks this warning again."] },
  });
  assert.match(html, /What Faraday will do/);
  assert.match(html, /lift the block/);
  assert.match(html, /data-action="system-fix-confirm"[^>]*data-check-id="helper-model:antigravity-sonnet"/);
  assert.match(html, /data-action="system-fix-cancel"/);
});

test("a clean system says nothing needs fixing", () => {
  const html = renderDashboardSystem({ checks: { checks: [] } });
  assert.match(html, /No warnings/);
});

test("the checks card names when the probes ran", () => {
  const html = renderDashboardSystem({ checks: { checks, at: "2026-12-04T19:30:00+00:00" } });
  assert.match(html, /Checked live/);
});

test("Refresh on the System page runs the live probes", () => {
  const main = read("app-main.js");
  assert.match(main, /\/workbench\/system\/refresh/);
  assert.match(main, /\/workbench\/system\/fix-plan/);
  assert.match(main, /\/workbench\/system\/fix"/);
  const refresh = main.slice(main.indexOf('target.dataset.action === "dashboard-refresh"'), main.indexOf('target.dataset.action === "dashboard-refresh"') + 400);
  assert.match(refresh, /refreshSystem\(\)/);
});

test("Fix it shows a spinner while checking the plan and disables the button", () => {
  const html = renderDashboardSystem({
    checks: { checks, at: "2026-12-04T19:30:00+00:00" },
    checksBusy: true,
    fixBusyId: "helper-model:antigravity-sonnet",
  });
  const row = html.match(/<li class="fa-check[^"]*"[^>]*data-check-id="helper-model:antigravity-sonnet"[\s\S]*?<\/li>/)[0];
  assert.match(row, /fa-spinner/);
  assert.match(row, /disabled/);
  const main = read("app-main.js");
  const planFn = main.slice(main.indexOf("async function planSystemFix"), main.indexOf("async function runSystemFix"));
  assert.match(planFn, /systemFixBusyId/);
  assert.match(planFn, /systemChecksBusy = true/);
});
