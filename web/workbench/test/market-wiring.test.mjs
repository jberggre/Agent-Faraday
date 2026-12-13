import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { readCss } from "./_css.mjs";
const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
const main = read("app-main.js");

test("app-main lists every new skill control in the click selector and answers each one", () => {
  for (const attr of ["data-market-chip", "data-market-select", "data-market-group-more", "data-market-close-detail"]) {
    assert.ok(main.includes(`[${attr}]`), `${attr} is not in the click selector`);
    assert.ok(main.includes(`hasAttribute("${attr}")`), `${attr} has no handler`);
  }
});

test("the page keeps the category, the selected skill, the open groups and the per-group limits", () => {
  for (const name of ["marketCategory", "marketSelected", "marketOpenGroups", "marketGroupLimits"]) {
    assert.match(main, new RegExp(`${name}: `), `${name} is not in the state`);
  }
  const props = main.match(/marketState: \{[\s\S]*?\n    \},/)[0];
  for (const key of ["category", "selected", "openGroups", "groupLimits"]) {
    assert.match(props, new RegExp(`${key}: state\\.market`), `${key} is not passed to the list`);
  }
});

test("opening or closing a group is remembered, because the page is drawn again after each click", () => {
  assert.match(main, /addEventListener\("toggle"[\s\S]{0,500}marketOpenGroups/);
  assert.match(main, /addEventListener\("toggle"[\s\S]{0,700}\},? true\)/);
});

test("the old source drop-down and the old Show more skills button are gone", () => {
  assert.doesNotMatch(main, /fa-market-source/);
  assert.doesNotMatch(main, /data-market-more/);
  assert.doesNotMatch(main, /marketLimit/);
});

test("every new skills class has a style, and the old row styles are gone", () => {
  const css = readCss("app.css");
  for (const name of ["fa-market-layout", "fa-market-chip", "fa-market-group", "fa-market-items", "fa-market-item", "fa-market-item-name", "fa-market-item-desc", "fa-market-detail"]) {
    assert.ok(css.includes(`.${name}`), `.${name} has no style`);
  }
  assert.doesNotMatch(css, /\.fa-market-row\b/);
  assert.match(css, /\.fa-market-layout[^{]*\{[^}]*grid-template-columns/);
  assert.match(css, /@media[^{]*max-width[^{]*\{[\s\S]*?\.fa-market-layout/);
});

test("a long skill folder wraps inside the detail panel instead of running past it", () => {
  const css = readCss("app.css");
  assert.match(css, /\.fa-market-facts dd[^{]*\{[^}]*overflow-wrap:\s*anywhere/);
});
