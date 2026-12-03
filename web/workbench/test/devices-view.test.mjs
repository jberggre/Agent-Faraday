import assert from "node:assert/strict";
import test from "node:test";

import { renderDevicesPanel } from "../views/devices.js";
import { renderShell } from "../app-shell.js";

const projects = [{ path: "/work/site", name: "site" }];
const hub = { running: true, url: "http://192.0.2.20:8788", started_here: true, problem: "" };

test("a closed hub explains what a device can and cannot do", () => {
  const html = renderDevicesPanel({ projects });

  assert.match(html, /No devices connected yet/);
  assert.match(html, /cannot read this computer or run programs/);
  assert.match(html, /data-action="devices-start" data-scope="network"/);
  assert.match(html, /data-action="devices-start" data-scope="local"/);
  assert.doesNotMatch(html, /data-device-name/);
});

test("a running hub offers a named join code and the exact commands", () => {
  const html = renderDevicesPanel({
    projects,
    devices: { hub, devices: [] },
    deviceJoin: {
      name: "mac",
      token: "join-code-123",
      warning: "",
      steps: [
        { title: "Install Faraday on that device", detail: "Same install.", command: "" },
        {
          title: "Join this computer",
          detail: "Run this there.",
          command: "faraday node join --hub http://192.0.2.20:8788 --name mac",
        },
      ],
    },
  });

  assert.match(html, /Open for devices/);
  assert.match(html, /http:\/\/192\.0\.2\.20:8788/);
  assert.match(html, /join-code-123/);
  assert.match(html, /faraday node join --hub http:\/\/192\.0\.2\.20:8788 --name mac/);
  assert.match(html, /data-action="copy-code"/);
  assert.match(html, /data-device-name/);
});

test("device cards show online state, honest planned work, and sites", () => {
  const html = renderDevicesPanel({
    projects,
    devices: {
      hub,
      devices: [
        {
          id: "mac",
          name: "mac",
          label: "Mac",
          online: true,
          platform: "Darwin arm64",
          last_seen_ago: "just now",
          can: [{ id: "host-sites", label: "Hosts websites" }],
          planned: [{ id: "run-helpers", label: "Runs helpers", planned: true }],
        },
        {
          id: "old",
          name: "old",
          label: "Old",
          online: false,
          platform: "Linux x86_64",
          last_seen_ago: "2 h ago",
          can: [],
          planned: [],
        },
      ],
    },
    deviceSites: {
      mac: {
        device: "mac",
        sites: [{ site: "portfolio", url: "http://192.0.2.20:8801/", files: 3, running: true }],
      },
    },
  });

  assert.match(html, /Mac/);
  assert.match(html, /Online/);
  assert.match(html, /Offline/);
  assert.match(html, /Hosts websites/);
  assert.match(html, /Runs helpers · planned/);
  assert.match(html, /portfolio/);
  assert.match(html, /data-action="devices-stop-site" data-device="mac" data-site="portfolio"/);
  assert.match(html, /data-action="devices-ping" data-device="mac"/);
  assert.match(html, /data-action="devices-publish"/);
  assert.match(html, /<option value="\/work\/site">site<\/option>/);
});

test("Devices live in the Dashboard's Deploy section, not in Connections", () => {
  const deploy = renderShell({ route: { tab: "dashboard", project: "", section: "deploy" }, projects });
  assert.match(deploy, /Use another computer/);
  assert.match(deploy, /class="fa-devices"/);

  const connections = renderShell({ route: { tab: "connections", project: "" }, connectionsTab: "devices", projects });
  assert.doesNotMatch(connections, /data-connections-tab="devices"/);
  assert.doesNotMatch(connections, /class="fa-devices"/);
});
