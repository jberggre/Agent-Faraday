import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { readCss } from "./_css.mjs";

// A comment closer with no opener turns the text before it into a selector, and the
// browser silently drops the whole rule that follows (it hid the new pages' padding).
for (const name of [
  "app.css",
  "styles/layout.css",
  "styles/modals.css",
  "styles/dashboard.css",
  "styles/team.css",
  "styles/controls.css",
  "app-tokens.css",
  "live.css",
  "workbench.css",
]) {
  test(`${name} has no stray comment closer`, () => {
    const css = readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
    const stray = [];
    let open = false;
    for (let i = 0; i < css.length - 1; i += 1) {
      const pair = css.slice(i, i + 2);
      if (!open && pair === "/*") { open = true; i += 1; }
      else if (open && pair === "*/") { open = false; i += 1; }
      else if (!open && pair === "*/") stray.push(css.slice(0, i).split("\n").length);
    }
    assert.deepEqual(stray, []);
    assert.equal(open, false, "a comment is never closed");
  });
}

test("the App frame gives its one row the whole height, so a short page keeps a full sidebar", () => {
  const css = readCss("app.css");
  const rule = css.match(/\n\.fa-app-shell \{([^}]*)\}/)?.[1] || "";
  assert.match(rule, /grid-template-rows:\s*minmax\(0,\s*1fr\)/);
});
