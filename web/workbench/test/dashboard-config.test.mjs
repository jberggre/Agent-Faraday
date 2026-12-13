import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { renderSettingsModal } from "../components/settings-modal.js";
import { DASHBOARD_SECTIONS, dashboardSection } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard removes config section and redirects #/dashboard/config to Settings Safety & System", () => {
  assert.equal(DASHBOARD_SECTIONS.some(([id]) => id === "config"), false);
  assert.equal(dashboardSection("config"), "overview");
  assert.deepEqual(parseAppRoute("#/dashboard/config"), {
    tab: "dashboard",
    project: "",
    section: "overview",
    settingsTab: "safety",
  });
  assert.equal(appRouteHash({ tab: "dashboard", section: "config" }), "#/dashboard");

  const ctl = createDashboardWorkbenchController({ state: {}, api: {}, render: () => {} });
  assert.equal(ctl.handles("config"), false);
  assert.equal(ctl.loadConfig, undefined);
});

test("Settings Safety & System renders list textareas, revisions & revert, redacted config.yaml, and collapsed advanced sections", () => {
  const settings = {
    at: "2026-12-04T19:00:00Z",
    values: {
      "offload.enabled": true,
      "offload.chain": ["gemini", "qwen"],
      "offload.cwd_roots": ["/work/app", "/work/docs"],
      "models.local_ollama_host": "http://127.0.0.1:11434",
      "hud_evolution.surfaces.workstation": "compact",
      "safety.outbound_guard.enabled": true,
    },
    raw: "offload:\n  chain:\n    - gemini\n    - qwen\napi_key: <redacted>\n",
  };
  const settingsSchema = {
    sections: [
      {
        id: "models",
        title: "Models",
        fields: [{ path: "models.local_ollama_host", label: "Ollama host", kind: "url" }],
      },
      {
        id: "routing",
        title: "Routing",
        fields: [
          { path: "offload.enabled", label: "Offload enabled", kind: "boolean" },
          { path: "offload.chain", label: "Provider order", kind: "list" },
        ],
      },
      {
        id: "hud",
        title: "HUD / Nebula",
        fields: [{ path: "hud_evolution.surfaces.workstation", label: "Workstation surface", kind: "string" }],
      },
      {
        id: "workspaces",
        title: "Workspaces",
        fields: [{ path: "offload.cwd_roots", label: "Coding roots", kind: "list" }],
      },
      {
        id: "safety",
        title: "Safety & Purchases",
        fields: [{ path: "safety.outbound_guard.enabled", label: "Outgoing content guard", kind: "boolean" }],
      },
    ],
  };
  const settingsRevisions = {
    confirm: "REVERT SETTINGS",
    revisions: [{ id: "rev-1", section: "config", created_at: "2026-12-04T19:00:00Z", applied: true }],
  };

  const html = renderShell({
    activeModal: "settings",
    settingsTab: "safety",
    dashboardData: { settings, settingsSchema, settingsRevisions },
  });

  // List fields render as bound textareas.
  assert.match(html, /<textarea[^>]*data-dash-setting="offload\.chain"[^>]*data-dash-kind="list"[^>]*data-dash-was="gemini\nqwen"[^>]*>gemini\nqwen<\/textarea>/);
  assert.match(html, /<textarea[^>]*data-dash-setting="offload\.cwd_roots"[^>]*data-dash-kind="list"[^>]*>\/work\/app\n\/work\/docs<\/textarea>/);

  // Revisions & Revert and Read-only config.yaml appear in collapsible <details> blocks.
  assert.match(html, /<details[^>]*>\s*<summary>Config Revisions &amp; Revert<\/summary>/);
  assert.match(html, /data-action="dash-revert-settings" data-revision="rev-1"/);
  assert.match(html, /REVERT SETTINGS/);
  assert.match(html, /<details[^>]*>\s*<summary>Read-only config\.yaml \(redacted\)<\/summary>/);
  assert.match(html, /api_key: &lt;redacted&gt;/);

  // Redundant models & hud sections collapse under Advanced config sections while primary sections stay visible.
  const advStart = html.indexOf("<summary>Advanced config sections</summary>");
  assert.ok(advStart > -1);
  const beforeAdv = html.slice(0, advStart);
  const insideAdv = html.slice(advStart, html.indexOf("</details>", advStart));
  assert.match(beforeAdv, /<legend>Routing/);
  assert.match(beforeAdv, /<legend>Workspaces/);
  assert.match(beforeAdv, /<legend>Safety &amp; Purchases/);
  assert.doesNotMatch(beforeAdv, /<legend>Models/);
  assert.doesNotMatch(beforeAdv, /<legend>HUD \/ Nebula/);
  assert.match(insideAdv, /<legend>Models/);
  assert.match(insideAdv, /<legend>HUD \/ Nebula/);

  // Preview still renders cleanly when settingsPreview is active.
  const previewHtml = renderSettingsModal({
    settingsTab: "safety",
    dashboardData: {
      settings,
      settingsSchema,
      settingsRevisions,
      settingsPreview: { preview_id: "cfg-1", diff: "-gemini\n+qwen", confirm: "APPLY SETTINGS" },
    },
  });
  assert.match(previewHtml, /data-action="dash-apply-settings" data-preview-id="cfg-1"/);
  assert.match(previewHtml, /APPLY SETTINGS/);
});

test("app-main loads settings revisions, handles dash-revert-settings, and redirects legacy config hash", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /api\.get\("\/workbench\/settings\/revisions"\)/);
  assert.match(main, /target\.dataset\.action === "dash-revert-settings"/);
  assert.match(main, /\/workbench\/settings\/revert/);
  assert.match(main, /applyLegacyRouteRedirect/);
});
