// The mode helper sits on its own line under the composer toolbar, and its wording uses American spelling.

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const workPage = readFileSync(`${root}apps/web/src/pages/WorkPage.tsx`, "utf8");
const harnessForm = readFileSync(`${root}apps/web/src/HarnessSettingsForm.tsx`, "utf8");
const styles = readFileSync(`${root}apps/web/src/styles.css`, "utf8");

function modeHelpBlock(source: string): string {
  const start = source.indexOf("const MODE_HELP");
  assert.ok(start >= 0, "MODE_HELP is defined in WorkPage.tsx");
  return source.slice(start, source.indexOf("};", start));
}

test("mode helper strings use American spelling", () => {
  const block = modeHelpBlock(workPage);
  assert.match(block, /summarizes information/);
  assert.doesNotMatch(block, /summaris|organis|recognis|analys(e|ing)\b|behaviour|colour/i);
  assert.doesNotMatch(harnessForm, /summaris/i);
});

test("the mode helper renders below the toolbar row, not inside it", () => {
  const composer = workPage.slice(workPage.indexOf("function Composer("), workPage.indexOf("function ToolCard"));
  const barStart = composer.indexOf('className="fa-composer-bar"');
  const helpAt = composer.indexOf('className="fa-composer-help"');
  assert.ok(barStart >= 0 && helpAt > barStart, "help line follows the toolbar");
  const toolbar = composer.slice(barStart, helpAt);
  assert.doesNotMatch(toolbar, />\{MODE_HELP\[mode\]\}</, "toolbar row no longer holds the helper text");
  assert.match(styles, /\.fa-composer-help \{[^}]*min-height: 16px/);
});

test("on phone widths the mode helper is hidden until the mode control has focus", () => {
  const phone = styles.slice(styles.indexOf("@media (max-width: 640px)", styles.indexOf(".fa-composer-help {")));
  const block = phone.slice(0, phone.indexOf("\n}\n") + 3);
  assert.match(block, /\.fa-composer-help \{ display: none; \}/);
  assert.match(block, /\.fa-composer:has\(select\[aria-label="Mode"\]:focus\) \.fa-composer-help \{[^}]*display: block/);
  assert.match(block, /white-space: nowrap/);
});

test("the desktop helper keeps its line height and is not hidden outside the phone query", () => {
  const desktop = styles.slice(styles.indexOf(".fa-composer-help {"), styles.indexOf("@media (max-width: 640px)", styles.indexOf(".fa-composer-help {")));
  assert.doesNotMatch(desktop, /display: none/);
  assert.match(desktop, /min-height: 16px/);
});
