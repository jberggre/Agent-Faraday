import assert from "node:assert/strict";
import test from "node:test";

import { CATEGORIES, categoryOf, chipCounts, groupMarketRows } from "../views/market-groups.js";

const skill = (name, description, more = {}) => ({ name, description, source: "claude", tool: "claude", path: `/skills/${name}`, ok: true, warnings: [], files: 2, bytes: 1200, license: "MIT", ...more });
const found = [
  skill("playwright-check", "Open a page in a browser and take a screenshot"),
  skill("web-test", "Click through a web app with a headless browser"),
  skill("docx-writer", "Create and edit Word documents and PDF files"),
  skill("sheet-tool", "Read and change spreadsheet files", { source: "agents" }),
  skill("ui-polish", "Fix spacing, colour and typography so a screen looks designed"),
  skill("code-review", "Review a diff for bugs and refactor the code", { source: "agents" }),
  skill("deep-research", "Search many sources and write a report"),
  skill("write-plan", "Plan a multi-step task before touching code"),
  skill("zzz-odd", "Something that fits no group"),
];
const many = Array.from({ length: 30 }, (_, i) => skill(`browser-skill-${String(i).padStart(2, "0")}`, "Drive a browser and take a screenshot"));


test("every skill lands in exactly one named category, and unknown ones in Other", () => {
  const ids = CATEGORIES.map(([id]) => id);
  assert.equal(ids.at(-1), "other");
  assert.equal(categoryOf(found[0]), "browser");
  assert.equal(categoryOf(found[2]), "docs");
  assert.equal(categoryOf(found[4]), "design");
  assert.equal(categoryOf(found[5]), "code");
  assert.equal(categoryOf(found[6]), "research");
  assert.equal(categoryOf(found[7]), "plan");
  assert.equal(categoryOf(found[8]), "other");
  for (const row of found) assert.ok(ids.includes(categoryOf(row)));
});

test("groups come in category order, drop empty ones, count every row and show a page of each", () => {
  const rows = [...found, ...many];
  const groups = groupMarketRows(rows, { pageSize: 8 });
  const browser = groups.find((g) => g.id === "browser");
  assert.equal(browser.count, 2 + 30);
  assert.equal(browser.rows.length, 8);
  assert.equal(browser.hidden, 32 - 8);
  assert.ok(groups.every((g) => g.count > 0));
  assert.deepEqual(groups.map((g) => g.id), CATEGORIES.map(([id]) => id).filter((id) => groups.some((g) => g.id === id)));
  const more = groupMarketRows(rows, { pageSize: 8, limits: { browser: 24 } }).find((g) => g.id === "browser");
  assert.equal(more.rows.length, 24);
});

test("chip counts list every source and category once with how many skills each holds", () => {
  const sources = chipCounts(found, "source");
  assert.deepEqual(sources.map((c) => [c.value, c.count]).sort(), [["agents", 2], ["claude", 7]]);
  const cats = chipCounts(found, "category");
  assert.equal(cats.find((c) => c.value === "browser").count, 2);
  assert.equal(cats.reduce((n, c) => n + c.count, 0), found.length);
});
