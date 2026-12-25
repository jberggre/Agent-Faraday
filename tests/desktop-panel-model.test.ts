// Desktop panel view model: hidden when the daemon has no desktop control, a single off toggle row
// when the opt-in is off, the banner only while a grant is active, Stop always visible while running,
// the countdown, the viewer words and the strike warning at the grant. Pure: no React, no fetch.
import test from "node:test";
import assert from "node:assert/strict";
import { BANNER_TEXT, desktopView, formatCountdown, type DesktopStatusShape } from "../apps/web/src/desktopModel.ts";

const NOW = "2026-12-20T10:00:30.000Z";
const GRANT = { id: "g", windowId: "session", startedAt: "2026-12-20T10:00:00.000Z", expiresAt: "2026-12-20T10:05:00.000Z", state: "active" as const };

function status(over: Partial<DesktopStatusShape> = {}): DesktopStatusShape {
  return {
    available: true,
    enabled: false,
    experimentalWarning: "Experimental: lets Faraday start a separate virtual desktop.",
    running: false,
    grant: null,
    viewer: "view-only",
    display: null,
    warning: null,
    grantWarning: "Automated requests to Freebuff or DeepAI Code can earn strikes against the account.",
    defaultMinutes: 5,
    maxMinutes: 30,
    viewerNote: "The live picture is not switched on in this stage.",
    ...over,
  };
}

test("no desktop control in the daemon: nothing is shown", () => {
  assert.equal(desktopView(status({ available: false }), NOW).show, false);
  assert.equal(desktopView(null, NOW).show, false);
});

test("opt-in off: only the toggle row, off, with the plain warning and no banner or Stop", () => {
  const v = desktopView(status(), NOW);
  assert.equal(v.show, true);
  assert.equal(v.toggleOn, false);
  assert.equal(v.toggleLabel, "Let Faraday use a separate virtual desktop");
  assert.match(v.warning, /^Experimental/);
  assert.equal(v.showControls, false);
  assert.equal(v.banner, null);
  assert.equal(v.showStop, false);
  assert.equal(v.showStart, false);
});

test("opt-in on and stopped: start with a 5 minute grant, max 30, and the strike warning at the grant", () => {
  const v = desktopView(status({ enabled: true }), NOW);
  assert.equal(v.showControls, true);
  assert.equal(v.showStart, true);
  assert.equal(v.showStop, false);
  assert.equal(v.banner, null);
  assert.equal(v.countdown, null);
  assert.equal(v.defaultMinutes, 5);
  assert.equal(v.maxMinutes, 30);
  assert.match(v.grantWarning ?? "", /Freebuff or DeepAI Code/);
});

test("running with an active grant: banner, Stop, countdown, viewer words", () => {
  const v = desktopView(status({ enabled: true, running: true, grant: GRANT, display: ":99" }), NOW);
  assert.equal(v.banner, BANNER_TEXT);
  assert.equal(BANNER_TEXT, "Faraday is controlling a separate virtual desktop");
  assert.equal(v.showStop, true);
  assert.equal(v.showStart, false);
  assert.equal(v.countdown, "4:30 left");
  assert.equal(v.viewerLabel, "View only");
  assert.equal(v.takeoverLabel, "Take over");
  const taken = desktopView(status({ enabled: true, running: true, grant: GRANT, viewer: "takeover" }), NOW);
  assert.equal(taken.viewerLabel, "You have control");
  assert.equal(taken.takeoverLabel, "Back to view only");
});

test("no banner without an active grant, but Stop stays while anything runs", () => {
  const v = desktopView(status({ enabled: true, running: true, grant: { ...GRANT, state: "expired" } }), NOW);
  assert.equal(v.banner, null);
  assert.equal(v.countdown, null);
  assert.equal(v.showStop, true);
  const none = desktopView(status({ enabled: true, running: true, grant: null }), NOW);
  assert.equal(none.banner, null);
  assert.equal(none.showStop, true);
});

test("a target warning from the daemon is shown at the grant", () => {
  const v = desktopView(status({ enabled: true, running: true, grant: GRANT, warning: "strikes against the account" }), NOW);
  assert.equal(v.targetWarning, "strikes against the account");
});

test("formatCountdown: minutes and seconds, and time is up at zero", () => {
  assert.equal(formatCountdown(270_000), "4:30 left");
  assert.equal(formatCountdown(59_400), "0:59 left");
  assert.equal(formatCountdown(0), "Time is up");
  assert.equal(formatCountdown(-5), "Time is up");
});
