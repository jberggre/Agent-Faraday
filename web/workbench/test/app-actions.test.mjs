import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// A button whose action the click handler does not list does nothing when clicked.
const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");
const main = read("app-main.js");
const selector = main.match(/closest\?\.\('(\[data-action="remove-project"\][^']*)'\)/)[1];
const listed = new Set([...selector.matchAll(/data-action="([a-z-]+)"/g)].map((m) => m[1]));
const handled = new Set([...main.matchAll(/dataset\.action === "([a-z-]+)"/g)].map((m) => m[1]));
const markup = ["app-chat.js", "app-shell.js"].map(read).join("\n");

test("every button the app draws is one the click handler accepts", () => {
  const drawn = new Set([...markup.matchAll(/<button[^>]*data-action="([a-z-]+)"/g)].map((m) => m[1]));
  const submits = new Set([...markup.matchAll(/type="submit"[^>]*data-action="([a-z-]+)"/g)].map((m) => m[1]));
  const dead = [...drawn].filter((name) => !listed.has(name) && !submits.has(name));
  assert.deepEqual(dead, []);
});

test("every action the click handler answers can reach it", () => {
  const clicks = [...handled].filter((name) => /^build-(answer|skip|approve|stop|extend)$/.test(name));
  assert.deepEqual(clicks.filter((name) => !listed.has(name)), []);
});
