import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const appJs = readFileSync(new URL("../app.js", import.meta.url), "utf8");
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

test("app.js builds scrollRoute from route name, id, and sub, and preserves focus via focusMark", () => {
  assert.doesNotMatch(appJs, /state\.route\.project/);
  assert.match(appJs, /scrollRoute\s*=\s*`\$\{state\.route\.name\}:\$\{state\.route\.id \|\| ""\}:\$\{state\.route\.sub \|\| ""\}`/);
  assert.match(appJs, /import \{ findMark, focusMark \} from "\.\/latest\.js"/);
  assert.match(appJs, /captureFocus\(/);
  assert.match(appJs, /restoreFocus\(/);
});

test("app.js invalidates in-flight run and conversation requests on navigation/reset", () => {
  const resetStart = appJs.indexOf("function resetRunView()");
  const resetBody = appJs.slice(resetStart, appJs.indexOf("\n}\n", resetStart));
  assert.match(resetBody, /state\.runRequest \+= 1/);

  const routeStart = appJs.indexOf("function onRoute(route)");
  const routeBody = appJs.slice(routeStart, appJs.indexOf("\nfunction onClick(", routeStart));
  assert.match(routeBody, /if \(route\.name !== "chat"\) state\.conversationRequest \+= 1/);
  assert.match(routeBody, /state\.conversationRequest \+= 1;\s*render\(\);/);
});

test("app.js connectRun onerror closes broken stream and falls back to bounded polling", () => {
  const connectStart = appJs.indexOf("function connectRun(id)");
  const connectBody = appJs.slice(connectStart, appJs.indexOf("\nasync function savePreferences", connectStart));
  assert.match(connectBody, /stream\.onerror\s*=\s*\(\)\s*=>\s*\{[\s\S]*stream\.close\(\)[\s\S]*scheduleRunPoll\(id\)/);

  const pollStart = appJs.indexOf("function scheduleRunPoll(id)");
  const pollBody = appJs.slice(pollStart, connectStart);
  assert.match(pollBody, /MAX_RUN_POLL_ATTEMPTS/);
  assert.match(pollBody, /\/workbench\/runs\//);
  assert.match(pollBody, /closeStream\(\)/);

  const closeStart = appJs.indexOf("function closeStream()");
  const closeBody = appJs.slice(closeStart, appJs.indexOf("\nfunction scheduleRunRender", closeStart));
  assert.match(closeBody, /clearRunPoll\(\)/);
});
