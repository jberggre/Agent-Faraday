import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("../workbench.css", import.meta.url), "utf8");

function rulesFor(selectorPattern) {
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selector]) => selectorPattern.test(selector))
    .map(([, selector, body]) => ({ selector: selector.trim(), body }));
}

test("the narrow or collapsed Workbench sidebar keeps its tab labels visible", () => {
  const spans = rulesFor(/\.fw-nav-link span/);
  assert.ok(spans.length > 0);
  for (const rule of spans) {
    assert.doesNotMatch(rule.body, /display:\s*none/, `${rule.selector} hides the label`);
  }
  const collapsed = rulesFor(/\.is-sidebar-collapsed \.fw-nav-link\s*$/);
  assert.ok(collapsed.some((rule) => /flex-direction:\s*column/.test(rule.body)), "label sits under the icon");
  const label = rulesFor(/\.is-sidebar-collapsed \.fw-nav-link span\s*$/);
  assert.ok(label.some((rule) => /font-size:\s*0\.6\d*rem/.test(rule.body) || /font-size:\s*0\.7\d*rem/.test(rule.body)));
});
