import test from "node:test";
import assert from "node:assert/strict";
import { renderRemoteControlPanel } from "../components/remote-panel.js";

test("renderRemoteControlPanel shows Tailscale-only off state and Open action", () => {
  const html = renderRemoteControlPanel({
    running: false,
    tailscale: { available: true, ip: "100.80.1.2", magicdns: "faraday.tail.ts.net" },
    devices: [],
  });
  assert.match(html, /Pair a phone/i);
  assert.match(html, /Tailscale only/i);
  assert.match(html, /data-action="remote-open"/);
  assert.match(html, /faraday\.tail\.ts\.net/);
});

test("renderRemoteControlPanel renders QR, 6-digit confirm, and paired device revoke controls when open", () => {
  const html = renderRemoteControlPanel({
    running: true,
    url: "https://faraday.tail.ts.net:8790",
    tailscale: { available: true, ip: "100.80.1.2", magicdns: "faraday.tail.ts.net" },
    qr: {
      qr_svg: "<svg><rect/></svg>",
      qr_url: "https://faraday.tail.ts.net:8790/pair#t=demo",
      expires_at: "2026-12-04T16:05:00+00:00",
    },
    pending_attempt: {
      attempt_id: "att-1",
      device_name: "owner-phone",
      confirm_digits: "482910",
    },
    devices: [
      {
        device_id: "phone-1",
        device_name: "owner-phone",
        created_at: "2026-12-04T16:00:00+00:00",
        last_seen: "2026-12-04T16:02:00+00:00",
        last_address: "100.80.1.9",
        revoked: false,
      },
    ],
  });
  assert.match(html, /data-action="remote-close"/);
  assert.match(html, /data-action="remote-pair-qr"/);
  assert.match(html, /data-action="remote-pair-confirm"/);
  assert.match(html, /482910/);
  assert.match(html, /data-action="remote-revoke"/);
  assert.match(html, /data-action="remote-revoke-all"/);
  assert.match(html, /owner-phone/);
  // SVG MUST be rendered safely inside an <img> data URI, never injected raw!
  assert.match(html, /<img src="data:image\/svg\+xml;charset=utf-8,/);
  assert.doesNotMatch(html, /<div><svg>/);
});
