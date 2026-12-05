import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardAutonomy } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/autonomy", () => {
  assert.equal(dashboardSection("autonomy"), "autonomy");
  assert.deepEqual(parseAppRoute("#/dashboard/autonomy"), { tab: "dashboard", project: "", section: "autonomy" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "autonomy" }), "#/dashboard/autonomy");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "autonomy"));
});

test("renderDashboardAutonomy renders cadence, steer controls, break ladder, and facet coverage inside renderShell", () => {
  const status = {
    at: "2026-12-04T19:00:00Z",
    cadence_s: 3600,
    allowed: true,
    paused: false,
    streak: 0,
    runs: 4,
    focus: "code",
    facets: [{ facet: "code", covered: true, goals: ["g1"], weight: 1, scorable: 2, focus: "code" }],
  };
  const html = renderDashboardAutonomy({ status });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /Autonomy/);
  assert.match(html, /data-action="autonomy-pause"/);
  assert.match(html, /data-action="autonomy-resume"/);
  assert.match(html, /data-action="autonomy-focus"/);
  assert.match(html, /data-action="autonomy-plan"/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "autonomy" },
    wbAutonomy: status,
  });
  assert.match(shellHtml, /aria-label="Autonomy"/);
  assert.match(shellHtml, /Facet coverage/);
});

test("controller loads autonomy status and confirms pause/resume/plan before posting", async () => {
  const calls = [];
  const confirms = [];
  let allowConfirm = true;
  const state = { route: { tab: "dashboard", project: "", section: "autonomy" } };
  const api = {
    async get(path) {
      calls.push({ method: "GET", path });
      if (path === "/autonomy") return { allowed: true, paused: false, cadence_s: 3600, facets: [] };
      return {};
    },
    async post(path, body) {
      calls.push({ method: "POST", path, body });
      return { allowed: body.action !== "pause", paused: body.action === "pause", focus: body.facet || "", facets: [] };
    },
  };
  const ctl = createDashboardWorkbenchController({
    state,
    api,
    render: () => {},
    confirm: (msg) => {
      confirms.push(msg);
      return allowConfirm;
    },
  });

  assert.equal(ctl.handles("autonomy"), true);

  await ctl.loadSection("autonomy");
  assert.equal(state.wbAutonomy.allowed, true);

  await ctl.runAutonomyAction("focus", { facet: "finance" });
  assert.ok(calls.some((c) => c.method === "POST" && c.path === "/autonomy" && c.body.action === "focus" && c.body.facet === "finance"));

  // Declined confirm must not post pause/resume/plan.
  allowConfirm = false;
  await ctl.runAutonomyAction("pause", { duration: "2h" });
  assert.equal(calls.filter((c) => c.body?.action === "pause").length, 0);
  assert.match(confirms.at(-1), /Pause autonomous planning/i);

  // Accepted confirm posts pause and resume.
  allowConfirm = true;
  await ctl.runAutonomyAction("pause", { duration: "2h" });
  assert.ok(calls.some((c) => c.method === "POST" && c.body?.action === "pause" && c.body?.duration === "2h"));
  assert.equal(state.wbAutonomy.paused, true);

  await ctl.runAutonomyAction("resume");
  assert.ok(calls.some((c) => c.method === "POST" && c.body?.action === "resume"));
  assert.match(confirms.at(-1), /Resume autonomous planning/i);
  assert.equal(state.wbAutonomy.paused, false);
});
