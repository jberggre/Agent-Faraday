import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderAppShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardLogs, renderDashboardNav } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";
import { icon } from "../ui.js";

test("dashboard routes recognize #/dashboard/logs", () => {
  assert.equal(dashboardSection("logs"), "logs");
  assert.deepEqual(parseAppRoute("#/dashboard/logs"), { tab: "dashboard", project: "", section: "logs" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "logs" }), "#/dashboard/logs");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "logs"));
  const nav = renderDashboardNav("logs", icon);
  assert.match(nav, /data-section="logs"/);
  assert.match(nav, /is-active[^>]*data-section="logs"|data-section="logs"[^>]*is-active/);
});

test("renderDashboardLogs renders unit picker, read button, and journal lines", () => {
  const snapshot = {
    units: {
      runtime: [
        { name: "faraday-daemon.service", active: "active" },
        { name: "faraday-site.service", active: "active" },
      ],
    },
  };
  const html = renderDashboardLogs({
    snapshot,
    logsUnit: "faraday-site.service",
    logs: { text: "Dec 04 12:00:00 host faraday-site: ready\n", at: "2026-12-04T19:00:00Z" },
  });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /id="fw-log-unit"/);
  assert.match(html, /faraday-daemon\.service/);
  assert.match(html, /faraday-site\.service/);
  assert.match(html, /data-action="load-logs"/);
  assert.match(html, /Dec 04 12:00:00 host faraday-site: ready/);
});

test("renderAppShell renders Logs section inside Dashboard", () => {
  const html = renderAppShell({
    route: { tab: "dashboard", project: "", section: "logs" },
    snapshot: { units: { runtime: [{ name: "faraday-daemon.service", active: "active" }] } },
    wbLogsUnit: "faraday-daemon.service",
    wbLogs: { text: "line-1\nline-2", at: "2026-12-04T19:00:00Z" },
  });
  assert.match(html, /aria-label="Logs"/);
  assert.match(html, /line-1/);
  assert.match(html, /id="fw-log-unit"/);
});

test("dashboard workbench controller loads and refreshes logs on demand", async () => {
  const calls = [];
  let renders = 0;
  const state = {
    route: { tab: "dashboard", project: "", section: "logs" },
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

  await ctl.loadSection("logs");
  assert.equal(state.wbLogsUnit, "faraday-daemon.service");
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0], { path: "/logs", params: { unit: "faraday-daemon.service", lines: 160 } });
  assert.equal(state.wbLogs.text, "journal for faraday-daemon.service");
  assert.ok(renders >= 1);

  await ctl.loadLogs("faraday-site.service");
  assert.equal(state.wbLogsUnit, "faraday-site.service");
  assert.equal(state.wbLogs.text, "journal for faraday-site.service");
});
