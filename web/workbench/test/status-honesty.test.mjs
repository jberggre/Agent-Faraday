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
