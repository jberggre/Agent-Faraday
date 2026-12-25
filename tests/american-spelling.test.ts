// User-visible text uses American spelling: "Command center", never "centre".
// Code identifiers and comments in the nebula renderer are out of scope.

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const visibleFiles = [
  "apps/web/src/App.tsx",
  "apps/web/src/pages/TodayPage.tsx",
  "apps/web/src/pages/WorkPage.tsx",
  "apps/web/src/panel/PanelTabs.tsx",
  "apps/web/index.html",
  "apps/cli/src/main.ts",
  "apps/cli/src/tui/wordmark.ts",
  "apps/cli/src/tui/render.ts",
  "package.json",
];

test("user-visible interface text uses American spelling", () => {
  for (const file of visibleFiles) {
    const text = readFileSync(`${root}${file}`, "utf8");
    assert.doesNotMatch(text, /centre/i, `${file} still says centre`);
  }
});

test("the Ctrl+K palette and boot text say Command Center or command center", () => {
  const app = readFileSync(`${root}apps/web/src/App.tsx`, "utf8");
  assert.match(app, /Local Command Center/);
  assert.match(app, /Waking the command center/);
});
