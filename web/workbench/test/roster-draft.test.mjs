import assert from "node:assert/strict";
import test from "node:test";

import { draftWithAgentModels } from "../roster-draft.js";

const RAW = [
  "# Agent roster",
  "agents:",
  "  dispatcher:",
  "    kind: model",
  "    model: \"gemma4:12b\" # the resident model",
  "    tasks: [\"route_request\"]",
  "  builder:",
  "    model: \"qwen3.6:35b-a3b\"",
  "    tasks: []",
].join("\n");

const AGENTS = [
  { name: "dispatcher", model: "gemma4:12b" },
  { name: "builder", model: "qwen3.6:35b-a3b" },
];

test("rewrites only the chosen position and drops its stale comment", () => {
  const draft = draftWithAgentModels(RAW, AGENTS, [{ agent: "dispatcher", model: "qwen3:8b" }]);
  assert.match(draft, /^    model: qwen3:8b$/m);
  assert.match(draft, /^  builder:\n    model: "qwen3.6:35b-a3b"$/m);
  assert.doesNotMatch(draft, /resident model/);
});

test("returns null when nothing changed", () => {
  assert.equal(
    draftWithAgentModels(RAW, AGENTS, [{ agent: "dispatcher", model: "gemma4:12b" }]),
    null,
  );
});

test("quotes a model id that is not a bare YAML scalar", () => {
  const draft = draftWithAgentModels(RAW, AGENTS, [
    { agent: "builder", model: "model with a space" },
  ]);
  assert.match(draft, /^    model: "model with a space"$/m);
});

test("ignores a position that is not in the list", () => {
  assert.equal(
    draftWithAgentModels(RAW, AGENTS, [{ agent: "vision", model: "gemma4:26b-a4b" }]),
    null,
  );
});
