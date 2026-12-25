// The line under a running task says what is happening, also while the model is silent.
import test from "node:test";
import assert from "node:assert/strict";
import type { FaradayEvent } from "@faraday/protocol";
import { activityText } from "../apps/web/src/runActivity.ts";

const event = (type: string, data: Record<string, unknown>, runId = "r") => ({ seq: 1, id: "e", sessionId: "s", runId, type, at: 100, data }) as unknown as FaradayEvent;

test("reading, then writing, with the seconds", () => {
  const reading = [event("note", { kind: "model", tokens: 27000, seconds: 82 })];
  assert.equal(activityText(reading, "r", 135.4), "Reading what it needs (27,000 tokens) · 35 of about 82 s");
  assert.equal(activityText(reading, "r", 190), "Working out and writing the next step · 90 s");
  assert.match(activityText([event("note", { kind: "model", tokens: 3000 })], "r", 110), /^Reading 3,000 tokens and .* · 10 s$/);
  assert.equal(activityText([...reading, event("assistant.delta", { text: "x" })], "r", 190), "Writing…");
});

test("notes are named as such once they are being written", () => {
  assert.equal(activityText([event("note", { kind: "model", tokens: 200, seconds: 1, notes: true })], "r", 112), "Writing down what it learned so far · 12 s");
});

test("a running tool is named, and another run's events do not count", () => {
  const events = [event("tool.started", { name: "run_command" }), event("assistant.delta", {}, "other")];
  assert.equal(activityText(events, "r", 107), "Running a command · 7 s");
  assert.equal(activityText([], "r", 107), "Starting…");
});
