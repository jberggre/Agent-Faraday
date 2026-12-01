import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { mentionAt, projectFilePickerKey } from "../app-chat.js";

const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");

test("an email address is not a mention", () => {
  assert.equal(mentionAt("write to bob@" + "site.com"), null);
  assert.deepEqual(mentionAt("look at @index"), { start: 8, query: "index" });
  assert.deepEqual(mentionAt("@"), { start: 0, query: "" });
  assert.deepEqual(mentionAt("a\n@b"), { start: 2, query: "b" });
});

test("Enter sends when the picker has nothing to choose", () => {
  assert.equal(projectFilePickerKey("Enter", 0, 0).handled, false);
  assert.equal(projectFilePickerKey("Enter", 0, 2).action, "select");
});

test("Enter in the link or note box adds it instead of sending", () => {
  assert.match(main, /id === "context-entry-value" && event\.key === "Enter"[\s\S]{0,160}addContextEntry\(\)/);
});

test("a note to a running task carries its context once and keeps the draft clean on failure", () => {
  const body = main.match(/async function talkToRun[\s\S]*?\n}\n/)[0];
  assert.match(body, /contextItemsByProject\[path\] = \[\]/);
  assert.match(body, /setDraft\(draft, path\)/);
});
