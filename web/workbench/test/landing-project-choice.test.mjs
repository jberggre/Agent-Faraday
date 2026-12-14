import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

// These guard the path a reader with no project open takes. Before this, the landing page drew a
// send button that could not send and no way to choose a project, so "what does Send do?" had no
// answer; and the approval tier was invisible until the picker was opened.

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

test("the landing composer offers the projects a message can go to", () => {
  const chat = read("app-chat.js");
  assert.match(chat, /data-action="composer-project" data-project=/);
  assert.match(chat, /const projectChooser = !hasProject && choiceRows\.length/);
  const shell = read("app-shell.js");
  assert.match(shell, /projectChoices: landingProjectChoices\(projects\)/);
  assert.match(shell, /function landingProjectChoices\(projects\)/);
});

test("a project that no longer exists is never offered", () => {
  const shell = read("app-shell.js");
  const helper = shell.match(/function landingProjectChoices\(projects\) \{[\s\S]*?\n\}/)?.[0] || "";
  assert.match(helper, /exists !== false/);
  assert.match(helper, /slice\(0, 5\)/);
});

test("choosing a project keeps what was already typed", () => {
  const main = read("app-main.js");
  const handler = main.match(/dataset\.action === "composer-project"[\s\S]{0,600}/)?.[0] || "";
  assert.match(handler, /setDraft\(typed, chosen\)/);
  assert.match(handler, /state\.route = \{ tab: "build", project: chosen \}/);
  const selector = main.match(/clickTarget\(event\.target, '([^\']*)'\)/)?.[1] || "";
  assert.ok(selector.includes('data-action="composer-project"'), "composer-project is not a click target");
});

test("every project row shows the approval tier its next run uses", () => {
  const shell = read("app-shell.js");
  assert.match(shell, /fa-app-project-approved/);
  assert.match(shell, /permsLabel\(path\)/);
  assert.match(shell, /import \{ PERMS_LABELS, /);
  assert.match(shell, /permsByProject = \{\},\n  permsDefault = "smart",/);
});

test("the permission menu flips upward instead of opening off the bottom of the window", () => {
  const main = read("app-main.js");
  const toggle = main.match(/dataset\.action === "toggle-perms-picker"[\s\S]{0,500}/)?.[0] || "";
  assert.match(toggle, /innerHeight - rect\.bottom < 280/);
  assert.match(read("app-chat.js"), /fa-perms-popover\$\{permsMenuFlip \? " is-flipped" : ""\}/);
  assert.match(read("styles/layout.css"), /\.fa-perms-popover\.is-flipped \{[\s\S]{0,80}bottom: calc\(100% \+ 6px\)/);
});
