import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { clickTarget } from "../click-target.js";

const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

// A tiny stand-in for the DOM: closest() walks up and matches by class.
function node(classes, parent = null) {
  const el = {
    parent,
    classList: { contains: (name) => classes.includes(name) },
    closest(selector) {
      const wanted = selector.split(",").map((s) => s.trim().replace(/^\./, ""));
      for (let cur = el; cur; cur = cur.parent) {
        if (wanted.some((name) => cur.classList.contains(name))) return cur;
      }
      return null;
    },
  };
  return el;
}

test("a click on a plain control inside the app shell is not an action target", () => {
  // The shell carries data-tab so CSS can theme by tab; it must never act as a tab button.
  const shell = node(["fa-app-shell", "tabby"]);
  const checkbox = node(["checkbox"], node(["label"], shell));
  assert.equal(clickTarget(checkbox, ".tabby, .act"), null);
});

test("a click inside a real action still resolves to that action", () => {
  const shell = node(["fa-app-shell", "tabby"]);
  const button = node(["act"], shell);
  const icon = node(["icon"], button);
  assert.equal(clickTarget(icon, ".tabby, .act"), button);
});

test("a tab button that is not the shell still resolves", () => {
  const shell = node(["fa-app-shell"]);
  const tab = node(["tabby"], shell);
  assert.equal(clickTarget(node([], tab), ".tabby"), tab);
});

test("the app click handler resolves its target through clickTarget", () => {
  const main = read("app-main.js");
  assert.match(main, /import \{ clickTarget \} from "\.\/click-target\.js"/);
  assert.match(main, /clickTarget\(event\.target, '\[data-action="remove-project"\]/);
});
