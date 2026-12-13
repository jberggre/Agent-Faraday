import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { buildCustomVars, contrastReport } from "../components/theme-builder.js";
import { renderSettingsModal } from "../components/settings-modal.js";
import { renderConnectionsHub } from "../views/connections-hub.js";

const read = (rel) => readFileSync(new URL(`../${rel}`, import.meta.url), "utf8");

test("custom light theme includes readable status tokens and checks surface contrast", () => {
  const lightVars = buildCustomVars({ primary: "#f5f7fb", secondary: "#0f4c81", tertiary: "#7a4d00" });
  assert.ok(lightVars["--fa-ok"]);
  assert.ok(lightVars["--fa-warn"]);
  assert.ok(lightVars["--fa-bad"]);
  assert.notEqual(lightVars["--fa-ok"], "#5be09d");

  const report = contrastReport({ primary: "#f5f7fb", secondary: "#99c4ff", tertiary: "#7a4d00" });
  const secondary = report.find((item) => item.id === "secondary");
  assert.ok(secondary && !secondary.ok);
});

test("tablists wire aria-controls and matching tabpanels", () => {
  const settings = renderSettingsModal({ settingsTab: "general" });
  assert.match(settings, /id="fa-settings-tab-general"[^>]*aria-controls="fa-settings-panel-general"/);
  assert.match(settings, /id="fa-settings-panel-general"[^>]*role="tabpanel"/);

  const hub = renderConnectionsHub({ connectionsTab: "assistants" });
  assert.match(hub, /id="fa-connections-tab-assistants"[^>]*aria-controls="fa-connections-panel-assistants"/);
  assert.match(hub, /id="fa-connections-panel-assistants"[^>]*role="tabpanel"/);
});

test("CSS fixes stacking order, token variables, and Node light-theme contrast", () => {
  const teamCss = read("styles/team.css");
  const modalsCss = read("styles/modals.css");
  const controlsCss = read("styles/controls.css");
  const nodeCss = read("live/node.css");
  const pairHtml = read("remote/pair.html");

  const backdropZ = Number(modalsCss.match(/\.fa-modal-backdrop\s*\{[^}]*z-index:\s*(\d+)/)?.[1] || 0);
  const panelZ = Number(teamCss.match(/\.fa-team-panel\s*\{[^}]*z-index:\s*(\d+)/)?.[1] || 0);
  assert.ok(backdropZ > panelZ, `modal backdrop (${backdropZ}) should stack above team panel (${panelZ})`);

  assert.doesNotMatch(controlsCss, /var\(--fa-mono\b/);
  assert.match(controlsCss, /var\(--fa-font-mono\b/);
  assert.doesNotMatch(modalsCss, /var\(--fa-radius\)/);
  assert.match(nodeCss, /\.node-text\s*\{[^}]*color:\s*#f1f7ff/s);
  assert.doesNotMatch(pairHtml, /user-scalable=no/);
});
