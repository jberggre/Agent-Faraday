// Utility panel: open/close/order of tool tabs, shortcut matching, and width clamping.

import test from "node:test";
import assert from "node:assert/strict";
import {
  PANEL_MENU_TABS,
  PANEL_MIN_WIDTH,
  PANEL_DEFAULT_WIDTH,
  clampPanelWidth,
  closeAllPanelTabs,
  closePanelTab,
  isTypingTarget,
  matchPanelShortcut,
  openPanelTab,
  orderPanelTabs,
  panelMaxWidth,
  resizePanelWidth,
  sanitizePanelTabState,
  togglePanelTab,
} from "../apps/web/src/panel/usePanelLayout.ts";
import type { PanelTabState } from "../apps/web/src/panel/usePanelLayout.ts";

const EMPTY: PanelTabState = { open: [], active: null };

test("opening a tab adds it in canonical order and makes it active; reopening does not duplicate", () => {
  let state = openPanelTab(EMPTY, "terminal");
  state = openPanelTab(state, "changes");
  assert.deepEqual(state.open, ["changes", "terminal"]);
  assert.equal(state.active, "changes");
  state = openPanelTab(state, "terminal");
  assert.deepEqual(state.open, ["changes", "terminal"]);
  assert.equal(state.active, "terminal");
});

test("closing the active tab activates its right neighbour, else the left, else leaves the pane empty", () => {
  const state: PanelTabState = { open: ["changes", "browser", "files"], active: "browser" };
  assert.deepEqual(closePanelTab(state, "browser"), { open: ["changes", "files"], active: "files" });
  const last: PanelTabState = { open: ["changes", "files"], active: "files" };
  assert.deepEqual(closePanelTab(last, "files"), { open: ["changes"], active: "changes" });
  assert.deepEqual(closePanelTab({ open: ["changes"], active: "changes" }, "changes"), { open: [], active: null });
});

test("closing an inactive tab keeps the active one; closing an unknown tab changes nothing", () => {
  const state: PanelTabState = { open: ["changes", "files"], active: "files" };
  assert.deepEqual(closePanelTab(state, "changes"), { open: ["files"], active: "files" });
  assert.equal(closePanelTab(state, "terminal"), state);
});

test("toggle opens an unopened tab, and closes it when it is already the active tab", () => {
  const opened = togglePanelTab({ open: ["changes"], active: "changes" }, "terminal");
  assert.deepEqual(opened, { open: ["changes", "terminal"], active: "terminal" });
  assert.deepEqual(togglePanelTab(opened, "terminal"), { open: ["changes"], active: "changes" });
  // Open but not active: toggling makes it active instead of closing it.
  assert.deepEqual(togglePanelTab({ open: ["changes", "terminal"], active: "changes" }, "terminal"), { open: ["changes", "terminal"], active: "terminal" });
});

test("stored tab state drops unknown and duplicate ids and repairs the active tab", () => {
  assert.deepEqual(sanitizePanelTabState({ open: ["files", "bogus", "files", "changes"], active: "bogus" }), { open: ["changes", "files"], active: "changes" });
  assert.deepEqual(sanitizePanelTabState({ open: [], active: "files" }), { open: [], active: null });
  assert.deepEqual(sanitizePanelTabState(null), EMPTY);
  assert.deepEqual(sanitizePanelTabState("nope"), EMPTY);
  assert.deepEqual(closeAllPanelTabs(), EMPTY);
  assert.deepEqual(orderPanelTabs(["terminal", "changes", "nope" as never]), ["changes", "terminal"]);
});

test("the + menu offers the tool types and leaves out side chat", () => {
  const ids = PANEL_MENU_TABS.map((tab) => tab.id);
  assert.ok(ids.includes("changes") && ids.includes("browser") && ids.includes("files") && ids.includes("terminal"));
  assert.ok(ids.includes("tasks"), "background tasks are listed because the tasks list exists");
  assert.ok(!ids.includes("side"));
});

test("panel shortcuts match the documented keys and nothing else", () => {
  const press = (key: string, extra: Partial<Parameters<typeof matchPanelShortcut>[0]> = {}) =>
    matchPanelShortcut({ key, code: "", ctrlKey: true, shiftKey: false, altKey: false, metaKey: false, ...extra });
  assert.deepEqual(press("`"), { kind: "toggle-tab", tab: "terminal" });
  assert.deepEqual(press("D", { shiftKey: true }), { kind: "open", tab: "changes" });
  assert.deepEqual(press("b", { shiftKey: true }), { kind: "open", tab: "browser" });
  assert.deepEqual(press("F", { shiftKey: true }), { kind: "open", tab: "files" });
  assert.deepEqual(press(";"), { kind: "open", tab: "side" });
  assert.deepEqual(press("\\", { code: "Backslash" }), { kind: "toggle-left" });
  assert.deepEqual(press("\\", { code: "Backslash", shiftKey: true }), { kind: "toggle-right" });
  assert.equal(press("d"), null, "without shift the letter is not a panel shortcut");
  assert.equal(press("`", { ctrlKey: false }), null);
  assert.equal(press("`", { altKey: true }), null);
  assert.equal(press("`", { metaKey: true }), null);
});

test("shortcuts are ignored in text fields and inside the terminal", () => {
  assert.equal(isTypingTarget({ tagName: "INPUT" }), true);
  assert.equal(isTypingTarget({ tagName: "TEXTAREA" }), true);
  assert.equal(isTypingTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isTypingTarget({ tagName: "TEXTAREA", closest: (s: string) => (s.includes("xterm") ? {} : null) }), true);
  assert.equal(isTypingTarget({ tagName: "BUTTON", closest: () => null }), false);
  assert.equal(isTypingTarget(null), false);
});

test("width clamps to at least 320 px and at most 70 percent of the window", () => {
  assert.equal(panelMaxWidth(1000), 700);
  assert.equal(clampPanelWidth(200, 1000), PANEL_MIN_WIDTH);
  assert.equal(clampPanelWidth(900, 1000), 700);
  assert.equal(clampPanelWidth(400.4, 1000), 400);
  assert.equal(clampPanelWidth(Number.NaN, 1000), PANEL_DEFAULT_WIDTH);
  // A very narrow window still allows the minimum width.
  assert.equal(panelMaxWidth(300), PANEL_MIN_WIDTH);
  assert.equal(clampPanelWidth(500, 300), PANEL_MIN_WIDTH);
});

test("keyboard resizing steps the width and stays inside the limits", () => {
  assert.equal(resizePanelWidth(340, 16, 1000), 356);
  assert.equal(resizePanelWidth(322, -16, 1000), PANEL_MIN_WIDTH);
  assert.equal(resizePanelWidth(690, 64, 1000), 700);
});
