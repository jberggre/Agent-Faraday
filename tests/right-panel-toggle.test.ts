// Right utility panel: the starting state (stored flag and narrow-window rule) and the top bar label.

import test from "node:test";
import assert from "node:assert/strict";
import { NARROW_PANEL_BREAKPOINT, initialRightCollapsed, panelToggleLabel } from "../apps/web/src/panel/rightPanelStore.ts";

test("a stored collapsed flag keeps the panel collapsed on a wide window", () => {
  assert.equal(initialRightCollapsed("1", 1440), true);
});

test("a stored open flag keeps the panel open on a wide window", () => {
  assert.equal(initialRightCollapsed("0", 1440), false);
  assert.equal(initialRightCollapsed(null, 1440), false);
});

test("a narrow window starts collapsed even when the stored flag is open", () => {
  assert.equal(initialRightCollapsed("0", NARROW_PANEL_BREAKPOINT - 1), true);
  assert.equal(initialRightCollapsed(null, 1000), true);
});

test("the breakpoint itself counts as wide enough", () => {
  assert.equal(initialRightCollapsed(null, NARROW_PANEL_BREAKPOINT), false);
});

test("the top bar label names the action that the click will take", () => {
  assert.equal(panelToggleLabel(true), "Hide side panel");
  assert.equal(panelToggleLabel(false), "Show side panel");
});
