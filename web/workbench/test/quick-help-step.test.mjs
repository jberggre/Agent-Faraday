import test from "node:test";
import assert from "node:assert/strict";

import { applyRunEvent } from "../app-chat.js";
import { quickHelpLabel, friendlyStepLabel } from "../components/experience.js";

// --- quickHelpLabel unit tests ---

test("quickHelpLabel formats a successful gemini-alt search", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: true,
    provider: "gemini-alt",
    helperKind: "search",
    ms: 4200,
  });
  assert.equal(result, "Asked Gemini (search) · 4 s");
});

test("quickHelpLabel formats a successful copilot-review answer", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: true,
    provider: "copilot-review",
    helperKind: "answer",
    ms: 1500,
  });
  assert.equal(result, "Asked Copilot (answer) · 2 s");
});

test("quickHelpLabel formats a successful opencode-zen code request", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: true,
    provider: "opencode-zen",
    helperKind: "code",
    ms: 3200,
  });
  assert.equal(result, "Asked Opencode (code) · 3 s");
});

test("quickHelpLabel uses 'a helper' when provider is empty but ok is true", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: true,
    provider: "",
    helperKind: "search",
    ms: 500,
  });
  assert.equal(result, "Asked a helper (search) · 1 s");
});

test("quickHelpLabel returns no-answer text when ok is false", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: false,
    provider: "gemini-alt",
    helperKind: "search",
    ms: 10000,
  });
  assert.equal(result, "Asked an outside helper, no answer");
});

test("quickHelpLabel returns no-answer text when ok is missing", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    provider: "gemini-alt",
    helperKind: "search",
    ms: 1000,
  });
  assert.equal(result, "Asked an outside helper, no answer");
});

test("quickHelpLabel rounds down seconds correctly", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: true,
    provider: "gemini-alt",
    helperKind: "search",
    ms: 1499,
  });
  assert.equal(result, "Asked Gemini (search) · 1 s");
});

test("quickHelpLabel shows at least 1 second even for very small ms", () => {
  const result = quickHelpLabel({
    tool: "quick_help",
    ok: true,
    provider: "gemini-alt",
    helperKind: "search",
    ms: 0,
  });
  assert.equal(result, "Asked Gemini (search) · 1 s");
});

// --- Integration: run.tool event with quick_help data → rendered step label ---

test("a run.tool event for quick_help carries provider/kind/ms into the step", () => {
  let turns = applyRunEvent(
    [],
    { id: 1, kind: "run.started", run_id: "run-1", data: { prompt: "Test" } },
  );
  // Per spec: event.data.result = { ok, data: { provider, kind, duration_ms } }
  turns = applyRunEvent(
    turns,
    {
      id: 2,
      kind: "run.tool",
      run_id: "run-1",
      data: {
        tool: "quick_help",
        target: "ask:gemini-alt",
        result: {
          ok: true,
          data: {
            provider: "gemini-alt",
            kind: "search",
            duration_ms: 4200,
          },
        },
      },
    },
  );
  const step = turns[0].steps[0];
  assert.equal(step.tool, "quick_help");
  assert.equal(step.provider, "gemini-alt");
  assert.equal(step.helperKind, "search");
  assert.equal(step.ms, 4200);
});

test("a failed quick_help step renders the no-answer label", () => {
  let turns = applyRunEvent(
    [],
    { id: 1, kind: "run.started", run_id: "run-1", data: { prompt: "Test" } },
  );
  turns = applyRunEvent(
    turns,
    {
      id: 2,
      kind: "run.tool",
      run_id: "run-1",
      data: {
        tool: "quick_help",
        target: "ask:gemini-alt",
        result: {
          ok: false,
          data: {
            provider: "gemini-alt",
            kind: "search",
            duration_ms: 5000,
          },
        },
      },
    },
  );
  const step = turns[0].steps[0];
  assert.equal(step.ok, false);
  // friendlyStepLabel should return the no-answer text
  const label = friendlyStepLabel(step, true);
  assert.equal(label, "Asked an outside helper, no answer");
});

test("a successful quick_help step renders the provider label", () => {
  let turns = applyRunEvent(
    [],
    { id: 1, kind: "run.started", run_id: "run-1", data: { prompt: "Test" } },
  );
  turns = applyRunEvent(
    turns,
    {
      id: 2,
      kind: "run.tool",
      run_id: "run-1",
      data: {
        tool: "quick_help",
        target: "ask:gemini-alt",
        result: {
          ok: true,
          data: {
            provider: "gemini-alt",
            kind: "search",
            duration_ms: 4200,
          },
        },
      },
    },
  );
  const step = turns[0].steps[0];
  assert.equal(step.ok, true);
  const label = friendlyStepLabel(step, true);
  assert.equal(label, "Asked Gemini (search) · 4 s");
});
