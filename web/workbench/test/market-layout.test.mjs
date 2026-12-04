import assert from "node:assert/strict";
import test from "node:test";

import { renderMarket } from "../views/market.js";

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


test("the page is a search box, filter chips, collapsible groups and compact rows, not one long list", () => {
  const html = renderMarket({ found: [...found, ...many] });
  assert.match(html, /id="fa-market-search"/);
  assert.match(html, /data-market-chip="source" data-value="claude"[^>]*aria-pressed="false"/);
  assert.match(html, /data-market-chip="category" data-value="browser"/);
  const groups = [...html.matchAll(/<details class="fa-market-group"[^>]*data-market-group="([a-z]+)"/g)].map((m) => m[1]);
  assert.ok(groups.includes("browser") && groups.includes("other"));
  assert.match(html, /<summary[^>]*>[^<]*Browsers and testing[^<]*\(32\)/);
  const items = html.match(/class="fa-market-item"/g) || [];
  assert.ok(items.length <= groups.length * 8, `${items.length} rows drawn`);
  assert.ok(items.length < 40);
  assert.doesNotMatch(html, /class="fa-market-row"/);
  assert.match(html, /data-market-group-more="browser"[^>]*>Show 24 more</);
  assert.match(html, /9 groups?|8 groups?|\d groups?/);
});

test("a row is one line: its name and a short description, and clicking it selects it", () => {
  const long = skill("long-one", "word ".repeat(200));
  const html = renderMarket({ found: [long] });
  assert.match(html, /<button type="button" class="fa-market-item"[^>]*data-market-select="claude:long-one"/);
  const row = html.match(/<button type="button" class="fa-market-item"[\s\S]*?<\/button>/)[0];
  assert.ok(row.length < 600, `row is ${row.length} characters`);
});

test("a selected skill opens a side panel with the full text, where it lives and its actions", () => {
  const html = renderMarket({ found, selected: "claude:playwright-check" });
  assert.match(html, /<aside class="fa-market-detail"[^>]*aria-label="Skill details"/);
  const panel = html.match(/<aside class="fa-market-detail"[\s\S]*?<\/aside>/)[0];
  assert.match(panel, /playwright-check/);
  assert.match(panel, /\/skills\/playwright-check/);
  assert.match(panel, /data-market-action="scan"/);
  assert.match(panel, /data-market-close-detail/);
  assert.doesNotMatch(renderMarket({ found }), /fa-market-detail/);
  const aria = renderMarket({ found, selected: "claude:playwright-check" }).match(/data-market-select="claude:playwright-check"[^>]*/)[0];
  assert.match(aria, /aria-current="true"/);
});

test("filters narrow the groups; a search opens every group that has a match; nothing found says so", () => {
  const bySource = renderMarket({ found, source: "agents" });
  assert.doesNotMatch(bySource, /data-market-select="claude:/);
  assert.match(bySource, /data-market-select="agents:sheet-tool"/);
  const byCategory = renderMarket({ found, category: "docs" });
  assert.match(byCategory, /data-market-group="docs"/);
  assert.doesNotMatch(byCategory, /data-market-group="browser"/);
  const searched = renderMarket({ found, query: "screenshot" });
  assert.match(searched, /<details class="fa-market-group"[^>]*data-market-group="browser"[^>]* open/);
  assert.match(renderMarket({ found, query: "qqqq" }), /No skills match these filters\./);
});

test("groups start closed on a long list, and the open ones are kept", () => {
  const closed = renderMarket({ found: [...found, ...many] });
  assert.doesNotMatch(closed, /<details class="fa-market-group"[^>]*data-market-group="browser"[^>]* open/);
  const open = renderMarket({ found: [...found, ...many], openGroups: ["browser"] });
  assert.match(open, /<details class="fa-market-group"[^>]*data-market-group="browser"[^>]* open/);
});

test("the detail panel shows the whole description and the folder as text, not only inside a button", () => {
  const long = skill("long-one", `Start. ${"word ".repeat(60)}End of text.`);
  const html = renderMarket({ found: [long], selected: "claude:long-one" });
  const panel = html.match(/<aside class="fa-market-detail"[\s\S]*?<\/aside>/)[0];
  assert.match(panel, /End of text\./);
  assert.match(panel, /<code>\/skills\/long-one<\/code>/);
  assert.match(panel, /MIT/);
});

test("raising a group's limit shows that many rows, also when the group is open", () => {
  const html = renderMarket({ found: many, openGroups: ["browser"], groupLimits: { browser: 20 } });
  assert.equal((html.match(/class="fa-market-item"/g) || []).length, 20);
  assert.match(html, /data-market-group-more="browser"[^>]*>Show 10 more</);
});

test("the send-along box follows the skill's own setting, not the truthiness of the whole map", () => {
  const preview = { name: "docx-writer", body: "text", digest: "d", warnings: [] };
  const off = renderMarket({ found, preview, selected: "claude:docx-writer", sendAlong: {} });
  assert.doesNotMatch(off, /data-market-send-along="docx-writer" checked/);
  const on = renderMarket({ found, preview, selected: "claude:docx-writer", sendAlong: { "docx-writer": true } });
  assert.match(on, /data-market-send-along="docx-writer" checked/);
});

test("a selected skill's group opens by itself and the source and category chips are labelled groups", () => {
  const html = renderMarket({ found: [...found, ...many], selected: "claude:playwright-check" });
  assert.match(html, /<details class="fa-market-group"[^>]*data-market-group="browser"[^>]* open/);
  assert.match(html, /role="group" aria-label="Source"/);
  assert.match(html, /role="group" aria-label="Category"/);
});
