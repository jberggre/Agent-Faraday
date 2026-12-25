// Jump-or-act palette: sessions are never commands, query filtering, and keyboard index movement.

import test from "node:test";
import assert from "node:assert/strict";
import { filterCommands, isPaletteKey, movePaletteIndex, paletteCommands } from "../apps/web/src/palette.ts";

const NAV = [
  { id: "today", label: "Today", hint: "Today", icon: "today" },
  { id: "work", label: "Work", hint: "Work", icon: "work" },
  { id: "connect", label: "Connect", hint: "Connect", icon: "connect" },
];

test("the palette lists pages and actions, keeps Open Work, and never lists sessions or runs", () => {
  const commands = paletteCommands(NAV);
  const ids = commands.map((c) => c.id);
  assert.ok(ids.includes("open-work"), "Open Work is kept");
  assert.ok(!ids.includes("go-work"), "the work page is reached through Open Work only");
  assert.ok(ids.includes("go-today") && ids.includes("go-connect"));
  for (const command of commands) {
    assert.doesNotMatch(command.id, /session|run/i);
    assert.doesNotMatch(command.label, /^Open session|Calc demo/);
  }
});

test("filterCommands matches every word across label and hint, ignoring case", () => {
  const commands = paletteCommands(NAV);
  assert.deepEqual(filterCommands(commands, "  ").length, commands.length);
  assert.deepEqual(filterCommands(commands, "SANDBOX").map((c) => c.id), ["sandbox"]);
  assert.deepEqual(filterCommands(commands, "go connect").map((c) => c.id), ["go-connect"]);
  assert.deepEqual(filterCommands(commands, "nothing like this"), []);
});

test("arrow keys wrap around the list", () => {
  assert.equal(movePaletteIndex(0, 5, "ArrowUp"), 4);
  assert.equal(movePaletteIndex(4, 5, "ArrowDown"), 0);
  assert.equal(movePaletteIndex(2, 5, "ArrowDown"), 3);
  assert.equal(movePaletteIndex(2, 5, "ArrowUp"), 1);
});

test("Home, End, PageUp and PageDown clamp to the list", () => {
  assert.equal(movePaletteIndex(3, 20, "Home"), 0);
  assert.equal(movePaletteIndex(3, 20, "End"), 19);
  assert.equal(movePaletteIndex(3, 20, "PageDown"), 11);
  assert.equal(movePaletteIndex(15, 20, "PageDown"), 19);
  assert.equal(movePaletteIndex(3, 20, "PageUp"), 0);
  assert.equal(movePaletteIndex(0, 0, "ArrowDown"), 0);
});

test("only navigation keys move the highlight", () => {
  assert.equal(isPaletteKey("ArrowDown"), true);
  assert.equal(isPaletteKey("Enter"), false);
  assert.equal(isPaletteKey("a"), false);
});
