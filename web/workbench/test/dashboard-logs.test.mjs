import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { appRouteHash, parseAppRoute, renderAppShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardNav, renderDashboardSystem } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";
import { icon } from "../ui.js";

test("dashboard folds logs into system and redirects #/dashboard/logs to System Logs subtab", () => {
  assert.equal(DASHBOARD_SECTIONS.some(([id]) => id === "logs"), false);
  assert.equal(dashboardSection("logs"), "overview");
  assert.deepEqual(parseAppRoute("#/dashboard/logs"), {
    tab: "dashboard",
    project: "",
    section: "system",
    systemSubtab: "logs",
  });
  assert.equal(appRouteHash({ tab: "dashboard", section: "logs" }), "#/dashboard");
  const nav = renderDashboardNav("system", icon);
  assert.doesNotMatch(nav, /data-section="logs"/);
  assert.match(nav, /is-active[^>]*data-section="system"|data-section="system"[^>]*is-active/);
});

test("renderDashboardSystem renders Services & Checks and Logs subtabs", () => {
  const snapshot = {
    units: {
      runtime: [
        { name: "faraday-daemon.service", active: "active" },
        { name: "faraday-site.service", active: "active" },
      ],
    },
  };
  const statusHtml = renderDashboardSystem({ snapshot, systemSubtab: "status" });
  assert.match(statusHtml, /data-action="system-subtab" data-subtab="status" aria-selected="true"/);
  assert.match(statusHtml, /data-action="system-subtab" data-subtab="logs" aria-selected="false"/);
  assert.match(statusHtml, /Services/);
  assert.doesNotMatch(statusHtml, /id="fw-log-unit"/);

  const logsHtml = renderDashboardSystem({
    snapshot,
    systemSubtab: "logs",
    logsUnit: "faraday-site.service",
    logs: { text: "Dec 04 12:00:00 host faraday-site: ready\n", at: "2026-12-04T19:00:00Z" },
  });
  assert.match(logsHtml, /data-action="system-subtab" data-subtab="logs" aria-selected="true"/);
  assert.match(logsHtml, /fa-dash-workbench/);
  assert.match(logsHtml, /id="fw-log-unit"/);
  assert.match(logsHtml, /faraday-daemon\.service/);
  assert.match(logsHtml, /faraday-site\.service/);
  assert.match(logsHtml, /data-action="load-logs"/);
  assert.match(logsHtml, /Dec 04 12:00:00 host faraday-site: ready/);
});

test("renderAppShell renders Logs subtab inside Dashboard -> System", () => {
  const html = renderAppShell({
    route: { tab: "dashboard", project: "", section: "system" },
    systemSubtab: "logs",
    snapshot: { units: { runtime: [{ name: "faraday-daemon.service", active: "active" }] } },
    wbLogsUnit: "faraday-daemon.service",
    wbLogs: { text: "line-1\nline-2", at: "2026-12-04T19:00:00Z" },
  });
  assert.match(html, /aria-label="System"/);
  assert.match(html, /line-1/);
  assert.match(html, /id="fw-log-unit"/);
});

test("dashboard workbench controller loads and refreshes logs on demand via loadLogs", async () => {
  const calls = [];
  let renders = 0;
  const state = {
    route: { tab: "dashboard", project: "", section: "system" },
    systemSubtab: "logs",
    snapshot: { units: { runtime: [{ name: "faraday-daemon.service" }, { name: "faraday-site.service" }] } },
    wbLogs: null,
    wbLogsUnit: "",
    wbLogsLoading: false,
    wbLogsError: "",
  };
  const api = {
    async get(path, params) {
      calls.push({ path, params });
      return { text: `journal for ${params.unit}`, at: "2026-12-04T19:05:00Z" };
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => { renders += 1; },
    loadSnapshot: async () => state.snapshot,
  });

  assert.equal(ctl.handles("logs"), false);
  await ctl.loadLogs();
  assert.equal(state.wbLogsUnit, "faraday-daemon.service");
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0], { path: "/logs", params: { unit: "faraday-daemon.service", lines: 160 } });
  assert.equal(state.wbLogs.text, "journal for faraday-daemon.service");
  assert.ok(renders >= 1);

  await ctl.loadLogs("faraday-site.service");
  assert.equal(state.wbLogsUnit, "faraday-site.service");
  assert.equal(state.wbLogs.text, "journal for faraday-site.service");
});

test("app-main handles system-subtab and automatically loads logs when active", () => {
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(main, /target\.dataset\.action === "system-subtab"/);
  assert.match(main, /state\.systemSubtab === "logs"\) void wbCtl\.loadLogs/);
});
