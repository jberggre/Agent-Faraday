import test from "node:test";
import assert from "node:assert/strict";

import {
  ensureLogsSelection,
  logUnitNames,
  renderDaemons,
  renderLogs,
  renderNetwork,
  renderNotConnected,
  renderWebsite,
  resolveLogUnit,
} from "../views/system.js";

const snapshot = {
  site: {
    at: "2026-11-24T10:00:00+00:00",
    url: "http://127.0.0.1:8123/",
    public_url: "https://example.com",
    unit: { name: "faraday-site.service", active: "active", running: true, pid: 4021, file_state: "enabled" },
    process: { pid: 4021, name: "node", bind: "127.0.0.1", port: 8123, listening: true },
    http: { ok: true, status: 200, ms: 12 },
    public_tls: { ok: true, detail: "valid certificate" },
    declared: {
      name: "site",
      description: "The site",
      cwd: "/srv/site",
      command: ["node", "server/server.mjs"],
      cadence: { tier: "continuous", at: "02:30", interval: "15min" },
      env_keys: ["PUBLIC_URL"],
    },
    alignment: [],
  },
  network: {
    at: "2026-11-24T10:00:00+00:00",
    tunnel: {
      unit: "faraday-tunnel.service",
      active: true,
      state: "active",
      public_url: "https://example.com",
      public_http: { ok: true, status: 200 },
      ingress: { available: true, hostnames: ["example.com"] },
    },
    listeners: { rows: [{ port: 8123, bind: "127.0.0.1", exposure: "loopback", process: "node", pid: 4021 }] },
    interfaces: { rows: [{ name: "lo", state: "unknown", addresses: ["127.0.0.1/8"] }] },
    routes: { default: "default via 192.0.2.1 dev eth0" },
    dns: { nameservers: ["1.1.1.1"], search: ["lan"] },
    netdev: { interfaces: [{ name: "eth0", rx_bytes: 1024, rx_bps: 12, tx_bytes: 2048, tx_bps: 3 }] },
    tailscale: { available: true, backend_state: "Running", self: "faraday", peers: 2, magic_dns: "enabled" },
  },
  daemon: {
    at: "2026-11-24T10:00:00+00:00",
    state: "running",
    pid: 3999,
    lock_holder: { alive: true, pid: 3999 },
    loops: 10,
    ticks: 842,
    next_tick_at: "2026-11-24T10:01:00+00:00",
    last_tick_at: "2026-11-24T10:00:00+00:00",
    stop_file: "/home/owner/.faraday/state/daemon.stop",
  },
  units: {
    at: "2026-11-24T10:00:00+00:00",
    drift: { ok: true },
    declared: [
      {
        name: "watchdog",
        unit: "faraday-watchdog",
        enabled: true,
        cadence: "daily_light",
        schedule: "06:30",
        approval: "smart",
        gpu_policy: "cpu_only",
      },
    ],
    runtime: [
      {
        name: "watchdog",
        unit: "faraday-watchdog",
        managed_unit: "faraday-watchdog.timer",
        active: "waiting",
        pid: null,
        next_run: "2026-11-25T06:30:00+00:00",
        service_result: "success",
        installed: true,
      },
    ],
  },
  processes: {
    at: "2026-11-24T10:00:00+00:00",
    rows: [{ pid: 4021, ppid: 1, etime: "2h", comm: "node", cwd: "/srv/site", args: "node server/server.mjs" }],
  },
  jobs: {
    at: "2026-11-24T10:00:00+00:00",
    queue: { top: "job-7", counts: { build: 2 } },
    needs_owner: { count: 1, items: [{ id: "ask-1", title: "Approve the print", kind: "print", created_at: "2026-11-24T09:00:00+00:00" }] },
    goals: { mode: "queue" },
    budget: { day: "2026-11-24", spent_minutes: 4, cap_minutes: 90, remaining_minutes: 86 },
  },
  journal: {
    rows: [
      { at: "2026-11-24T10:00:00+00:00", action: "ran", job: "job-7", counts: { build: 2 }, ok: true },
      { at: "2026-11-24T09:45:00+00:00", action: "idle", job: null, counts: null, ok: true },
    ],
  },
};

test("website renders live host fields and not the old placeholder", () => {
  const html = renderWebsite({ snapshot });
  assert.match(html, /https:\/\/example\.com/);
  assert.match(html, /faraday-site\.service/);
  assert.match(html, /127\.0\.0\.1:8123/);
  assert.match(html, /valid certificate/);
  assert.match(html, /continuous · 15min/);
  assert.doesNotMatch(html, /continuous · 02:30/);
  assert.doesNotMatch(html, /lorem ipsum/i);
  assert.doesNotMatch(html, /Task 5B/);
});

test("network renders tunnel, bind, VPN and empty table states", () => {
  const html = renderNetwork({ snapshot });
  assert.match(html, /faraday-tunnel\.service/);
  assert.match(html, /example\.com/);
  assert.match(html, /Running/);
  assert.match(html, /127\.0\.0\.1/);
  assert.match(html, /1\.1\.1\.1/);

  const empty = renderNetwork({ snapshot: { network: { tunnel: {}, listeners: { rows: [] } } } });
  assert.match(empty, /No listening sockets were reported/);
});

