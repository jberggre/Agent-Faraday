import test from "node:test";
import assert from "node:assert/strict";

import { renderAppAutomations } from "../views/app-automations.js";
import { renderScreen } from "../views/screen.js";
import { renderShell } from "../app-shell.js";

test("an automation's state comes from what the service reported, not from being switched on", () => {
  const rows = [
    { name: "a", enabled: true, cadence: { tier: "daily_light", at: "06:30" }, runtime: { active: "inactive" } },
    { name: "b", enabled: true, cadence: { tier: "daily_light", at: "07:00" } },
    { name: "c", cadence: { tier: "daily_light", at: "08:00" } },
  ];
  const html = renderAppAutomations({ data: { rows } });
  const card = (name) => html.slice(html.indexOf(`data-automation-name="${name}"`), html.indexOf("</article>", html.indexOf(`data-automation-name="${name}"`)));
  assert.match(card("a"), /inactive/);
  assert.doesNotMatch(card("a"), /is-running/);
  assert.match(card("b"), /not reported/);
  assert.doesNotMatch(card("b"), /is-running/);
  // A row that does not say it is on is not counted as on.
  assert.match(html, /Active<\/span><strong class="fa-cmd-kpi-value">2</);
});

test("an expired screen grant is not shown as active", () => {
  const html = renderScreen({ status: { grant: { id: "g1", reason: "watch", remaining_s: 0 } } });
  assert.doesNotMatch(html, /Grant active/);
  assert.match(html, /Grant expired/);
  const live = renderScreen({ status: { grant: { id: "g1", reason: "watch", remaining_s: 300 } } });
  assert.match(live, /Grant active · 5 min left/);
});

test("the Preview button says Ready only when a preview was found", () => {
  const base = { route: { tab: "build", project: "/p/site" }, projects: [{ path: "/p/site", name: "Site" }], drawerOpen: false };
  const changedOnly = renderShell({
    ...base,
    preview: { found: false },
    turns: [{ id: "r1", status: "done", files: ["index.html"], steps: [], approvals: [] }],
  });
  assert.doesNotMatch(changedOnly, /fa-drawer-badge">Ready/);
  const found = renderShell({ ...base, preview: { found: true } });
  assert.match(found, /fa-drawer-badge">Ready/);
});

test("a run the owner stopped says so in plain words, not as a failure", async () => {
  const { applyRunEvent, renderBuildPanel } = await import("../app-chat.js");
  const turns = applyRunEvent(
    [{ id: "r1", runId: "r1", status: "awaiting_approval", approvals: [], steps: [] }],
    { kind: "run.cancelled", run_id: "r1", data: { reason: "you said not now", text: "" } },
  );
  assert.equal(turns[0].status, "cancelled");
  const html = renderBuildPanel({ turns, project: { path: "/p", name: "P" } });
  assert.match(html, /Stopped — you said not now/);
  assert.doesNotMatch(html, /fa-app-turn--failed|Something went wrong/);
});

test("a model list that could not be read says so in the picker, not as a red error", async () => {
  const { renderShell: shell } = await import("../app-shell.js");
  const html = shell({
    route: { tab: "build", project: "/p" },
    projects: [{ path: "/p", name: "P" }],
    modelBoxOpen: true,
    modelCatalogue: [],
    modelsError: "Faraday could not list the models right now. Auto still works.",
  });
  assert.match(html, /could not list the models right now/);
  assert.doesNotMatch(html, /No models are configured yet/);
});

test("the memory card says how sharing happens and never claims it already did", async () => {
  const { renderConnectionsHub } = await import("../views/connections-hub.js");
  const html = renderConnectionsHub({ setup: null });
  assert.doesNotMatch(html, /Sync memory &amp; style now/);
  assert.match(html, /faraday memory --export/);
});

test("a hub open on this computer only does not suggest another device can reach it", async () => {
  const { renderDevicesPanel } = await import("../views/devices.js");
  const local = renderDevicesPanel({ devices: { hub: { running: true, url: "http://127.0.0.1:8788", scope: "local", started_here: true }, devices: [] } });
  assert.match(local, /Only this computer/);
  assert.doesNotMatch(local, /check its firewall/);
  const closed = renderDevicesPanel({ devices: { hub: { running: false, problem: "cannot reach the hub at http://192.0.2.5:8788: [Errno 111] Connection refused" }, devices: [] } });
  assert.doesNotMatch(closed, /Connection refused/);
});
