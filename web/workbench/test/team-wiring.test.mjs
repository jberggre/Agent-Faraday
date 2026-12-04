import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
const main = read("app-main.js");
const selector = main.match(/clickTarget\(event\.target, '(\[data-action="remove-project"\][^']*)'\)/)[1];
const listed = new Set([...selector.matchAll(/data-action="([a-z-]+)"/g)].map((m) => m[1]));
const handled = new Set([...main.matchAll(/dataset\.action === "([a-z-]+)"/g)].map((m) => m[1]));
// Also check the change handler for select-based actions.
// The change listener uses target?.dataset?.action (optional chaining),
// so we need a separate pattern to catch tt-model, tt-add-helper, tt-reports-to.
const changeHandled = new Set([
  ...main.matchAll(/target\?\.dataset\?\.action === "(tt-[a-z-]+)"/g),
].map((m) => m[1]));

test("every tt-* action drawn by team-tree is handled in app-main.js", () => {
  const treeMarkup = read("views/team-tree.js");
  // Collect all data-action values from buttons and selects in team-tree.js
  const drawnButtons = [
    ...treeMarkup.matchAll(/<button[^>]*data-action="([a-z-]+)"/g),
    ...treeMarkup.matchAll(/type="submit"[^>]*data-action="([a-z-]+)"/g),
  ].map((m) => m[1]);

  // Also check selects (tt-model, tt-add-helper, tt-reports-to are <select>)
  const drawnSelects = [
    ...treeMarkup.matchAll(/<select[^>]*data-action="([a-z-]+)"/g),
  ].map((m) => m[1]);

  // All tt-* actions that team-tree draws
  const allDrawn = [...drawnButtons, ...drawnSelects].filter((a) => a.startsWith("tt-"));

  // Every drawn tt-* action must be in the click selector, click handler, or change handler
  const missing = [...allDrawn].filter(
    (name) => !listed.has(name) && !handled.has(name) && !changeHandled.has(name)
  );

  assert.deepEqual(missing, [], `tt-* actions not handled: ${missing.join(", ")}`);
});

test("loading the advice redraws the page and the state starts with an empty list", async () => {
  const { readFileSync } = await import("node:fs");
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const body = main.match(/async function loadTeamAdvice\(\) \{[\s\S]*?\n\}\n/)[0];
  assert.match(body, /render\(\)/);
  assert.match(main, /teamAdvice: \[\]/);
  assert.match(main, /teamAdviceAll: false/);
});

test("closing the role panel (Escape or Close) returns focus to its card, and opening moves focus into it", async () => {
  const { readFileSync } = await import("node:fs");
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const close = main.match(/function closeTeamPanel\(\) \{[\s\S]*?\n\}\n/)[0];
  assert.match(close, /\.focus\(\)/);
  assert.match(close, /data-action="tt-open"/);
  const esc = main.match(/event\.key === "Escape" && state\.teamSelected \{[\s\S]*?\n  \}/) || main.match(/event\.key === "Escape" && state\.teamSelected\) \{[\s\S]*?\n  \}/);
  assert.match(esc[0], /closeTeamPanel\(\)/);
  assert.match(main, /tt-close"\) \{\s*closeTeamPanel\(\)/);
  assert.match(main, /function openTeamPanel\(position\) \{[\s\S]*?\.fa-team-panel[\s\S]*?\.focus/);
});

test("opening the Team page loads the model catalogue, so the cards can say local or cloud", async () => {
  const { readFileSync } = await import("node:fs");
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const body = main.match(/async function loadTeam\(\) \{[\s\S]*?\n\}\n/)[0];
  assert.match(body, /loadModels\(\)/);
});
