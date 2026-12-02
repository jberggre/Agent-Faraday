import assert from "node:assert/strict";
import test from "node:test";

import { renderBuildPanel } from "../app-chat.js";
import { renderShell } from "../app-shell.js";

test("empty build panel offers clickable starter prompt chips", () => {
  const html = renderBuildPanel({ project: { name: "Demo", path: "/tmp/demo" }, turns: [] });
  assert.match(html, /data-action="starter-prompt"/);
  assert.match(html, /Build a clean website for this project/);
  assert.match(html, /Show what models you made/);
});

test("dashboard overview offers quick-action buttons and ask-faraday chips", () => {
  const html = renderShell({
    route: { tab: "dashboard", project: "" },
    dashboardSection: "overview",
    status: { remaining: 42 },
    dashboardData: {
      bootstrap: { version: "0.9", counts: { runs: 2, conversations: 1, open_approvals: 1 } },
      plugins: [],
      settings: {},
    },
  });
  assert.match(html, /data-action="build-extend"/);
  assert.match(html, /data-tab="addons"/);
  assert.match(html, /Review in Build/);
  assert.match(html, /data-action="starter-prompt"/);
  assert.match(html, /Free coding assistants/);
  assert.match(html, /Faraday/);
});

test("dashboard settings renders dropdowns, checkboxes, and 1-click apply preview", () => {
  const baseData = {
    bootstrap: {},
    plugins: [],
    settings: { ui: { default: "app" }, backup: { enabled: true } },
    settingsSchema: {
      sections: [
        {
          title: "Interface",
          fields: [
            { path: "ui.default", label: "Default page", type: "enum", options: ["app", "dashboard"] },
            { path: "backup.enabled", label: "Automatic backups", type: "boolean" },
            { path: "secrets.api_key", label: "API Key", type: "string" },
          ],
        },
      ],
    },
  };
  const formHtml = renderShell({
    route: { tab: "dashboard", project: "" },
    dashboardSection: "settings",
    dashboardData: baseData,
  });
  assert.match(formHtml, /<select data-dash-setting="ui\.default"/);
  assert.match(formHtml, /<option value="app" selected>app<\/option>/);
  assert.match(formHtml, /<input type="checkbox" data-dash-setting="backup\.enabled".*checked/);
  assert.doesNotMatch(formHtml, /secrets\.api_key/);
  assert.match(formHtml, /Save changes/);

  const previewHtml = renderShell({
    route: { tab: "dashboard", project: "" },
    dashboardSection: "settings",
    dashboardData: {
      ...baseData,
      settingsPreview: { preview_id: "prev-123", summary: "ui.default: app -> dashboard" },
    },
  });
  assert.match(previewHtml, /data-action="dash-apply-settings" data-preview-id="prev-123"/);
  assert.match(previewHtml, /Apply changes/);
});
