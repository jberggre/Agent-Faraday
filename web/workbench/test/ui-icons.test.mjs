import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

import { icon } from "../ui.js";

test("icon() returns a self-contained inline svg", () => {
  const svg = icon("check");

  assert.match(svg, /^<svg class="fw-icon"/);
  assert.match(svg, /viewBox="0 0 16 16"/);
  assert.match(svg, /aria-hidden="true"/);
  assert.doesNotMatch(svg, /https?:|cdnjs|font-awesome|fa-solid/i);
});

test("icon() covers the common names and falls back to a dot", () => {
  for (const name of [
    "check",
    "xmark",
    "triangle-exclamation",
    "circle-info",
    "gear",
    "robot",
    "bolt",
    "folder",
  ]) {
    assert.match(icon(name), /<svg/, name);
  }

  const fallback = icon("not-a-real-icon");
  assert.match(fallback, /<svg/);
  assert.match(fallback, /<circle/);
});

test("index.html loads no external icon stylesheet", async () => {
  const html = await readFile(new URL("../index.html", import.meta.url), "utf8");

  assert.doesNotMatch(html, /cdnjs/i);
  assert.doesNotMatch(html, /font-awesome/i);
});
