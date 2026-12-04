import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { renderNav } from "../components/nav.js";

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

test("the workbench nav links back to the App and Live Voice, and keeps aria-labels when collapsed", () => {
  const html = renderNav({});
  assert.ok(html.includes('href="/faraday/app.html"'));
  assert.ok(html.includes('href="/faraday/live.html"'));
  assert.doesNotMatch(html, /href="\/"[^>]*>.*Main App/);

  const collapsed = renderNav({ collapsed: true });
  assert.match(collapsed, /fw-sidebar is-collapsed/);
  assert.match(collapsed, /fw-sidebar-toggle[^>]*aria-label="Expand sidebar"/);
  assert.match(collapsed, /data-hash="#\/customize"[^>]*aria-label="Customize"/);
  assert.match(collapsed, /href="\/faraday\/app\.html"[^>]*aria-label="Main App"/);
  assert.match(collapsed, /href="\/faraday\/live\.html"[^>]*aria-label="Live Voice"/);
  const links = [...collapsed.matchAll(/<a\b[^>]*class="fw-nav-link[^"]*"[^>]*>|<button\b[^>]*class="fw-nav-link[^"]*"[^>]*>/g)];
  assert.ok(links.length > 0);
  for (const [tag] of links) {
    assert.match(tag, /\baria-label="[^"]+"/);
  }
});
