import test from "node:test";
import assert from "node:assert/strict";

import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";
import { DASHBOARD_SECTIONS, dashboardSection, renderDashboardScreen } from "../views/dashboard.js";
import { createDashboardWorkbenchController } from "../components/dashboard-workbench.js";

test("dashboard routes recognize #/dashboard/screen", () => {
  assert.equal(dashboardSection("screen"), "screen");
  assert.deepEqual(parseAppRoute("#/dashboard/screen"), { tab: "dashboard", project: "", section: "screen" });
  assert.equal(appRouteHash({ tab: "dashboard", section: "screen" }), "#/dashboard/screen");
  assert.ok(DASHBOARD_SECTIONS.some(([id]) => id === "screen"));
});

test("renderDashboardScreen renders grant panel, live capture controls, and capabilities inside renderShell", () => {
  const status = {
    enabled: true,
    grant: { id: "g-1", reason: "watch build", remaining_s: 300, actions: 2 },
    capabilities: { session: "x11", display: ":0", size: [1920, 1080] },
    recent_grants: [],
  };
  const html = renderDashboardScreen({ status, watching: false });
  assert.match(html, /fa-dash-workbench/);
  assert.match(html, /Live capture/);
  assert.match(html, /data-action="screen-start"/);
  assert.match(html, /data-action="screen-stop"/);

  const shellHtml = renderShell({
    route: { tab: "dashboard", project: "", section: "screen" },
    wbScreen: status,
    wbScreenWatching: true,
  });
  assert.match(shellHtml, /aria-label="Screen"/);
  assert.match(shellHtml, /Live capture/);
});

test("controller loads desktop status, captures frames, preserves frame on transport error, and stops on refusal", async () => {
  const calls = [];
  let captureMode = "ok";
  const state = { route: { tab: "dashboard", project: "", section: "screen" } };
  const api = {
    async get(path) {
      calls.push(path);
      if (path === "/desktop") {
        return { enabled: true, grant: { id: "g-1", remaining_s: 300 } };
      }
      if (path === "/desktop/capture") {
        if (captureMode === "ok") {
          return { image: "AAAA", media_type: "image/png", bytes: 4, size: [100, 100], sha256: "abc" };
        }
        if (captureMode === "transport") {
          const err = new Error("Failed to fetch");
          err.name = "TypeError";
          throw err;
        }
        const err = new Error("no active grant");
        err.status = 403;
        throw err;
      }
      return {};
    },
  };
  const ctl = createDashboardWorkbenchController({ state, api, render: () => {} });

  assert.equal(ctl.handles("screen"), true);

  await ctl.loadSection("screen");
  assert.equal(state.wbScreen.grant.id, "g-1");

  // Capture one frame cleanly.
  state.wbScreenWatching = true;
  await ctl.captureScreenFrame();
  assert.equal(state.wbScreenFrame.image, "AAAA");
  assert.equal(state.wbScreenTransport, "");

  // Transport error keeps last frame and increments retries without stopping watch.
  captureMode = "transport";
  await ctl.captureScreenFrame();
  assert.equal(state.wbScreenFrame.image, "AAAA");
  assert.equal(state.wbScreenWatching, true);
  assert.ok(state.wbScreenRetries >= 1);
  assert.ok(state.wbScreenTransport.length > 0);

  // Refusal (403) stops watching and records error.
  captureMode = "refused";
  await ctl.captureScreenFrame();
  assert.equal(state.wbScreenWatching, false);
  assert.match(state.wbScreenError, /grant/i);

  ctl.stopScreenWatch();
  assert.equal(state.wbScreenWatching, false);
});
