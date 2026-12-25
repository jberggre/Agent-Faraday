import test from "node:test";
import assert from "node:assert/strict";
import { OutputBuffer, WindowAttention, stripTerminal } from "../packages/kernel/src/wrappedOutput.ts";

test("stripTerminal removes colours, OSC titles, bracketed-paste modes and carriage returns", () => {
  const raw = "\x1b]0;owner@host: ~\x07\x1b[?2004h\x1b[01;32mowner@host\x1b[00m:~$ \x1b[?2004l\r\nhi\r\n";
  assert.equal(stripTerminal(raw), "owner@host:~$ \nhi\n");
});

test("stripTerminal drops lone carriage returns and stray control bytes", () => {
  assert.equal(stripTerminal("abc\rdef\x07\x08\n"), "abcdef\n");
});

test("OutputBuffer holds an escape sequence split across chunks until it completes", () => {
  const buffer = new OutputBuffer();
  buffer.append("\x1b[3");
  buffer.append("1mred\x1b[0m\n");
  assert.equal(buffer.read(0).text, "red\n");
});

test("OutputBuffer gives absolute offsets that survive trimming", () => {
  const buffer = new OutputBuffer(10);
  buffer.append("0123456789");
  const first = buffer.read(0);
  assert.equal(first.next, 10);
  buffer.append("abcdef");
  const next = buffer.read(first.next);
  assert.equal(next.text, "abcdef");
  assert.equal(next.next, 16);
  assert.equal(next.truncated, false);
  const old = buffer.read(2);
  assert.equal(old.truncated, true);
  assert.equal(old.text, "6789abcdef");
  assert.equal(old.next, 16);
});

test("WindowAttention ignores the shell prompt until the owner has typed", () => {
  const watch = new WindowAttention();
  watch.observe("owner@host:~$ ", 1_000);
  assert.equal(watch.check(1_100).attention, null);
  watch.ownerTyped();
  watch.observe("owner@host:~$ ", 2_000);
  const attention = watch.check(2_100).attention;
  assert.equal(attention?.reason, "done");
  assert.match(attention?.message ?? "", /finished/i);
});

test("WindowAttention flags a login prompt and clears when the owner types", () => {
  const watch = new WindowAttention();
  watch.ownerTyped();
  watch.observe("Please log in to continue\n", 0);
  assert.equal(watch.check(10).attention?.reason, "login");
  watch.ownerTyped();
  assert.equal(watch.check(20).attention, null);
});

test("WindowAttention fires idle once per quiet period after the owner typed", () => {
  const watch = new WindowAttention();
  watch.ownerTyped();
  watch.observe("working on it\n", 0);
  assert.equal(watch.check(1_000).attention, null);
  const idle = watch.check(31_000).attention;
  assert.equal(idle?.reason, "idle");
  assert.match(idle?.message ?? "", /30 seconds/);
  watch.observe("more\n", 40_000);
  assert.equal(watch.check(41_000).attention, null);
  assert.equal(watch.check(80_000).attention?.reason, "idle");
});
