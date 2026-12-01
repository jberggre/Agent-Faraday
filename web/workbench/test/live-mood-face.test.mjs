import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  MOOD_NAMES,
  PRIORITY,
  STALE_MS,
  TRANSIENT_MS,
  MoodBoard,
  caption,
  expressionForEvent,
  isDelegating,
  moodForEvent,
} from "../live/mood.js";
import { PHASE_FOR_MOOD } from "../live/nebula-face.js";

const eyeMood = readFileSync(new URL("../../../faraday_ops/eye_mood.py", import.meta.url), "utf8");

test("the browser mood board keeps the Python eye's names, priority, and timeouts", () => {
  const priority = [...eyeMood.matchAll(/^\s+"([a-z_]+)",?\s*$/gm)].map((match) => match[1]);
  const staleSeconds = Number(eyeMood.match(/STALE_S\s*=\s*([\d.]+)/)?.[1]);
  const transient = Object.fromEntries(
    [...eyeMood.matchAll(/"([a-z_]+)":\s*([\d.]+)/g)].map((match) => [match[1], Number(match[2]) * 1000]),
  );
  const names = Object.keys(PHASE_FOR_MOOD);

  assert.deepEqual(PRIORITY, priority);
  assert.deepEqual(MOOD_NAMES, priority);
  assert.equal(STALE_MS, staleSeconds * 1000);
  assert.deepEqual(TRANSIENT_MS, Object.fromEntries(Object.entries(transient).filter(([name]) => ["pleased", "concerned"].includes(name))));
  assert.deepEqual(names.sort(), [...priority].sort());
});

test("run events map to their live moods and safe captions", () => {
  assert.equal(moodForEvent({ kind: "run.started" }), "thinking");
  assert.equal(moodForEvent({ kind: "run.delta" }), "speaking");
  assert.equal(moodForEvent({ kind: "run.tool", data: { tool: "fs_read", target: "price-page.html" } }), "working");
  assert.equal(moodForEvent({ kind: "run.approval", data: { status: "pending" } }), "listening");
  assert.equal(moodForEvent({ kind: "run.done" }), "pleased");
  assert.equal(moodForEvent({ kind: "run.failed" }), "concerned");
  assert.equal(moodForEvent({ kind: "run.cancelled" }), "idle");
  assert.match(caption({ kind: "run.tool", data: { tool: "fs_read", target: "price-page.html" } }), /Reading price-page\.html/);
  assert.match(caption({ kind: "run.approval", data: { status: "pending" } }), /Waiting for your answer/);
  assert.doesNotMatch(caption({ kind: "run.delta", data: { text: "private raw answer" } }), /private raw answer/);
});

test("mood sources expire and transient moods fall back to idle", () => {
  let now = 0;
  const board = new MoodBoard(() => now);
  board.report("run", "pleased");
  assert.equal(board.current(), "pleased");
  now = TRANSIENT_MS.pleased + 1;
  assert.equal(board.current(), "idle");
  board.report("old", "thinking", 0);
  now = STALE_MS + 2;
  assert.equal(board.current(), "idle");
  assert.deepEqual(board.sources(), {});
});

test("only a handover counts as delegating, and only until it ends", () => {
  assert.equal(isDelegating({ kind: "run.handoff", data: { state: "started" } }), true);
  assert.equal(isDelegating({ kind: "run.handoff", data: { state: "done" } }), false);
  assert.equal(isDelegating({ kind: "run.tool", data: { tool: "delegate" } }), null);
  assert.equal(isDelegating({ kind: "run.failed" }), false);
  assert.equal(isDelegating(undefined), null);
});

test("feelings come from real events only", () => {
  const of = (kind, data) => expressionForEvent({ kind, data });
  assert.equal(of("run.tool", { tool: "web_search" }), "wonder");
  assert.equal(of("run.tool", { tool: "fs_write" }), "");
  assert.equal(of("run.approval", { status: "approved" }), "affection");
  assert.equal(of("run.approval", { status: "answered" }), "affection");
  assert.equal(of("run.approval", { status: "denied" }), "melancholy");
  assert.equal(of("run.approval", { status: "pending" }), "");
  assert.equal(expressionForEvent(undefined), "");
});
