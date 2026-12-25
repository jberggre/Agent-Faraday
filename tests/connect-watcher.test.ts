import test from "node:test";
import assert from "node:assert/strict";
import { createWatcher } from "../packages/kernel/src/connect/watcher.ts";

// A fake clock: now() returns the value last set with set().
function clock(start = 0) {
  let t = start;
  return {
    now: () => t,
    set: (value: number) => {
      t = value;
    },
  };
}

test("an ANSI-only chunk is not attention and adds no lines", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.equal(w.push("\x1b[0m\x1b[2K"), null);
  assert.deepEqual(w.lines(), []);
});

test("ANSI codes around a pattern are stripped before matching and from the excerpt", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  const event = w.push("\x1b[33mDo you trust this folder?\x1b[0m");
  assert.deepEqual(event, { reason: "confirm", at: 0, excerpt: "Do you trust this folder?" });
});

test("a pattern split across two chunks is detected from the rolling buffer, and only once", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.equal(w.push("Do you tr"), null);
  c.set(10);
  assert.deepEqual(w.push("ust this folder? (y/n)"), {
    reason: "confirm",
    at: 10,
    excerpt: "Do you trust this folder? (y/n)",
  });
  // The same text must not match a second time, even after the cooldown has passed.
  c.set(20);
  assert.equal(w.push("ok\n"), null);
  c.set(20000);
  assert.equal(w.push("more output\n"), null);
});

test("CRLF line endings are split into plain lines without the \\r", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.equal(w.push("first\r\nsecond\r\n"), null);
  assert.deepEqual(w.lines(), ["first", "second"]);
});

test("a pattern arriving after a CRLF chunk is still detected", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.equal(w.push("working\r\n"), null);
  assert.deepEqual(w.push("error:\r\n"), { reason: "error", at: 0, excerpt: "working\nerror:" });
});

test("the same reason is suppressed before cooldownMs and reported exactly at cooldownMs (default 5000)", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.deepEqual(w.push("Please log in\n"), { reason: "login", at: 0, excerpt: "Please log in" });
  c.set(4999);
  assert.equal(w.push("Please log in again\n"), null);
  c.set(5000);
  assert.deepEqual(w.push("Please log in\n"), {
    reason: "login",
    at: 5000,
    excerpt: "Please log in\nPlease log in again\nPlease log in",
  });
});

test("a suppressed repeat does not restart the cooldown", () => {
  const c = clock();
  const w = createWatcher({ now: c.now, cooldownMs: 1000 });
  assert.notEqual(w.push("Please log in"), null); // reported at 0
  c.set(600);
  assert.equal(w.push("Please log in"), null); // suppressed, timer stays at 0
  c.set(1000);
  assert.notEqual(w.push("Please log in"), null); // reported: 1000 - 0 >= 1000
});

test("a different reason is reported immediately inside the cooldown", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.equal(w.push("Please log in\n")?.reason, "login");
  c.set(1);
  assert.deepEqual(w.push("error: boom"), { reason: "error", at: 1, excerpt: "Please log in\nerror: boom" });
});

test("the buffer keeps only the last maxBuffer characters", () => {
  const c = clock();
  const w = createWatcher({ now: c.now, maxBuffer: 10 });
  assert.equal(w.push("abcdefghijklmnop"), null);
  assert.deepEqual(w.lines(), ["ghijklmnop"]);
});

test("lines() returns the last n non-empty lines, whitespace-only lines are dropped", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  w.push("a\nb\n\nc\n  \nd");
  assert.deepEqual(w.lines(), ["a", "b", "c", "d"]);
  assert.deepEqual(w.lines(2), ["c", "d"]);
});

test("the excerpt is the last 3 non-empty lines", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  const event = w.push("line1\nline2\n\nline3\nline4 (y/n)");
  assert.deepEqual(event, { reason: "confirm", at: 0, excerpt: "line2\nline3\nline4 (y/n)" });
});

test("tick() never fires before the first push", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  c.set(100000);
  assert.equal(w.tick(), null);
});

test("tick() fires idle once after idleMs of silence (default 30000), then not again until a new push", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  c.set(1000);
  assert.equal(w.push("building\n"), null);
  c.set(30999);
  assert.equal(w.tick(), null);
  c.set(31000);
  assert.deepEqual(w.tick(), { reason: "idle", at: 31000, excerpt: "building" });
  c.set(31001);
  assert.equal(w.tick(), null);
  c.set(90000);
  assert.equal(w.tick(), null);
  // A new push re-arms idle.
  c.set(90000);
  assert.equal(w.push("more\n"), null);
  c.set(119999);
  assert.equal(w.tick(), null);
  c.set(120000);
  assert.deepEqual(w.tick(), { reason: "idle", at: 120000, excerpt: "building\nmore" });
});

test("a custom idleMs is used", () => {
  const c = clock();
  const w = createWatcher({ now: c.now, idleMs: 100 });
  w.push("hi\n");
  c.set(99);
  assert.equal(w.tick(), null);
  c.set(100);
  assert.equal(w.tick()?.reason, "idle");
});

test("an ANSI-only push still counts as activity for idle", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  w.push("x\n");
  c.set(20000);
  w.push("\x1b[0m");
  c.set(40000);
  assert.equal(w.tick(), null); // measured from 20000, only 20000 ms of silence
  c.set(50000);
  assert.equal(w.tick()?.reason, "idle");
});

test("reset() clears the buffer, the cooldown and the idle state", () => {
  const c = clock();
  const w = createWatcher({ now: c.now });
  assert.equal(w.push("Please log in")?.reason, "login");
  w.push("a\n");
  w.reset();
  assert.deepEqual(w.lines(), []);
  c.set(1);
  // Cooldown was cleared, so the same reason is reported again right away.
  assert.equal(w.push("Please log in")?.reason, "login");
  w.reset();
  c.set(100000);
  // Idle state was cleared, and no push has happened since reset, so tick() stays silent.
  assert.equal(w.tick(), null);
});
