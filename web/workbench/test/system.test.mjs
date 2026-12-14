import test from "node:test";
import assert from "node:assert/strict";

import {
  ensureLogsSelection,
  logUnitNames,
  renderLogs,
  resolveLogUnit,
  syncLogsSelection,
} from "../views/system.js";

const snapshot = {
  units: {
    declared: [{ name: "watchdog" }],
    runtime: [{ name: "watchdog" }],
  },
};

test("logs cover success, empty, loading, error and snapshot failure states", () => {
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

  const snapLoading = renderLogs({ units: [], snapshotLoading: true });
  assert.match(snapLoading, /Reading the host/);

  const snapError = renderLogs({ units: [], snapshotError: "control service timed out" });
  assert.match(snapError, /Read failed/);
  assert.match(snapError, /control service timed out/);
  assert.match(snapError, /no values are being guessed/i);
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

  const staleState = {
    snapshot: { units: { declared: [{ name: "daemon" }, { name: "watchdog" }], runtime: [] } },
    logsUnit: "removed",
    logs: { requested_unit: "removed", text: "old" },
    logsError: "old error",
  };
  assert.equal(syncLogsSelection(staleState), "daemon");
  assert.equal(staleState.logsUnit, "daemon");
  assert.equal(staleState.logs, null);
  assert.equal(staleState.logsError, "");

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
