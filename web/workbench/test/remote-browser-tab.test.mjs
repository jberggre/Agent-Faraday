import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { renderRemoteControlPanel } from "../components/remote-panel.js";

test("Deploy remote panel includes an Open in browser tab link when gateway is running", () => {
  const html = renderRemoteControlPanel({
    running: true,
    url: "https://faraday.tail.ts.net:8790",
    tailscale: { available: true, ip: "100.80.1.2", magicdns: "faraday.tail.ts.net" },
    devices: [],
  });
  assert.match(html, /Open in browser tab/i);
  assert.match(html, /href="https:\/\/faraday\.tail\.ts\.net:8790\/app"/);
  assert.match(html, /target="_blank"/);
  assert.match(html, /rel="noopener noreferrer"/);
});

test("Phone remote client supports browser-tab persistence, unlock banner, and live stream events", () => {
  const remoteDir = path.resolve(import.meta.dirname, "../remote");
  const html = fs.readFileSync(path.join(remoteDir, "pair.html"), "utf8");
  const js = fs.readFileSync(path.join(remoteDir, "remote.js"), "utf8");

  // Browser tab navigation / unlock banner present in pair.html, with NO inline style= (strict CSP)
  assert.match(html, /id="rc-unlock-banner"/);
  assert.match(html, /id="rc-unlock-btn"/);
  assert.match(html, /id="rc-tabs"/);
  assert.doesNotMatch(html, /\bstyle=/i);

  // remote.js persists & restores paired session + replay counter, uses signed /sessions PoP, and handles live events
  assert.match(js, /loadSessionState|restoreSession/);
  assert.match(js, /\/whoami/);
  assert.match(js, /fetchSignedSessions/);
  assert.match(js, /sessions:\$\{deviceId\}/);
  assert.match(js, /run\.delta/);
  assert.match(js, /approval\.decided/);
  assert.match(js, /allow_dont_ask_again/);
  assert.match(js, /\/app/);
});
