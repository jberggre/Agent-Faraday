import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardJournal } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/journal in primary navigation", () => {
  assert.equal(dashboardSection("journal"), "journal");
  assert.deepEqual(parseAppRoute("#/dashboard/journal"), { tab: "dashboard", project: "", section: "journal" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "journal" }), "#/dashboard/journal");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "journal"));
});

test("renderDashboardJournal renders plain-English report cards inside renderShell", () => {
  const journal = {
    at: "2026-12-14T07:35:00Z",
    headline: "Faraday is actively running an overnight self-improvement pass on a safe review branch.",
    nightshift: {
      active: true,
      status_label: "Working overnight",
      highlights: ["Working inside an isolated branch so your main files stay untouched."],
      raw_logs: ["Dec 14 Started faraday-nightshift.service"],
      morning_report: "# Morning Report\nAll tests passed.",
    },
    services: [
      { unit: "faraday-control.service", name: "Dashboard & Assistant API", state: "ok", status_label: "Running normally", explanation: "Serves this web app." },
    ],
    recent_runs: [
      { id: "run-1", project: "faraday-public", status_label: "Completed", tone: "ok", summary: "Ran tests", explanation: "Worked inside an isolated copy.", at: "2026-12-14T07:30:00Z" },
    ],
    files_explained: [
      { file: "MORNING.md (Nightshift Report)", plain_meaning: "A morning briefing." },
    ],
  };
  const html = renderDashboardJournal({ journal });
  assert.match(html, /Overnight &amp; Self-Build Report/);
  assert.match(html, /Working overnight/);
  assert.match(html, /System Health in Plain English/);
  assert.match(html, /What Faraday's Files &amp; Reports Mean/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "journal" },
    wbJournal: journal,
  });
  assert.match(shellHtml, /aria-label="Journal"/);
});

test("controller loads /workbench/journal on section activation", async () => {
  const state = { route: { tab: "dashboard", project: "", section: "journal" } };
  const api = {
    async get(path) {
      if (path === "/workbench/journal") return { ok: true, headline: "All good", services: [], recent_runs: [], files_explained: [], nightshift: {} };
      return {};
    },
    async post() {
      return {};
    },
  };
  const ctl = createDashboardWorkbenchController({ state, api, render: () => {} });
  assert.equal(ctl.handles("journal"), true);
  await ctl.loadSection("journal");
  assert.equal(state.wbJournal.headline, "All good");
});
