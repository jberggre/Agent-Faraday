import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { renderSettingsModal, SETTINGS_TABS } from "../components/settings-modal.js";

const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
const themeUi = readFileSync(new URL("../components/theme-builder-ui.js", import.meta.url), "utf8");
const handlers = main + (main.includes("bindThemeBuilder(") ? `\n${themeUi}` : "");

const schema = {
  sections: [{
    id: "offload", title: "Offload",
    fields: [
      { path: "offload.enabled", label: "Routing", kind: "boolean" },
      { path: "offload.max_runs_per_day", label: "Offload hours per day", kind: "integer" },
      { path: "offload.parallel.max_parallel", label: "Parallel fan-out", kind: "integer" },
      { path: "models.roster.dispatcher.temperature", label: "Dispatcher temperature", kind: "number" },
      { path: "offload.chain", label: "Provider order", kind: "list" },
    ],
  }],
};
const settings = {
  "offload.enabled": true,
  "offload.max_runs_per_day": 3,
  "offload.parallel.max_parallel": 2,
  "models.roster.dispatcher.temperature": 0.3,
  "offload.chain": ["gemini", "qwen"],
};
const safety = () => renderSettingsModal({ settingsTab: "safety", dashboardData: { settings, settingsSchema: schema } });

test("Routing toggle is a bound boolean control holding its saved value", () => {
  assert.match(safety(), /<input type="checkbox" data-dash-setting="offload\.enabled" data-dash-kind="boolean" data-dash-was="true" checked>/);
});

test("Offload hours per day is a bound integer control holding its saved value", () => {
  assert.match(safety(), /<input type="number" data-dash-setting="offload\.max_runs_per_day" data-dash-kind="integer" data-dash-was="3" value="3">/);
});

test("Parallel fan-out is a bound integer control holding its saved value", () => {
  assert.match(safety(), /<input type="number" data-dash-setting="offload\.parallel\.max_parallel" data-dash-kind="integer" data-dash-was="2" value="2">/);
});

test("a decimal setting accepts any step, so the browser does not silently refuse to submit 0.4", () => {
  assert.match(safety(), /data-dash-setting="models\.roster\.dispatcher\.temperature"[^>]* step="any"/);
  assert.doesNotMatch(safety(), /data-dash-kind="integer"[^>]* step=/);
});

test("list setting renders a bound textarea holding newline-joined values", () => {
  assert.match(
    safety(),
    /<textarea data-dash-setting="offload\.chain" data-dash-kind="list" data-dash-was="gemini\nqwen" rows="3" spellcheck="false">gemini\nqwen<\/textarea>/,
  );
});

test("Safety tab redacts secret keys and renders read-only raw config, revisions, and preview confirmation", () => {
  const html = renderSettingsModal({
    settingsTab: "safety",
    dashboardData: {
      settings: {
        values: { "worker.max_gpu_c": 78, "offload.enabled": true, "offload.secrets_file": "top-secret-path" },
        raw: 'worker:\n  max_gpu_c: 78\nsecrets_file: "<redacted>"\n',
      },
      settingsSchema: {
        sections: [
          {
            id: "daemons",
            title: "Daemons",
            fields: [
              { path: "worker.max_gpu_c", label: "GPU ceiling", kind: "integer", min: 0, max: 100 },
              { path: "offload.enabled", label: "Offload enabled", kind: "boolean" },
              { path: "offload.secrets_file", label: "Secrets file", kind: "string" },
            ],
          },
        ],
      },
      settingsRevisions: {
        confirm: "REVERT SETTINGS",
        revisions: [{ id: "rev-1", section: "config", created_at: "2026-11-24T12:00:00+00:00", applied: true }],
      },
    },
  });
  assert.match(html, /GPU ceiling/);
  assert.match(html, /data-dash-setting="worker\.max_gpu_c"/);
  assert.match(html, /data-dash-setting="offload\.enabled"/);
  assert.doesNotMatch(html, /top-secret-path/);
  assert.match(html, /Read-only config\.yaml \(redacted\)/);
  assert.match(html, /rev-1/);
  assert.match(html, /REVERT SETTINGS/);

  const previewHtml = renderSettingsModal({
    settingsTab: "safety",
    dashboardData: {
      settings: {},
      settingsSchema: schema,
      settingsPreview: {
        preview_id: "p1",
        confirm: "APPLY SETTINGS",
        diff: "-  max_gpu_c: 78\n+  max_gpu_c: 70",
        warnings: [],
      },
    },
  });
  assert.match(previewHtml, /data-action="dash-apply-settings"/);
  assert.match(previewHtml, /APPLY SETTINGS/);
  assert.match(previewHtml, /max_gpu_c: 70/);
});

test("the Safety form saves what changed: booleans, integers, decimals, and lists each keep their type", () => {
  const handler = main.slice(main.indexOf('form?.dataset.action === "dash-save-settings"'));
  const body = handler.slice(0, 1600);
  assert.match(body, /kind === "boolean"\) patch\[path\] = Boolean\(el\.checked\)/);
  assert.match(body, /kind === "integer"[\s\S]*parseInt/);
  assert.match(body, /kind === "number"[\s\S]*parseFloat/);
  assert.match(body, /kind === "list"[\s\S]*split\("\\n"\)/);
  assert.match(body, /dashWas/);
});

const whitelist = main.slice(main.indexOf("clickTarget(event.target, '[data-action="), main.indexOf("clickTarget(event.target, '[data-action=") + 12000);

for (const [tab] of SETTINGS_TABS) {
  test(`round trip, ${tab} tab: every button it renders is a handled action`, () => {
    const html = renderSettingsModal({
      settingsTab: tab,
      dashboardData: { settings, settingsSchema: schema },
      roster: { positions: [] },
    });
    const body = html.slice(html.indexOf('role="tabpanel"'));
    const actions = new Set([...body.matchAll(/data-action="([a-z0-9-]+)"/g)].map((m) => m[1]));
    for (const action of actions) {
      assert.ok(
        whitelist.includes(`[data-action="${action}"]`) || handlers.includes(`"${action}"`) || handlers.includes(`'${action}'`),
        `${tab}: data-action="${action}" is rendered but app-main never handles it`,
      );
    }
    const inputs = [...body.matchAll(/<(?:input|select|textarea)\b[^>]*>/g)].map((m) => m[0]);
    for (const input of inputs) {
      assert.match(
        input,
        /data-(dash-setting|settings-[a-z-]+|cb-[a-z-]+|[a-z-]*(?:theme|accent|level|mascot|pref)[a-z-]*)|data-action=|type="hidden"/,
        `${tab}: an input has no binding: ${input.slice(0, 120)}`,
      );
    }
  });
}
