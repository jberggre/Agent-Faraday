import test from "node:test";
import assert from "node:assert/strict";
import { nextPeekAt, peekEndsAt, peekIsDue, peekSideAt, PEEK_HOLD_MS } from "../apps/web/src/companionPeek.ts";
import { PERCH_MENU, parsePerch, perchAnchorOf } from "../apps/web/src/companionPerch.ts";

test("the next peek comes 20 to 40 seconds later, from the injected random source", () => {
  assert.equal(nextPeekAt(1000, () => 0), 21000);
  assert.equal(nextPeekAt(1000, () => 0.5), 31000);
  const late = nextPeekAt(1000, () => 0.999999);
  assert.ok(late > 40000 && late <= 41000);
});

test("the peek side follows the injected random source", () => {
  assert.equal(peekSideAt(() => 0), "left");
  assert.equal(peekSideAt(() => 0.49), "left");
  assert.equal(peekSideAt(() => 0.5), "right");
});

test("a peek is due once its time has come and not before", () => {
  assert.equal(peekIsDue(20999, 21000), false);
  assert.equal(peekIsDue(21000, 21000), true);
  assert.equal(peekEndsAt(5000), 5000 + PEEK_HOLD_MS);
});

test("parsePerch accepts the stored choices and falls back to roaming", () => {
  for (const choice of ["roam", "bottom-left", "bottom-right", "top-right", "hidden"]) {
    assert.equal(parsePerch(choice), choice);
  }
  assert.equal(parsePerch(null), "roam");
  assert.equal(parsePerch("sideways"), "roam");
  assert.equal(parsePerch(42), "roam");
});

test("a saved chat-box perch maps to the bottom right corner", () => {
  assert.equal(parsePerch("chat"), "bottom-right");
});

test("only the three edge anchors park the companion", () => {
  assert.equal(perchAnchorOf("bottom-left"), "bottom-left");
  assert.equal(perchAnchorOf("bottom-right"), "bottom-right");
  assert.equal(perchAnchorOf("top-right"), "top-right");
  assert.equal(perchAnchorOf("roam"), null);
  assert.equal(perchAnchorOf("hidden"), null);
});

test("the context menu offers the five owner-named choices in order", () => {
  assert.deepEqual(
    PERCH_MENU.map((item) => item.label),
    ["Perch bottom left", "Perch bottom right", "Perch top right", "Roam freely", "Hide for now"], // placeholder-ok: the owner-named menu labels
  );
});
