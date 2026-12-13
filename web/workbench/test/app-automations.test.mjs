import test from "node:test";
import assert from "node:assert/strict";

import { readCss } from "./_css.mjs";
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

test("enable and pause toggle is offered while direct create uses job builder", () => {
  const html = renderAppAutomations({ data: { rows: [row(), row({ name: "paused-one", enabled: false })] } });
  assert.match(html, /data-action="app-automation-toggle"[^>]*data-enabled="false"[^>]*>Pause</);
  assert.match(html, /data-action="app-automation-toggle"[^>]*data-enabled="true"[^>]*>Enable</);
  assert.doesNotMatch(html, /app-automation-create/);
  assert.doesNotMatch(html, /New automation/i);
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

// ── Model dropdown tests ───────────────────────────────────────

const catalogue = [
  { name: "local", hosted: false, models: [{ model: "llama-3.1", available: true }] },
  { name: "cloud", hosted: true, models: [{ model: "gpt-4o", available: true }] },
];

test("a runnable job shows a model dropdown with catalogue models", () => {
  const html = renderAppAutomations({
    data: { rows: [row()] },
    catalogue,
  });
  assert.match(html, /data-action="app-automation-model"/);
  assert.match(html, /<optgroup label="This computer">/);
  assert.match(html, /<optgroup label="Cloud">/);
  assert.match(html, /llama-3.1/);
  assert.match(html, /gpt-4o/);
});

test("the job's current model is selected in the dropdown", () => {
  const html = renderAppAutomations({
    data: { rows: [row({ name: "daily-reflection", model: "llama-3.1" })] },
    catalogue,
  });
  assert.match(html, /value="llama-3.1" selected/);
});

test("the default option is first when no model is set", () => {
  const html = renderAppAutomations({
    data: { rows: [row()] },
    catalogue,
  });
  // The first <option tag inside the select should be the default
  const sel = html.match(/<select[^>]*data-action="app-automation-model"[^>]*>([\s\S]*?)<\/select>/);
  assert.ok(sel, "model select should exist");
  const inner = sel[1];
  // The first <option tag in the select should be the default
  const firstOpt = inner.match(/<option[^>]*>[^<]*<\/option>/);
  assert.ok(firstOpt, "should have at least one option");
  assert.match(firstOpt[0], /value=""/);
  assert.match(firstOpt[0], /Default \(routing decides\)/);
});

test("the default option is selected when no model is set", () => {
  const html = renderAppAutomations({
    data: { rows: [row()] },
    catalogue,
  });
  assert.match(html, /<option value="" selected>Default \(routing decides\)<\/option>/);
});

test("a continuous service has no model dropdown", () => {
  const html = renderAppAutomations({
    data: { rows: [row({ name: "control", cadence: { tier: "continuous" } })] },
    catalogue,
  });
  assert.doesNotMatch(html, /app-automation-model/);
});

test("a disabled job has no model dropdown", () => {
  const html = renderAppAutomations({
    data: { rows: [row({ enabled: false })] },
    catalogue,
  });
  assert.doesNotMatch(html, /app-automation-model/);
});

test("names are escaped in the dropdown markup", () => {
  const html = renderAppAutomations({
    data: { rows: [row({ name: "<script>alert(1)</script>" })] },
    catalogue,
  });
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;/);
});

// ── the model dropdown must reach the server through preview and a typed phrase ──

import { renderAppAutomations as renderPage } from "../views/app-automations.js";
import { renderShell } from "../app-shell.js";
import { readFileSync } from "node:fs";

const modelRows = [{ name: "weekly-tidy", enabled: true, cadence: { tier: "weekly_heavy", at: "03:00" }, unit: "faraday-weekly-tidy", runtime: { active: "inactive" }, model: "qwen3.6:35b-a3b" }];
const modelCatalogue = [{ id: "ollama", hosted: false, models: [{ id: "ollama:qwen3.6:35b-a3b", model: "qwen3.6:35b-a3b", available: true }] }];

test("the dropdown names its job, lists the catalogue and shows the job's own model", () => {
  const html = renderPage({ data: { rows: modelRows }, catalogue: modelCatalogue });
  assert.match(html, /data-action="app-automation-model" data-name="weekly-tidy"/);
  assert.match(html, /<option value="qwen3.6:35b-a3b" selected>/);
});

test("the shell hands the model catalogue to the Automations page", () => {
  const html = renderShell({
    route: { tab: "dashboard", project: "", section: "automations" },
    projects: [],
    automationsData: { rows: modelRows },
    modelCatalogue,
  });
  assert.match(html, /<option value="qwen3\.6:35b-a3b" selected>/);
});

test("a model change shows the preview with a typed phrase before anything is saved", () => {
  const html = renderPage({
    data: { rows: modelRows },
    catalogue: modelCatalogue,
    modelPreview: { name: "weekly-tidy", preview: { preview_id: "p1", confirm: "APPLY AUTOMATION", diff: "-model old\n+model <b>new</b>" }, confirm: "", error: "", busy: false },
  });
  assert.match(html, /<pre class="fa-auto-diff">/);
  assert.doesNotMatch(html, /<b>new<\/b>/);
  assert.match(html, /id="auto-confirm"/);
  assert.match(html, /data-action="app-automation-model-apply"[^>]*disabled/);
  const typed = renderPage({ data: { rows: modelRows }, catalogue: modelCatalogue, modelPreview: { name: "weekly-tidy", preview: { preview_id: "p1", confirm: "APPLY AUTOMATION", diff: "x" }, confirm: "APPLY AUTOMATION" } });
  assert.doesNotMatch(typed, /data-action="app-automation-model-apply"[^>]*disabled/);
  assert.match(typed, /data-action="app-automation-model-cancel"/);
});

test("the app sends the model change as a preview, from a change event, and applies with preview_id and the phrase", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.doesNotMatch(main, /api\.put\(`\/workbench\/automations/);
  assert.match(main, /\/workbench\/automations\/preview/);
  assert.match(main, /\/workbench\/automations\/apply/);
  const start = main.indexOf('root?.addEventListener("change"');
  const change = main.slice(start, main.indexOf("root?.addEventListener(", start + 10));
  assert.match(change, /app-automation-model/);
});

test("the automation model controls use tokens only and show a visible focus", () => {
  const css = readCss("app.css");
  const block = css.slice(css.indexOf("/* ── Automations: model dropdown"));
  assert.doesNotMatch(block, /#[0-9a-fA-F]{3,6}\b|rgba?\(/);
  assert.match(block, /\.fa-auto-model:focus-visible/);
  assert.match(block, /max-width: 720px\) \{[\s\S]*\.fa-auto-model-wrap \{\s*width: 100%/);
});
