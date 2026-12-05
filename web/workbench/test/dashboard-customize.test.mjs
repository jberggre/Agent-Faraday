import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardCustomize } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";
import { normalizePreferences } from "../state.js";

test("dashboard routes recognize #/dashboard/customize", () => {
  assert.equal(dashboardSection("customize"), "customize");
  assert.deepEqual(parseAppRoute("#/dashboard/customize"), { tab: "dashboard", project: "", section: "customize" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "customize" }), "#/dashboard/customize");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "customize"));
});

test("renderDashboardCustomize renders layout controls inside renderShell", () => {
  const preferences = normalizePreferences({ wallpaper: "nebula", reduced_motion: true });
  const html = renderDashboardCustomize({ preferences });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /Customize Home/);
  assert.match(html, /data-action="reset-preferences"/);
  assert.match(html, /data-action="section-up"/);
  assert.match(html, /data-action="widget-up"/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "customize" },
    wbPreferences: preferences,
  });
  assert.match(shellHtml, /aria-label="Customize"/);
  assert.match(shellHtml, /Customize Home/);
});

test("controller loads, reorders, toggles, and resets workbench layout preferences", async () => {
  const calls = [];
  const state = { route: { tab: "dashboard", project: "", section: "customize" } };
  let stored = normalizePreferences({});
  const api = {
    async get(path) {
      calls.push({ method: "GET", path });
      if (path === "/workbench/preferences") return { preferences: stored };
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      if (path === "/workbench/preferences") {
        stored = normalizePreferences({ ...stored, ...body });
        return { preferences: stored };
      }
      return {};
    },
  };
  const ctl = createDashboardWorkbenchController({ state, api, render: () => {} });

  assert.equal(ctl.handles("customize"), true);

  await ctl.loadSection("customize");
  assert.ok(Array.isArray(state.wbPreferences.sidebar));
  const second = state.wbPreferences.sidebar[1];

  await ctl.movePreferenceItem("sidebar", second, -1);
  assert.equal(state.wbPreferences.sidebar[0], second);
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/workbench/preferences"));

  await ctl.savePreferences({ reduced_motion: true });
  assert.equal(state.wbPreferences.reduced_motion, true);

  await ctl.resetPreferences();
  assert.equal(state.wbPreferences.reduced_motion, false);
  assert.equal(state.wbPreferences.sidebar[0], "home");
});
