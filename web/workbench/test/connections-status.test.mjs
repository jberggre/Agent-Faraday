import test from "node:test";
import assert from "node:assert/strict";

import { renderConnectionsHub } from "../views/connections-hub.js";

function card(html, id) {
  const start = html.indexOf(`data-assistant-id="${id}"`);
  assert.ok(start >= 0, `no card for ${id}`);
  return html.slice(start, html.indexOf("</article>", start));
}

const helpers = [
  { name: "copilot", state: "resting", reason: "out of quota, resting until Thu 00:27", installed: true },
  { name: "copilot-review", state: "resting", reason: "out of quota, resting until Thu 00:27", installed: true },
  { name: "opencode-zen", state: "ready", reason: "ready", installed: true },
  { name: "claude", state: "ready", reason: "ready", installed: true },
  { name: "qwen", state: "not_installed", reason: "qwen is not on PATH", installed: false },
  { name: "hermes", state: "needs_sign_in", reason: "needs sign-in (hermes)", installed: true },
  { name: "antigravity", state: "blocked", reason: "blocked: no model", installed: true },
];

test("each assistant card shows its helper's real state, not a guess", () => {
  const html = renderConnectionsHub({ setup: { steps: [], needs: [], helpers, local_models: 2 } });
  assert.equal(html.includes('data-assistant-id="gemini"'), false);
  assert.match(card(html, "copilot"), /Resting/);
  assert.match(card(html, "copilot"), /resting until Thu 00:27/);
  assert.match(card(html, "opencode"), />Ready</);
  assert.match(card(html, "claude"), />Ready</);
  assert.match(card(html, "qwen"), /Not installed/);
  assert.match(card(html, "hermes"), /Needs sign-in/);
  assert.match(card(html, "antigravity"), /Unavailable/);
  assert.match(card(html, "ollama"), />Ready</);
  assert.match(card(html, "ollama"), /2 local models/);
});

test("no card claims to be ready before Faraday has checked", () => {
  const html = renderConnectionsHub({ setup: null });
  assert.doesNotMatch(html, /Free ready|>Ready</);
  assert.match(card(html, "antigravity"), /Checking/);
});

test("a helper nobody configured is not set up, and Ollama off says so", () => {
  const html = renderConnectionsHub({ setup: { steps: [], needs: [], helpers: [], local_models: 0 } });
  assert.match(card(html, "opencode"), /Not set up/);
  assert.match(card(html, "ollama"), /Not running/);
});
