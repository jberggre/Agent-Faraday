import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardConfig } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/config", () => {
  assert.equal(dashboardSection("config"), "config");
  assert.deepEqual(parseAppRoute("#/dashboard/config"), { tab: "dashboard", project: "", section: "config" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "config" }), "#/dashboard/config");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "config"));
});

test("renderDashboardConfig renders editable settings, diff preview, and revisions inside renderShell", () => {
  const settings = {
    at: "2026-12-04T19:00:00Z",
    sections: [{ id: "thermal", title: "Thermal", fields: [{ path: "thermal.throttle_at_c", label: "Throttle C", type: "integer", value: 90 }] }],
    secrets: [{ name: "GEMINI_API_KEY", present: true }],
    raw: "thermal:\n  throttle_at_c: 90\n",
  };
  const preview = { preview_id: "cfg-1", changes: [{ path: "thermal.throttle_at_c", old: 90, new: 85 }], diff: "-90\n+85", confirm: "APPLY SETTINGS" };
  const revisions = { confirm: "REVERT SETTINGS", revisions: [{ id: "r-1", section: "thermal", applied: true }] };
  const html = renderDashboardConfig({ settings, preview, revisions });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /id="fw-settings-form"/);
  assert.match(html, /id="fw-settings-apply"/);
  assert.match(html, /APPLY SETTINGS/);
  assert.match(html, /REVERT SETTINGS/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "config" },
    wbSettings: settings,
    wbSettingsPreview: preview,
    wbSettingsRevisions: revisions,
  });
  assert.match(shellHtml, /aria-label="Config"/);
  assert.match(shellHtml, /APPLY SETTINGS/);
});

test("controller loads settings/revisions, previews patch, applies with confirmation, and reverts", async () => {
  const calls = [];
  const state = { route: { tab: "dashboard", project: "", section: "config" } };
  const api = {
    async get(path) {
      calls.push({ method: "GET", path });
      if (path === "/workbench/settings") {
        return { sections: [{ id: "thermal", fields: [{ path: "thermal.throttle_at_c", type: "integer", value: 90 }] }] };
      }
      if (path === "/workbench/settings/revisions") {
        return { confirm: "REVERT SETTINGS", revisions: [{ id: "rev-7", section: "thermal", applied: true }] };
      }
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      if (path === "/workbench/settings/preview") {
        return { preview_id: "prev-7", diff: "+85", confirm: "APPLY SETTINGS", changes: [{ path: "thermal.throttle_at_c", old: 90, new: 85 }] };
      }
      return { ok: true };
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => {},
    prompt: () => "REVERT SETTINGS",
  });

  assert.equal(ctl.handles("config"), true);

  await ctl.loadSection("config");
  assert.equal(state.wbSettings.sections.length, 1);
  assert.equal(state.wbSettingsRevisions.revisions.length, 1);

  await ctl.previewSettings({ "thermal.throttle_at_c": 85 });
  assert.equal(state.wbSettingsPreview.preview_id, "prev-7");

  await ctl.applySettings("prev-7", "APPLY SETTINGS");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/settings/apply" && c.body.preview_id === "prev-7"));
  assert.equal(state.wbSettingsPreview, null);

  await ctl.revertSettings("rev-7");
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/settings/revert" && c.body.revision === "rev-7"));
});

test("clicking an input inside #fw-settings-form does not trigger previewSettings; submitting does", async () => {
  const calls = [];
  const listeners = {};
  const fakeRoot = {
    addEventListener(type, fn) {
      (listeners[type] ||= []).push(fn);
    },
    querySelector() { return null; },
  };
  const state = {
    route: { tab: "dashboard", project: "", section: "config" },
    wbSettings: { sections: [{ id: "thermal", fields: [{ path: "thermal.throttle_at_c", type: "integer", value: 90 }] }] },
  };
  const api = {
    async post(path, body) {
      calls.push({ path, body });
      return { preview_id: "p1", diff: "+85", confirm: "APPLY SETTINGS" };
    },
  };
  createDashboardWorkbenchController({ root: fakeRoot, state, api, render: () => {} });

  const formNode = {
    closest: (sel) => (sel === "#fw-settings-form" ? formNode : null),
    querySelectorAll: () => [{ dataset: { settingPath: "thermal.throttle_at_c", settingKind: "integer" }, value: "85" }],
  };
  let prevented = false;
  for (const fn of listeners.click || []) {
    fn({ target: formNode, preventDefault() { prevented = true; } });
  }
  assert.equal(prevented, false);
  assert.equal(calls.length, 0);

  for (const fn of listeners.submit || []) {
    fn({ target: formNode, preventDefault() { prevented = true; } });
  }
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(prevented, true);
  assert.ok(calls.some((c) => c.path === "/workbench/settings/preview"));
});
