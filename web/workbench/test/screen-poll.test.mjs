import test from "node:test";
import assert from "node:assert/strict";

import { ApiError } from "../api.js";
import {
  SCREEN_POLL_MS,
  isCaptureRefusal,
  retryDelay,
  transportMessage,
} from "../screen-poll.js";
import { renderScreen } from "../views/screen.js";

test("a missing grant is a refusal, not a transport problem", () => {
  assert.equal(isCaptureRefusal(new ApiError("no desktop grant: ask the owner", 403, "no_grant")), true);
  assert.equal(isCaptureRefusal({ status: 403 }), true);
  assert.equal(isCaptureRefusal({ status: 200, code: "no_grant" }), true);
});

test("a restarting control service is not a refusal", () => {
  assert.equal(
    isCaptureRefusal(new ApiError("the control service is not answering (ConnectionRefusedError)", 502)),
    false
  );
  assert.equal(isCaptureRefusal(new ApiError("The request timed out.", 0, "timeout")), false);
  assert.equal(isCaptureRefusal(new ApiError("The control service could not be reached.", 0, "network")), false);
  assert.equal(isCaptureRefusal(new ApiError("Request failed (500)", 500)), false);
  assert.equal(isCaptureRefusal(null), false);
});

test("the retry ladder backs off and then holds", () => {
  assert.equal(SCREEN_POLL_MS, 3000);
  assert.deepEqual([0, 1, 2, 3, 4, 5, 99].map(retryDelay), [1000, 2000, 4000, 8000, 15000, 15000, 15000]);
  assert.equal(retryDelay(-3), 1000);
  assert.equal(retryDelay("2"), 4000);
  assert.equal(retryDelay(undefined), 1000);
});

test("the transport message is the server's own sentence", () => {
  assert.match(
    transportMessage(new ApiError("the control service is not answering (ConnectionRefusedError)", 502)),
    /not answering/
  );
  assert.match(transportMessage(null), /did not answer/);
});

const status = {
  ok: true,
  enabled: true,
  grant: {
    id: "dg-1",
    reason: "watch Faraday work",
    issued_at: "2026-11-25T00:00:00+00:00",
    expires_at: "2026-11-25T00:03:00+00:00",
    remaining_s: 130,
    actions: 4,
    scopes: [],
    windows: [],
  },
  recent_grants: [],
  capabilities: { session: "x11", xlib: true, xtest: true, scrot: "/usr/bin/scrot", locked: false },
};

test("an unreachable control service keeps the grant on screen and says it retries", () => {
  const html = renderScreen({
    status,
    frame: { image: "iVBORw0KGgo=", bytes: 2048, size: [1920, 402], captured_at: "2026-11-25T00:00:10+00:00" },
    watching: true,
    transport: "the control service is not answering (ConnectionRefusedError)",
    retries: 2,
  });
  assert.match(html, /Grant active · 2 min left/);
  assert.match(html, /Temporarily unreachable/);
  assert.match(html, /not answering/);
  assert.match(html, /without pressing Start|without you/);
  assert.match(html, /data-action="screen-stop"/);
  assert.doesNotMatch(html, /No grant — capture is refused/);
});

test("a refusal shows the no-grant banner and no retry wording", () => {
  const html = renderScreen({ status: { ...status, grant: null }, watching: false });
  assert.match(html, /No grant — capture is refused/);
  assert.doesNotMatch(html, /Temporarily unreachable/);
  assert.match(html, /data-action="screen-start" disabled/);
});
