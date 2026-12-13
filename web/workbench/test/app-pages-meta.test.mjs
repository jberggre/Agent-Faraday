import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const description = /<meta name="description" content="Local-first AI coding agent workbench/;

test("each page says what Faraday is", () => {
  const pages = [
    readFileSync(new URL("../app.html", import.meta.url), "utf8"),
    readFileSync(new URL("../index.html", import.meta.url), "utf8"),
    readFileSync(new URL("../live.html", import.meta.url), "utf8"),
  ];
  for (const page of pages) {
    assert.match(page, description);
  }
});
