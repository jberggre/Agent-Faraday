import assert from "node:assert/strict";
import test from "node:test";

import { renderSettingsModal } from "../components/settings-modal.js";

const raw = [
  "version: \"1.0\"",
  "agents:",
  "  dispatcher:",
  "    display_name: \"Front Desk\"",
  "    model: qwen3:8b",
  "    mandate: Routes work to one position.",
].join("\n");

const roster = {
  ok: true,
  raw,
  agents: [
    {
      name: "dispatcher",
      display_name: "Front Desk",
      kind: "model",
      model: "qwen3:8b",
      status: "resident",
      mandate: "Routes work to one position.",
      tasks: [{ id: "route", trigger: "a message arrives", tools: [], done_when: "one task id" }],
      skills: ["route-request"],
    },
  ],
  lint: [],
};

const models = [
  {
    id: "ollama",
    label: "This computer",
    available: true,
    models: [
      { id: "qwen3:8b", model: "qwen3:8b", label: "Qwen 3 8B", provider: "ollama", available: true },
      { id: "deepseek-r1:14b", model: "deepseek-r1:14b", label: "DeepSeek R1 14B", provider: "ollama", available: true },
    ],
  },
  {
    id: "anthropic",
    label: "Claude",
    available: false,
    models: [{ id: "claude-sonnet-4", label: "Claude Sonnet 4", provider: "anthropic", available: false, reason: "no key" }],
  },
];

test("the team tab lists positions with a model dropdown, not a text box", () => {
  const html = renderSettingsModal({ settingsTab: "team", roster, models });

  assert.match(html, /Front Desk/);
  assert.match(html, /data-roster-model data-agent="dispatcher"/);
  assert.match(html, /Qwen 3 8B/);
  assert.match(html, /DeepSeek R1 14B/);
  assert.doesNotMatch(html, /<input[^>]*name="model"/);
  assert.match(html, /<option value="qwen3:8b" selected>/);
});

test("an unavailable model is offered disabled with its reason", () => {
  const html = renderSettingsModal({ settingsTab: "team", roster, models });

  assert.match(html, /Claude Sonnet 4 — no key/);
  assert.match(html, /<option[^>]*disabled>Claude Sonnet 4/);
});

test("a reviewed change shows the diff and asks before applying", () => {
  const html = renderSettingsModal({
    settingsTab: "team",
    roster,
    models,
    rosterPreview: {
      preview_id: "p1",
      confirm: "APPLY ROSTER",
      diff: "-    model: qwen3:8b\n+    model: deepseek-r1:14b",
      changes: { added: [], removed: [], changed: ["dispatcher"] },
      warnings: [],
    },
  });

  assert.match(html, /Review this change/);
  assert.match(html, /nothing is saved yet/);
  assert.match(html, /changed<\/strong> dispatcher/);
  assert.match(html, /\+    model: deepseek-r1:14b/);
  assert.match(html, /data-action="team-apply"/);
  assert.match(html, /data-action="team-discard"/);
});

test("a team that has not loaded offers a plain read action", () => {
  const html = renderSettingsModal({ settingsTab: "team" });

  assert.match(html, /Read the team list/);
  assert.match(html, /data-action="team-reload"/);
  assert.doesNotMatch(html, /data-roster-model/);
});

test("a reading error is shown with a retry instead of a blank panel", () => {
  const html = renderSettingsModal({ settingsTab: "team", rosterError: "Connection refused" });

  assert.match(html, /Connection refused/);
  assert.match(html, /data-action="team-reload"/);
});
