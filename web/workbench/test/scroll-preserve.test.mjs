import assert from "node:assert/strict";
import test from "node:test";

import { captureScroll, containerKey, nearBottom, restoreScroll } from "../scroll-preserve.js";

function node(className, { top = 0, height = 400, viewport = 300 } = {}) {
  return {
    tagName: "DIV",
    className,
    scrollTop: top,
    scrollHeight: height,
    clientHeight: viewport,
    dataset: {},
  };
}

function root(nodes) {
  return {
    querySelectorAll(selector) {
      const wanted = String(selector)
        .split(",")
        .map((part) => part.trim())
        .filter((part) => part.startsWith("."))
        .map((part) => part.slice(1));
      return nodes.filter((item) => wanted.some((name) => item.className.split(/\s+/).includes(name)));
    },
  };
}

test("a container key survives a rebuild by class, id or explicit key", () => {
  assert.equal(containerKey(node("fa-app-conversation")), "div.fa-app-conversation");
  assert.equal(containerKey({ tagName: "SECTION", className: "", id: "chat" }), "#chat");
  assert.equal(containerKey({ tagName: "DIV", className: "x", dataset: { scrollKey: "pane" } }), "key:pane");
});

test("capture records a reader who scrolled up and marks one at the bottom", () => {
  const up = node("fa-app-conversation", { top: 100, height: 900, viewport: 300 });
  const bottom = node("fa-app-conversation", { top: 600, height: 900, viewport: 300 });
  const saved = captureScroll(root([up, bottom]));
  assert.equal(saved.length, 2);
  assert.equal(saved[0].top, 100);
  assert.equal(saved[0].atBottom, false);
  assert.equal(saved[1].atBottom, true);
});

test("rebuilding the page leaves a reader who scrolled up exactly where they were", () => {
  const before = node("fa-app-conversation", { top: 120, height: 900, viewport: 300 });
  const saved = captureScroll(root([before]));
  // New content arrives while the reader is reading older turns.
  const after = node("fa-app-conversation", { top: 0, height: 1600, viewport: 300 });
  restoreScroll(root([after]), saved);
  assert.equal(after.scrollTop, 120);
});

test("a reader at the newest point is carried to the new newest point", () => {
  const before = node("fa-app-conversation", { top: 600, height: 900, viewport: 300 });
  const saved = captureScroll(root([before]));
  const after = node("fa-app-conversation", { top: 0, height: 1600, viewport: 300 });
  restoreScroll(root([after]), saved);
  assert.equal(after.scrollTop, 1300);
});

test("a conversation seen for the first time opens at its newest point", () => {
  const after = node("fa-app-conversation", { top: 0, height: 1200, viewport: 300 });
  restoreScroll(root([after]), [], { defaultBottom: ".fa-app-conversation" });
  assert.equal(after.scrollTop, 1200);
});

test("a page that was empty when it was captured opens at its top, not its bottom", () => {
  // Dashboard entry: the container is in the DOM with nothing in it yet (height == viewport),
  // the poll captures that as "at the bottom", the section renders, and the pair is restored
  // onto the now-full container. At an empty container the reader is at the top (0), which the
  // old capture recorded as atBottom: true and restore carried to scrollHeight - clientHeight.
  const empty = node("fa-dash-page", { top: 0, height: 613, viewport: 613 });
  const saved = captureScroll(root([empty]));
  assert.equal(saved[0].atBottom, false);
  assert.equal(saved[0].top, 0);

  const filled = node("fa-dash-page", { top: 0, height: 1117, viewport: 613 });
  restoreScroll(root([filled]), saved);
  assert.equal(filled.scrollTop, 0);
});

test("a page that grows while the reader sits at its top stays at its top", () => {
  const short = node("fa-dash-page", { top: 0, height: 500, viewport: 613 });
  const saved = captureScroll(root([short]));
  const grown = node("fa-dash-page", { top: 0, height: 1640, viewport: 750 });
  restoreScroll(root([grown]), saved);
  assert.equal(grown.scrollTop, 0);
});

test("nearBottom is true only within the threshold", () => {
  assert.equal(nearBottom(node("chat", { top: 600, height: 900, viewport: 300 })), true);
  assert.equal(nearBottom(node("chat", { top: 580, height: 900, viewport: 300 })), false);
  assert.equal(nearBottom(node("chat", { top: 100, height: 900, viewport: 300 })), false);
});

test("scrolling slightly above the bottom stays put across rebuilds and content shifts", () => {
  const before = node("fa-app-conversation", { top: 580, height: 900, viewport: 300 });
  const saved = captureScroll(root([before]));
  assert.equal(saved[0].atBottom, false);

  const grown = node("fa-app-conversation", { top: 0, height: 1500, viewport: 300 });
  restoreScroll(root([grown]), saved);
  assert.equal(grown.scrollTop, 580);

  const shrunk = node("fa-app-conversation", { top: 0, height: 890, viewport: 300 });
  restoreScroll(root([shrunk]), saved);
  assert.equal(shrunk.scrollTop, 580);
});

// Every page area that scrolls on its own, as measured by the UI testers on 2026-12-03.
for (const scroller of [
  "fa-dash-page",
  "fa-auto-page",
  "fa-connections-hub",
  "fa-settings-content",
  "fa-app-model-menu",
  "fa-app-changes",
  "fa-app-diff",
  "fa-market-text",
  "fa-app-approval-detail",
  "fa-app-context-picker",
  "fw-chat-list",
  "fw-inspector",
  "fa-modal-body",
  "fa-wizard-body",
  "fa-project-list",
]) {
  test(`a background refresh keeps ${scroller} where the reader left it`, () => {
    const saved = captureScroll(root([node(scroller, { top: 600, height: 3000, viewport: 500 })]));
    const after = node(scroller, { top: 0, height: 3000, viewport: 500 });
    restoreScroll(root([after]), saved);
    assert.equal(after.scrollTop, 600);
  });
}
