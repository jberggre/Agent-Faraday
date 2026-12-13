import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard removes customize section and redirects #/dashboard/customize to Settings Appearance", () => {
  assert.equal(DASHBOARD_SECTIONS.some(([id]) => id === "customize"), false);
  assert.equal(dashboardSection("customize"), "overview");
  assert.deepEqual(parseAppRoute("#/dashboard/customize"), {
    tab: "dashboard",
    project: "",
    section: "overview",
    settingsTab: "appearance",
  });
  assert.equal(appRouteHash({ tab: "dashboard", section: "customize" }), "#/dashboard");

  const ctl = createDashboardWorkbenchController({ state: {}, api: {}, render: () => {} });
  assert.equal(ctl.handles("customize"), false);
  assert.equal(ctl.loadPreferences, undefined);
});

test("Settings Appearance tab serves wallpaper, theme, and reduced motion controls without legacy customize view", () => {
  const shellHtml = renderShell({
    activeModal: "settings",
    settingsTab: "appearance",
    theme: "nebula-dark",
    wallpaper: "nebula",
    reducedMotion: true,
  });
  assert.match(shellHtml, /aria-label="Appearance"/);
  assert.match(shellHtml, /data-action="pick-wallpaper" data-wallpaper="nebula"/);
  assert.match(shellHtml, /data-action="toggle-reduced-motion"/);
  assert.doesNotMatch(shellHtml, /Bare \(TUI\)/);
  assert.doesNotMatch(shellHtml, /fa-dash-customize/);
});