test("an unplugged interface with no addresses is shown as muted no link", () => {
  const html = renderNetwork({
    snapshot: {
      network: {
        interfaces: {
          rows: [{ name: "enp4s0", state: "DOWN", addresses: [] }],
        },
      },
    },
  });

  assert.match(html, /fw-badge--muted">no link/);
  assert.doesNotMatch(html, /fw-badge--bad">DOWN/);
});

test("daemons render the lock, unit state, schedule and processes", () => {
  const html = renderDaemons({ snapshot });
  assert.match(html, /running/);
  assert.match(html, /pid 3999/);
  assert.match(html, /842/);
  assert.match(html, /faraday-watchdog\.timer/);
  assert.match(html, /06:30/);
  assert.match(html, /server\/server\.mjs/);
});

test("logs cover success, empty and error states", () => {
  const ok = renderLogs({
    logs: { at: "2026-11-24T10:00:00+00:00", unit: "faraday-site.service", text: "site is listening" },
    unit: "site",
    units: ["site", "watchdog"],
  });
  assert.match(ok, /site is listening/);
  assert.match(ok, /Read journal/);
  assert.deepEqual(logUnitNames(snapshot, "site"), ["watchdog", "site"]);

  const empty = renderLogs({ logs: { at: "2026-11-24T10:00:00+00:00", unit: "faraday-site.service", text: "" }, unit: "site" });
  assert.match(empty, /No journal lines returned/);

  const loading = renderLogs({ logs: { at: "2026-11-24T10:00:00+00:00", unit: "faraday-site.service", text: "old unit" }, loading: true, unit: "control" });
  assert.match(loading, /Reading journal lines for control/);
  assert.doesNotMatch(loading, /old unit/);

  const failed = renderLogs({ error: "control service is unavailable", unit: "site", units: ["site"] });
  assert.match(failed, /Journal unavailable/);
  assert.match(failed, /control service is unavailable/);
});

test("logs open on the first listed service and ask for no log when none are set up", () => {
  const emptySnapshot = { units: { declared: [], runtime: [] } };
  assert.deepEqual(logUnitNames(null), []);
  assert.deepEqual(logUnitNames(emptySnapshot), []);
  assert.equal(resolveLogUnit(emptySnapshot, "site"), "");
  assert.equal(resolveLogUnit(snapshot, "site"), "watchdog");
  assert.equal(
    resolveLogUnit(
      { units: { declared: [{ name: "daemon" }, { name: "watchdog" }], runtime: [] } },
      "",
    ),
    "daemon",
  );
  assert.equal(
    resolveLogUnit(
      { units: { declared: [{ name: "daemon" }, { name: "watchdog" }], runtime: [] } },
      "watchdog",
    ),
    "watchdog",
  );

  const requested = [];
  let rendered = 0;
  const noServicesState = { snapshot: emptySnapshot, logsUnit: "", logs: null, logsError: "", logsLoading: false };
  assert.equal(
    ensureLogsSelection(noServicesState, {
      load: (unit) => requested.push(unit),
      render: () => { rendered += 1; },
    }),
    false,
  );
  assert.deepEqual(requested, []);
  assert.equal(rendered, 1);

  const noServicesHtml = renderLogs({ units: logUnitNames(emptySnapshot), unit: noServicesState.logsUnit });
  assert.match(noServicesHtml, /No services are set up on this computer\./);
  assert.doesNotMatch(noServicesHtml, /<select|Read journal|site/);

  const multiState = {
    snapshot: { units: { declared: [{ name: "daemon" }, { name: "watchdog" }], runtime: [] } },
    logsUnit: "",
    logs: null,
    logsError: "",
    logsLoading: false,
  };
  assert.equal(
    ensureLogsSelection(multiState, {
      load: (unit) => requested.push(unit),
      render: () => { rendered += 1; },
    }),
    true,
  );
  assert.deepEqual(requested, ["daemon"]);
  assert.equal(multiState.logsUnit, "daemon");

  const selectedHtml = renderLogs({ units: logUnitNames(multiState.snapshot), unit: multiState.logsUnit });
  assert.match(selectedHtml, /<option value="daemon" selected>daemon<\/option>/);
  assert.match(selectedHtml, /<option value="watchdog">watchdog<\/option>/);
});

test("agents and providers are visibly not connected", () => {
  const agents = renderNotConnected("agents");
  assert.match(agents, /not connected yet/i);
  assert.match(agents, /nothing is shown rather than pretending/i);
  assert.match(renderNotConnected("providers"), /not connected yet/i);
});

test("snapshot failure is an explicit read failure, not fake data", () => {
  const html = renderWebsite({ snapshot: null, loading: false, error: "control service timed out" });
  assert.match(html, /Read failed/);
  assert.match(html, /control service timed out/);
  assert.match(html, /no values are being guessed/i);
});

test("host URLs keep http(s) links and refuse an executable scheme", () => {
  const unsafe = { ...snapshot, site: { ...snapshot.site, public_url: "javascript:alert(1)" } };
  const html = renderWebsite({ snapshot: unsafe });
  assert.doesNotMatch(html, /href="javascript:/i);
  assert.match(html, /javascript:alert\(1\)/);
});
