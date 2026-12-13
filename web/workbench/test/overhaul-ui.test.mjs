import assert from "node:assert/strict";
import test from "node:test";

import { renderModelPickerPopover } from "../components/model-picker.js";
import { renderWorkspaceBar } from "../components/workspace-bar.js";
import { buildDesignerSrcdoc, stripDesignerHtml } from "../components/site-studio.js";
import { renderAppAutomations } from "../views/app-automations.js";
import { renderShell } from "../app-shell.js";
import { renderSettingsModal } from "../components/settings-modal.js";

test("renderModelPickerPopover renders grouped rows, search, favorites shortcuts, and routing pill", () => {
  const html = renderModelPickerPopover({
    models: [
      { id: "ollama", label: "Ollama", hosted: false, available: true, models: [{ id: "gemma4:12b", label: "Gemma 4 12B" }] },
      { id: "qwen", label: "Qwen", hosted: true, available: true, models: [{ id: "qwen3.6", label: "Qwen 3.6" }] },
    ],
    selectedModel: "gemma4:12b",
    routingMode: "auto",
    favorites: ["gemma4:12b"],
    open: true,
    activeRail: "favorites",
  });
  assert.match(html, /data-action="composer-route-mode"/);
  assert.doesNotMatch(html, /data-action="model-rail-pick"/); // the cryptic icon rail was replaced by named groups
  assert.match(html, /fa-mp-group-title">Favorites</);
  assert.match(html, /data-action="model-picker-search"/);
  assert.match(html, /Ctrl\+1/);
  assert.match(html, /Gemma 4 · 12B dense/);
});

test("renderWorkspaceBar renders Open in VS Code, project script, and git commit & push", () => {
  const html = renderWorkspaceBar({
    projectPath: "/tmp/demo",
    gitStatus: { branch: "feat/demo", insertions: 12, deletions: 3, changed: 2 },
    scripts: [{ name: "test", cmd: "npm test" }],
    scriptOpen: true,
  });
  assert.match(html, /Open in VS Code/);
  assert.match(html, /Add project script/);
  assert.match(html, /feat\/demo/);
  assert.match(html, /Commit &amp; push/);
  assert.match(html, /data-action="run-project-script"/);
});

test("buildDesignerSrcdoc injects inlinedCss and stripDesignerHtml removes temporary tags", () => {
  const srcdoc = buildDesignerSrcdoc("<html><head></head><body><h1>Hi</h1></body></html>", "", "body { color: cyan; }");
  assert.match(srcdoc, /__fa_designer_css__/);
  assert.match(srcdoc, /body \{ color: cyan; \}/);
  const cleaned = stripDesignerHtml(srcdoc);
  assert.doesNotMatch(cleaned, /__fa_designer_css__/);
  assert.doesNotMatch(cleaned, /__fa_designer_bridge__/);
});

test("renderAppAutomations renders Jobs with Automations, Quick Tasks, Supervised Tasks, collapsible New Job builder, and daily-limit toggle", () => {
  const html = renderAppAutomations({
    jobsSubtab: "side",
    jobsData: {
      side_jobs: [{ id: "j1", kind: "side", title: "Portal Sync", prompt: "Sync orders", count_gpu: false }],
      day_jobs: [],
    },
  });
  assert.match(html, /<h1>Jobs<\/h1>/);
  assert.match(html, /data-subtab="automations"/);
  assert.match(html, /data-subtab="side"/);
  assert.match(html, /data-subtab="day"/);
  assert.match(html, /Quick Tasks/);
  assert.match(html, /Supervised Tasks/);
  assert.match(html, /fa-jobs-builder-toggle/);
  assert.match(html, /Count toward daily limit/);
  assert.match(html, /data-action="jobs-build-prompt"/);
  assert.match(html, /data-action="jobs-toggle-gpu"/);
});

test("renderShell includes Connections & Live Voice on Dashboard and Context Overview in App drawer", () => {
  const dash = renderShell({ route: { tab: "dashboard", section: "overview" } });
  assert.match(dash, /data-action="open-connections"/);
  assert.match(dash, /\/faraday\/live\.html/);

  const app = renderShell({
    route: { tab: "build", project: "/tmp/demo" },
    projects: [{ path: "/tmp/demo", name: "demo" }],
    drawerOpen: true,
    sideTab: "preview",
  });
  assert.match(app, /fa-ctx-overview/);
  assert.match(app, /Preview &(?:amp;)? files/);
  assert.doesNotMatch(app, /Subagents/);
  assert.doesNotMatch(app, /Background Tasks/);
});

test("renderSettingsModal renders model picklists, Browse button, and info icons", () => {
  const html = renderSettingsModal({
    settingsTab: "safety",
    models: [{ id: "ollama", label: "Ollama", available: true, models: [{ id: "gemma4:12b", label: "Gemma 4 12B" }] }],
    dashboardData: {
      settings: { "models.local_ollama_host": "http://127.0.0.1:11434", "models.roster.dispatcher.model": "gemma4:12b" },
      settingsSchema: {
        sections: [
          {
            id: "models",
            title: "Models",
            fields: [
              { path: "models.local_ollama_host", label: "Ollama host", kind: "url", description: "HTTP(S) endpoint for local chat." },
              { path: "models.roster.dispatcher.model", label: "Dispatcher model", kind: "string", description: "Routing model." },
            ],
          },
        ],
      },
    },
  });
  assert.match(html, /fa-info-tip/);
  assert.match(html, /data-action="open-model-shop"/);
  assert.match(html, /<select[^>]*data-dash-setting="models\.roster\.dispatcher\.model"/);
  assert.doesNotMatch(html, /Ollama hostHTTP\(S\)/);
});
