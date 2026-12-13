import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const workbenchCss = readFileSync(new URL("../workbench.css", import.meta.url), "utf8");

test("workbench.css keeps desktop sidebar toggle visible when collapsed and wraps tables cleanly on mobile", () => {
  const collapsedSection = workbenchCss.slice(
    workbenchCss.indexOf(".is-sidebar-collapsed .fw-brand-copy"),
    workbenchCss.indexOf(".fw-nav {"),
  );
  assert.doesNotMatch(collapsedSection, /\.is-sidebar-collapsed\s+\.fw-sidebar-toggle\s*\{[^}]*display:\s*none/);
  assert.match(collapsedSection, /\.is-sidebar-collapsed\s+\.fw-brand\s*\{[^}]*flex-direction:\s*column/);
  assert.match(workbenchCss, /\.fw-table-wrap\s*\{[^}]*overflow-x:\s*auto/);
  assert.match(workbenchCss, /\.fw-content\s*\{[^}]*min-width:\s*0/);
  assert.match(workbenchCss, /\.fw-page[^{]*\{[^}]*min-width:\s*0/);
  assert.match(workbenchCss, /\.fw-card\s*\{[^}]*min-width:\s*0/);
});
