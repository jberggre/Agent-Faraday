import assert from "node:assert/strict";
import test from "node:test";

import { renderBuildPanel } from "../app-chat.js";
import { renderUsageTab } from "../components/settings-modal.js";
import { readFileSync } from "node:fs";
import { readCss } from "./_css.mjs";
import { renderShell } from "../app-shell.js";

test("empty build panel offers clickable starter prompt chips", () => {
  const html = renderBuildPanel({ project: { name: "Demo", path: "/tmp/demo" }, turns: [] });
  assert.match(html, /data-action="starter-prompt"/);
  assert.match(html, /Walk me through the files/);
  assert.match(html, /Polish the look &amp; feel/);
});

test("settings usage modal renders compact summary + redirect and connections hub offers actions and free assistants", () => {
  const usageHtml = renderShell({
    activeModal: "settings",
    settingsTab: "usage",
    status: { remaining: 42 },
    quotas: { ok: true, gpu: { remaining_minutes: 42 } },
    dashboardData: {
      bootstrap: { version: "0.9", counts: { runs: 2, conversations: 1, open_approvals: 1 } },
      plugins: [],
      settings: {},
    },
  });
  assert.match(usageHtml, /data-action="build-extend"/);
  assert.match(usageHtml, /2 runs · 1 conversations/);
  assert.match(usageHtml, /42 min left today/);
  assert.match(usageHtml, /data-action="dashboard-section" data-section="usage"/);
  assert.match(usageHtml, /Open full Usage &amp; Quotas/);
  assert.doesNotMatch(usageHtml, /id="fa-app-lessons"/);

  const dashUsageHtml = renderUsageTab({
    quotas: { ok: true, gpu: { remaining_minutes: 42 } },
    dashboardData: {
      bootstrap: {
        counts: { runs: 2, conversations: 1 },
        recent_runs: [
          { id: "r1", status: "succeeded", prompt: "Build page" },
          { id: "r2", status: "waiting", prompt: "Check deploy" },
        ],
      },
    },
  });
  assert.match(dashUsageHtml, />Finished</);
  assert.match(dashUsageHtml, />Waiting</);
  assert.doesNotMatch(dashUsageHtml, />succeeded</);
  assert.doesNotMatch(dashUsageHtml, />waiting</);

  const connectionsHtml = renderShell({
    route: { tab: "connections", project: "" },
    addonsItems: [],
  });
  assert.match(connectionsHtml, /Connections/);
  assert.match(connectionsHtml, /Connect AI assistants, external apps, and API keys in one place\./);
  assert.match(connectionsHtml, /Claude/);
  assert.match(connectionsHtml, /Gemini/);
  assert.match(connectionsHtml, /OpenCode Free/);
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
    activeModal: "settings",
    settingsTab: "safety",
    dashboardData: baseData,
  });
  assert.match(formHtml, /<select data-dash-setting="ui\.default"/);
  assert.match(formHtml, /<option value="app" selected>app<\/option>/);
  assert.match(formHtml, /<input type="checkbox" data-dash-setting="backup\.enabled".*checked/);
  assert.doesNotMatch(formHtml, /secrets\.api_key/);
  assert.match(formHtml, /Save changes/);

  const previewHtml = renderShell({
    activeModal: "settings",
    settingsTab: "safety",
    dashboardData: {
      ...baseData,
      settingsPreview: { preview_id: "prev-123", summary: "ui.default: app -> dashboard" },
    },
  });
  assert.match(previewHtml, /data-action="dash-apply-settings" data-preview-id="prev-123"/);
  assert.match(previewHtml, /Apply changes/);
});

test("applying settings from the Dashboard needs the words typed by the owner", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const modal = readFileSync(new URL("../components/settings-modal.js", import.meta.url), "utf8");
  assert.doesNotMatch(main, /confirm:\s*"APPLY SETTINGS"/);
  assert.match(main, /#dash-settings-confirm/);
  assert.match(modal, /id="dash-settings-confirm"/);
  assert.match(modal, /settingsPreview\.warnings/);
});

test("a starter prompt goes into the project's own draft box", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const start = main.indexOf('target.dataset.action === "starter-prompt"');
  const body = main.slice(start, main.indexOf("return;\n  }", start));
  assert.match(body, /setDraft\(prompt, project\)/);
  assert.match(body, /#build-prompt/);
  assert.doesNotMatch(body, /state\.draft\b|#app-prompt/);
});

test("the Dashboard shows each setting's real value and sends only what was changed", () => {
  const html = renderShell({
    activeModal: "settings", settingsTab: "safety", projects: [],
    dashboardData: {
      settings: { values: { "models.local_ollama_host": "http://127.0.0.1:11434", "offload.enabled": true } },
      settingsSchema: { sections: [{ title: "Models", fields: [
        { path: "models.local_ollama_host", type: "string", label: "Ollama host" },
        { path: "offload.enabled", type: "boolean", label: "Offload enabled" },
      ] }] },
    },
  });
  assert.match(html, /value="http:\/\/127\.0\.0\.1:11434"/);
  assert.match(html, /data-dash-setting="offload\.enabled"[^>]*data-dash-was="true"[^>]* checked/);
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /if \(now === String\(el\.dataset\.dashWas \?\? ""\)\) continue;/);
  assert.match(main, /Nothing was changed\./);
});

test("landing context entry preserves links/notes, shell applies wallpaper and motion attrs, and Add button uses secondary style", () => {
  const html = renderShell({
    route: { tab: "build", project: "/tmp/p" },
    projects: [{ name: "P", path: "/tmp/p" }],
    drawerOpen: true,
    wallpaper: "nebula",
    reducedMotion: true,
  });
  assert.match(html, /class="fa-app-shell has-drawer"[^>]*data-wallpaper="nebula"[^>]*data-reduced-motion="true"/);
  assert.match(html, /id="fa-app-wallpaper"/);

  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const entryFn = main.slice(main.indexOf("function addContextEntry()"), main.indexOf("function settleQuestion("));
  assert.doesNotMatch(entryFn, /if\s*\(path\)\s*addContextItem/);
  const onboarding = readFileSync(new URL("../components/onboarding.js", import.meta.url), "utf8");
  assert.match(onboarding, /class="fa-app-secondary fa-app-found-add"/);
});

test("theme cards carry their own text color and app-main guards races, popovers, and clipboard", () => {
  const css = readCss("app.css");
  assert.match(css, /\.fa-theme-card\s*\{[^}]*background:\s*var\(--fa-surface\);\s*color:\s*var\(--fa-text\);/);

  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /scrollRoute\s*=.*\$\{state\.activeModal \|\| ""\}:\$\{state\.settingsTab \|\| ""\}:\$\{state\.sideTab \|\| ""\}/);
  assert.match(main, /chatBusyByProject/);
  assert.match(main, /if \(state\.creating\) return;/);
  assert.match(main, /sameJson\(state\.status, nextStatus\)/);
  assert.match(main, /sameJson\(state\.setup, nextSetup\)/);
  assert.match(main, /Type a project name first\./);
  assert.match(main, /execCommand\?\.\("copy"\)/);
  assert.match(main, /favorites:\s*Array\.isArray\(state\.modelFavorites\)/);
  assert.match(main, /pickFavoriteModelByIndex/);
  assert.match(main, /state\.settingsTab === "usage"[^\n]*loadQuotas\(\)/);
  assert.match(main, /function openDashboard\(section\)[\s\S]*closeActiveModal\(\)/);
  assert.doesNotMatch(main, /state\.connectionsTab === "devices"/);
});
