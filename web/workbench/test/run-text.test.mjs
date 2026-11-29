import test from "node:test";
import assert from "node:assert/strict";

import { friendlyFailure, liveText, mergeDeltas } from "../components/run-text.js";

test("mergeDeltas combines adjacent chunks and starts a segment after tools or approvals", () => {
  const events = [
    { kind: "run.started" },
    { kind: "run.delta", data: { text: "First " } },
    { kind: "run.retry" },
    { kind: "run.delta", data: { text: "answer" } },
    { kind: "run.tool" },
    { kind: "run.delta", data: { text: "Second" } },
    { kind: "run.approval" },
    { kind: "run.delta", data: { text: "Third" } },
    { kind: "run.done", data: { text: "ignored" } },
  ];

  assert.deepEqual(mergeDeltas(events), ["First answer", "Second", "Third"]);
  assert.equal(liveText(events), "Third");
  assert.equal(liveText([{ kind: "run.delta", data: { text: "Before" } }, { kind: "run.tool" }]), "");
});

test("mergeDeltas and liveText handle empty and missing event data", () => {
  assert.deepEqual(mergeDeltas([]), []);
  assert.equal(liveText([]), "");
  assert.deepEqual(mergeDeltas([{ kind: "run.delta" }, { kind: "run.delta", data: { text: "x" } }]), ["x"]);
});

test("friendlyFailure maps known run outcomes to plain language", () => {
  const cases = [
    ["model returned no text or tool call", "The model stopped without giving an answer."],
    ["step budget spent (12)", "It used all 12 steps before finishing."],
    ["runtime budget spent (90 seconds)", "It ran out of time before finishing."],
    ["tool_loop detected", "It got stuck repeating the same action."],
    ["policy_refused: unsafe", "A safety rule refused what it tried."],
    ["Run refused: workspace is busy", "Run refused: workspace is busy."],
    ["network unavailable", "Network unavailable."],
    ["", "It stopped without a reason being recorded."],
  ];

  for (const [reason, expected] of cases) {
    assert.equal(friendlyFailure(reason, 12), expected, reason || "empty reason");
  }
});

