import test from "node:test";
import assert from "node:assert/strict";

import { parseHash, routeHash, SECTION_LABELS, TOOL_SECTIONS } from "../router.js";
import { renderNav } from "../components/nav.js";
import { renderConnectors } from "../views/connectors.js";
import { renderAutonomy } from "../views/autonomy.js";
import { renderScreen } from "../views/screen.js";

const catalog = {
  at: "2026-11-25T00:00:00+00:00",
  rows: [
    {
      id: "github",
      name: "GitHub",
      kind: "mcp",
      summary: "Issues, pull requests and code search.",
      installed: false,
      missing_env: ["GITHUB_TOKEN"],
      needs: ["GITHUB_TOKEN"],
      state: "available",
      can_install: true,
    },
    {
      id: "telegram",
      name: "Telegram",
      kind: "builtin",
      summary: "Owner alerts and the inbound gateway.",
      installed: true,
      missing_env: [],
      needs: [],
      state: "ready",
      can_install: false,
    },
  ],
};

const installed = {
  ok: true,
  id: "github",
  state: "needs_setup",
  status: "installed_disabled",
  missing_env: ["GITHUB_TOKEN"],
  path: "/home/owner/.faraday/plugins/github",
  next: "Set the listed environment variables, then enable the plugin.",
};

const autonomy = {
  at: "2026-11-25T00:00:00+00:00",
  cadence_s: 1800,
  backoff_s: [1800, 3600, 7200],
  quiet_hours: ["23:00-07:00"],
  streak: 1,
  runs: 4,
  last_run: { at: "2026-11-24T23:00:00+00:00", duration_s: 640.0, temp_c: 74, over_budget: true, bad: true },
  next_plan_at: "2026-11-25T01:00:00+00:00",
  allowed: false,
  reason: "autonomy break",
  goals_mode: "auto",
  paused: false,
  focus: "cad",
  owner_open: 2,
  facets: [
    { facet: "code", goals: ["g-1"], weight: 2, scorable: 1, covered: true },
    { facet: "cad", goals: ["g-2"], weight: 1, scorable: 1, covered: true },
    { facet: "finance", goals: [], weight: 0, scorable: 0, covered: false },
  ],
};

const desktopStatus = {
  ok: true,
  at: "2026-11-25T00:00:00+00:00",
  enabled: true,
  grant: {
    id: "dg-20261125T000000-1",
    reason: "watch Faraday work",
    issued_at: "2026-11-25T00:00:00+00:00",
    expires_at: "2026-11-25T00:10:00+00:00",
    remaining_s: 421,
    actions: 3,
    scopes: [],
    windows: [],
  },
  recent_grants: [
    { id: "dg-1", reason: "earlier", expires_at: "2026-11-24T00:00:00+00:00", revoked_at: null, actions: 12, scopes: [] },
  ],
  capabilities: { session: "x11", display: ":0", size: [2560, 1440], xlib: true, xtest: true, scrot: "/usr/bin/scrot", locked: false, notes: [] },
};

