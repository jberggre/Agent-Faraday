import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { renderShell } from "../app-shell.js";

const css = readFileSync(new URL("../app.css", import.meta.url), "utf8");

function phoneBlocks() {
  return [...css.matchAll(/@media \(max-width: 720px\) \{([\s\S]*?)\n\}/g)].map((match) => match[1]).join("\n");
}

test("on a phone a collapsed sidebar does not squeeze the page into a zero-width column", () => {
  assert.match(phoneBlocks(), /\.fa-app-shell\.is-sidebar-collapsed\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
});

test("an open sidebar has a scrim that closes it, shown only on a phone", () => {
  const open = renderShell({ route: { tab: "build", project: "" }, sidebarOpen: true });
  assert.match(open, /class="fa-sidebar-scrim" data-action="toggle-sidebar"/);
  const closed = renderShell({ route: { tab: "build", project: "" }, sidebarOpen: false });
  assert.doesNotMatch(closed, /fa-sidebar-scrim/);
  assert.match(phoneBlocks(), /\.fa-sidebar-scrim\s*\{[^}]*display:\s*block/);
});

test("on a phone an open sidebar stays visible and clickable even when the drawer is open", () => {
  assert.match(
    phoneBlocks(),
    /\.fa-app-shell\.has-drawer:not\(\.is-sidebar-collapsed\)\s+\.fa-sidebar\s*\{[^}]*opacity:\s*1;[^}]*pointer-events:\s*auto;/,
  );
});
