// Terminal view line editing: insert, delete, cursor, history, output and key mapping.

import test from "node:test";
import assert from "node:assert/strict";
import {
  EMPTY_LINE,
  cursorBackSequence,
  cursorEnd,
  cursorHome,
  deleteAfter,
  deleteBefore,
  exitNote,
  historyDown,
  historyUp,
  insertText,
  killBefore,
  moveCursor,
  normalizeOutput,
  parseKey,
  pushHistory,
  redrawLine,
  sanitizeInput,
  promptFor,
} from "../apps/web/src/panel/terminalLine.ts";

test("typing inserts at the cursor and backspace removes the character before it", () => {
  let line = insertText(EMPTY_LINE, "echo");
  line = insertText(line, " hi");
  assert.deepEqual(line, { buffer: "echo hi", cursor: 7 });
  line = moveCursor(line, -3);
  line = insertText(line, "X");
  assert.deepEqual(line, { buffer: "echoX hi", cursor: 5 });
  assert.deepEqual(deleteBefore(line), { buffer: "echo hi", cursor: 4 });
  assert.equal(deleteBefore(EMPTY_LINE), EMPTY_LINE);
  assert.deepEqual(deleteAfter({ buffer: "abc", cursor: 1 }), { buffer: "ac", cursor: 1 });
});

test("cursor moves stay inside the line; home, end and Ctrl+U work", () => {
  const line = { buffer: "ls -la", cursor: 3 };
  assert.equal(moveCursor(line, -10).cursor, 0);
  assert.equal(moveCursor(line, 10).cursor, 6);
  assert.equal(cursorHome(line).cursor, 0);
  assert.equal(cursorEnd(line).cursor, 6);
  assert.deepEqual(killBefore(line), { buffer: "-la", cursor: 0 });
});

test("pasted text keeps printable characters and drops line breaks", () => {
  assert.equal(sanitizeInput("ls\r\n-la\u0007"), "ls-la");
  assert.equal(insertText(EMPTY_LINE, "a\nb").buffer, "ab");
  assert.equal(sanitizeInput("a\tb"), "a  b");
});

test("the redraw sequence puts the cursor back where the line says", () => {
  assert.equal(cursorBackSequence({ buffer: "abcd", cursor: 4 }), "");
  assert.equal(cursorBackSequence({ buffer: "abcd", cursor: 1 }), "\x1b[3D");
  const redraw = redrawLine("P ", { buffer: "abcd", cursor: 1 });
  assert.ok(redraw.startsWith("\r\x1b[2KP "));
  assert.ok(redraw.endsWith("abcd\x1b[3D"));
  assert.match(promptFor("demo"), /demo.*\$ $/);
});

test("history walks back and forward and returns to the draft past the newest command", () => {
  const history = ["ls", "pwd", "cat a"];
  assert.equal(historyUp(history, null), 2);
  assert.equal(historyUp(history, 2), 1);
  assert.equal(historyUp(history, 0), 0);
  assert.equal(historyUp([], null), null);
  assert.equal(historyDown(history, 1), 2);
  assert.equal(historyDown(history, 2), null);
  assert.equal(historyDown(history, null), null);
  assert.deepEqual(pushHistory(["ls", "pwd"], "ls"), ["pwd", "ls"]);
  assert.equal(pushHistory(Array.from({ length: 100 }, (_, i) => `c${i}`), "new").length, 100);
});

test("output gets carriage returns; exit codes show only when non-zero or timed out", () => {
  assert.equal(normalizeOutput("a\nb"), "a\r\nb\r\n");
  assert.equal(normalizeOutput("x\r\n"), "x\r\n");
  assert.equal(normalizeOutput(""), "");
  assert.equal(exitNote(0, false), null);
  assert.match(exitNote(1, false) ?? "", /\[exit 1\]/);
  assert.match(exitNote(null, false) ?? "", /\[exit null\]/);
  assert.match(exitNote(null, true) ?? "", /\[timed out\]/);
});

test("raw input maps to editing keys; unknown escape sequences are ignored", () => {
  assert.deepEqual(parseKey("\r"), { kind: "enter" });
  assert.deepEqual(parseKey("\x7f"), { kind: "backspace" });
  assert.deepEqual(parseKey("\x1b[A"), { kind: "up" });
  assert.deepEqual(parseKey("\x1bOB"), { kind: "down" });
  assert.deepEqual(parseKey("\x03"), { kind: "ctrl-c" });
  assert.deepEqual(parseKey("\x0c"), { kind: "ctrl-l" });
  assert.deepEqual(parseKey("\x1b[15~"), { kind: "ignore" });
  assert.deepEqual(parseKey("é"), { kind: "text", text: "é" });
  assert.deepEqual(parseKey("\x01"), { kind: "home" });
});