test("the three owner tools have routes, labels and always-visible nav links", () => {
  assert.deepEqual(TOOL_SECTIONS, ["connectors", "autonomy", "screen"]);
  for (const name of TOOL_SECTIONS) {
    const route = parseHash(`#/${name}`);
    assert.equal(route.name, name);
    assert.equal(route.section, "home");
    assert.equal(routeHash({ name }), `#/${name}`);
    assert.ok(SECTION_LABELS[name]);
  }
  const html = renderNav({ activeSection: "home", activeRoute: "autonomy", preferences: { sidebar: ["home", "logs"] } });
  assert.match(html, /#\/connectors/);
  assert.match(html, /#\/autonomy/);
  assert.match(html, /#\/screen/);
  assert.match(html, /fw-nav-label/);
  assert.match(html, /aria-current="page"/);
});

test("the old Connectors page says where add-ons moved and links there", () => {
  const html = renderConnectors({});
  assert.match(html, /Add-ons have moved to the App\./);
  assert.match(html, /href="\/faraday\/app\.html#\/addons"/);
});

test("connectors list install state, one-click install and the env names", () => {
  const html = renderConnectors({ catalog });
  assert.match(html, /GitHub/);
  assert.match(html, /data-action="connector-install" data-connector="github"/);
  assert.match(html, /GITHUB_TOKEN/);
  assert.match(html, /built in/);
  assert.match(html, /available/);
  assert.match(html, /0\/1 packs installed · 1 built in · 0 need setup/);
});

test("custom connector fields are escaped and owner actions are shown", () => {
  const hostile = {
    at: "2026-11-25T00:00:00+00:00",
    rows: [
      {
        id: '"<img src=x onerror=run()>',
        name: '<svg onload="run()">',
        kind: '<script>run()</script>',
        summary: '<iframe src="x"></iframe>',
        installed: false,
        missing_env: ['<input onfocus="run()">'],
        needs: ['<label onmouseover="run()">'],
        state: '<script>run()</script>',
        can_install: true,
        owner: true,
      },
      {
        id: "another-notes",
        name: "Another",
        kind: "mcp",
        summary: "",
        installed: true,
        missing_env: ['<input onfocus="run()">'],
        needs: ['<label onmouseover="run()">'],
        state: "needs_setup",
        can_install: true,
        owner: true,
      },
    ],
    owner_file_error: '<img src=x onerror=run()>',
  };
  const html = renderConnectors({ catalog: hostile });

  assert.match(html, /Add your own/);
  assert.match(html, /runs a program on this computer/i);
  assert.match(html, /stays off until you install its pack/i);
  assert.match(html, /yours/);
  assert.match(html, /data-owner-connector="&quot;&lt;img/);
  assert.match(html, /&lt;svg onload=&quot;run\(\)&quot;&gt;/);
  assert.match(html, /&lt;script&gt;run\(\)&lt;\/script&gt;/);
  assert.match(html, /&lt;iframe src=&quot;x&quot;&gt;&lt;\/iframe&gt;/);
  assert.match(html, /&lt;input onfocus=&quot;run\(\)&quot;&gt;/);
  assert.match(html, /&lt;label onmouseover=&quot;run\(\)&quot;&gt;/);
  assert.doesNotMatch(html, /<script>run\(\)<\/script>/);
  assert.doesNotMatch(html, /<img src=x onerror=run\(\)>/);
});

test("a missing GitHub token has a write-only save form", () => {
  const github = {
    ...catalog,
    rows: [
      {
        ...catalog.rows[0],
        state: "needs_setup",
        installed: true,
        missing_env: ["GITHUB_TOKEN"],
      },
    ],
  };
  const html = renderConnectors({ catalog: github });

  assert.match(html, /GITHUB_TOKEN/);
  assert.match(html, /type="password"/);
  assert.match(html, /data-action="connector-save-secret" data-env="GITHUB_TOKEN">Save key/);
  assert.doesNotMatch(html, /control service environment/);
});

test("an optional unavailable provider reads not installed in a neutral badge", () => {
  const optionalProvider = {
    ...catalog,
    rows: [
      {
        id: "hermes",
        name: "Hermes",
        kind: "builtin",
        state: "not-installed",
        optional: true,
        reason: "Optional provider; install it only if you want to use it.",
        installed: false,
        missing_env: [],
        needs: [],
        can_install: false,
      },
    ],
  };
  const html = renderConnectors({ catalog: optionalProvider });

  assert.match(html, /fw-badge--muted">not installed/);
  assert.match(html, /Optional provider; install it only if you want to use it/);
  const requiredProvider = {
    ...optionalProvider,
    rows: [{ ...optionalProvider.rows[0], state: "missing-binary" }],
  };
  assert.match(renderConnectors({ catalog: requiredProvider }), /fw-badge--bad">missing binary/);
});

test("a needs_setup result names the env vars and never a value", () => {
  const html = renderConnectors({ catalog, result: installed, notice: "Installed github (needs_setup)." });
  assert.match(html, /Written to the plugin directory|written to the plugin directory/);
  assert.match(html, /needs setup/i);
  assert.match(html, /GITHUB_TOKEN/);
  assert.match(html, /\/home\/owner\/\.faraday\/plugins\/github/);
  assert.match(html, /Enable the plugin|enable the plugin/);
  assert.doesNotMatch(html, /ghp_/);
});

test("a refused install is shown as written nothing", () => {
  const html = renderConnectors({ error: "unknown connector 'nope'" });
  assert.match(html, /unknown connector/);
});

test("autonomy shows cadence, the gate, backoff and facet coverage", () => {
  const html = renderAutonomy({ status: autonomy });
  assert.match(html, /30 min/);
  assert.match(html, /autonomy break/);
  assert.match(html, /2 \/ 3/);
  assert.match(html, /1 h → 2 h|1 h/);
  assert.match(html, /23:00-07:00/);
  assert.match(html, /data-action="autonomy-pause"/);
  assert.match(html, /data-action="autonomy-resume"/);
  assert.match(html, /data-action="autonomy-plan"/);
  assert.match(html, /data-action="autonomy-focus"/);
  assert.match(html, /<option value="cad" selected>/);
  assert.match(html, /<strong>code<\/strong>/);
  assert.match(html, /finance/);
  assert.match(html, /74 °C/);
});

test("autonomy reports a paused owner state", () => {
  const html = renderAutonomy({ status: { ...autonomy, paused: true } });
  assert.match(html, /paused by owner/);
});

test("the screen panel refuses to look without a grant", () => {
  const html = renderScreen({ status: { ...desktopStatus, grant: null } });
  assert.match(html, /No grant — capture is refused/);
  assert.match(html, /faraday desktop grant --minutes 10/);
  assert.match(html, /fw-screen-empty/);
  assert.match(html, /data-action="screen-start" disabled/);
});

test("the screen panel shows the grant, the frame and how to stop", () => {
  const frame = {
    ok: true,
    captured_at: "2026-11-25T00:01:00+00:00",
    bytes: 2048,
    size: [1280, 720],
    sha256: "deadbeef",
    image: "iVBORw0KGgo=",
    grant: desktopStatus.grant,
  };
  const html = renderScreen({ status: desktopStatus, frame, watching: true });
  assert.match(html, /Grant active · 7 min left/);
  assert.match(html, /fw-screen-frame/);
  assert.match(html, /1280×720/);
  assert.match(html, /deadbeef/);
  assert.match(html, /data-action="screen-stop"/);
  assert.doesNotMatch(html, /data:image\/png;base64/);
});

test("the screen panel says when desktop control is disabled", () => {
  const html = renderScreen({ status: { ...desktopStatus, enabled: false, grant: null } });
  assert.match(html, /Desktop control is disabled/);
  assert.match(html, /desktop\.enabled/);
});
