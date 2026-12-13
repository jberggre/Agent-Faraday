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

test("Settings Team renders a summary card and redirects to the Dashboard Team Editor instead of duplicating the roster editor", () => {
  const html = renderSettingsModal({ settingsTab: "team", roster, models });

  assert.match(html, /Team Summary/);
  assert.match(html, /1 helper configured/);
  assert.match(html, /All roles ready/);
  assert.match(html, /data-action="dashboard-section" data-section="team"/);
  assert.match(html, /Open Team Editor/);
  assert.doesNotMatch(html, /data-roster-model/);
  assert.doesNotMatch(html, /<input[^>]*name="model"/);
  assert.doesNotMatch(html, /Review this change/);
});

test("Settings Team translates resting status to Paused rather than raw technical text", () => {
  const restingRoster = {
    ok: true,
    raw,
    agents: [{ name: "dispatcher", display_name: "Front Desk", kind: "model", model: "qwen3:8b", status: "resting" }],
    lint: [],
  };
  const html = renderSettingsModal({ settingsTab: "team", roster: restingRoster });

  assert.match(html, /Paused/);
  assert.doesNotMatch(html, /Resting/);
});

test("a team that has not loaded shows a calm summary and Open Team Editor plus refresh", () => {
  const html = renderSettingsModal({ settingsTab: "team" });

  assert.match(html, /Team details have not loaded yet/);
  assert.match(html, /data-action="dashboard-section" data-section="team"/);
  assert.match(html, /data-action="team-reload"/);
  assert.doesNotMatch(html, /data-roster-model/);
});

test("a reading error is shown with a retry instead of a blank panel", () => {
  const html = renderSettingsModal({ settingsTab: "team", rosterError: "Connection refused" });

  assert.match(html, /Connection refused/);
  assert.match(html, /data-action="team-reload"/);
  assert.match(html, /data-action="dashboard-section" data-section="team"/);
});
