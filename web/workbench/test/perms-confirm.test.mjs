import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { PERMS_CONFIRM_PHRASE, renderComposerBox } from "../app-chat.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

function composer(extra = {}) {
  return renderComposerBox({ project: {}, turns: [], draft: "", permsChoice: "smart", ...extra });
}

test("a fresh App asks for approval instead of granting full access", () => {
  const main = read("app-main.js");
  assert.match(main, /permsDefault: "smart"/);
  assert.doesNotMatch(main, /permsDefault: "full_access"/);
});

test("choosing Full access opens a typed confirmation, never a one-click switch", () => {
  const main = read("app-main.js");
  const pick = main.match(/dataset\.action === "pick-perms"[\s\S]{0,400}/)?.[0] || "";
  assert.match(pick, /nextPerms === "full_access"/);
  assert.match(pick, /permsConfirmFor/);
  assert.doesNotMatch(pick, /permsByProject\[path\] = nextPerms;/);
});

// Both buttons the dialog draws have to be in the selector the click handler matches. A button
// outside it renders, looks enabled, and does nothing: the dialog stayed open and the run still
// went out as Auto. This caught exactly that.
test("the dialog buttons reach the click handler that answers them", () => {
  const main = read("app-main.js");
  const selector = main.match(/clickTarget\(event\.target, '([^\']*)'\)/)?.[1] || "";
  for (const action of ["cancel-perms-confirm", "confirm-perms-full"]) {
    assert.ok(selector.includes(`data-action="${action}"`), `${action} is not a click target`);
    assert.match(main, new RegExp(`dataset\\.action === "${action}"`));
  }
});

test("the build panel passes the confirmation state down to the composer", () => {
  const chat = read("app-chat.js");
  const panel = chat.slice(chat.indexOf("export function renderBuildPanel"));
  const signature = panel.slice(0, panel.indexOf("} = {})"));
  for (const key of ["permsConfirmOpen", "permsConfirmText", "permsConfirmError"]) {
    assert.ok(signature.includes(key), `${key} is not a build panel parameter`);
  }
  const composerCall = panel.slice(panel.indexOf("renderComposerBox({"));
  const props = composerCall.slice(0, composerCall.indexOf("});"));
  assert.match(props, /permsConfirmOpen,/);
  const shell = read("app-shell.js");
  assert.match(shell, /renderBuildPanel\(\{[\s\S]{0,1200}?permsConfirmOpen: Boolean\(permsConfirmFor\)/);
});

test("the confirmation dialog renders only when it is open and lists a real phrase", () => {
  assert.doesNotMatch(composer(), /fa-perms-confirm/);
  const open = composer({ permsConfirmOpen: true });
  assert.match(open, /role="dialog"/);
  assert.match(open, new RegExp(String(PERMS_CONFIRM_PHRASE).replace(/ /g, "\\s*")));
  assert.match(open, /data-action="cancel-perms-confirm"/);
  assert.match(open, /data-action="confirm-perms-full"[^>]*\bdisabled\b/);
});

test("the confirm button enables only once the phrase matches, and says why not otherwise", () => {
  const partial = composer({ permsConfirmOpen: true, permsConfirmText: "I allow" });
  assert.match(partial, /data-action="confirm-perms-full"[^>]*\bdisabled\b/);
  const exact = composer({ permsConfirmOpen: true, permsConfirmText: PERMS_CONFIRM_PHRASE });
  assert.doesNotMatch(exact, /data-action="confirm-perms-full"[^>]*\bdisabled\b/);
  const wrong = composer({ permsConfirmOpen: true, permsConfirmText: "yes", permsConfirmError: "Type the phrase exactly." });
  assert.match(wrong, /role="alert"/);
  assert.match(wrong, /aria-invalid="true"/);
});

test("the confirmation is offered on the landing screen too, so the next project inherits it", () => {
  const shell = read("app-shell.js");
  const landing = shell.match(/renderLandingStage\(\{[\s\S]{0,900}?\}\);/)?.[0] || "";
  assert.match(landing, /permsConfirmFor/);
  assert.match(shell, /renderShell\(\{[\s\S]{0,1600}?permsConfirmFor/);
});

test("the phrase is compared case-insensitively and its refusal is explained", () => {
  const main = read("app-main.js");
  const handler = main.match(/dataset\.action === "confirm-perms-full"[\s\S]{0,600}/)?.[0] || "";
  assert.match(handler, /toLowerCase\(\) !== phrase\.toLowerCase\(\)/);
  assert.match(handler, /permsConfirmError/);
  assert.match(main, /permsConfirmPhrase\(\)/);
});
