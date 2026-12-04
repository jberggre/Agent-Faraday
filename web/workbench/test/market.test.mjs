import test from "node:test";
import assert from "node:assert/strict";

import { filterMarketRows, renderMarket } from "../views/market.js";

// This fixture follows the docs: "Warnings inform only; they do not claim the skill is
// safe, and a clean scan is not an approval."
function row(index, overrides = {}) {
  return {
    name: `skill-${index}`,
    source: index % 2 ? "claude" : "faraday",
    description: `Procedure ${index}`,
    ok: true,
    warnings: [],
    status: "missing",
    changed: false,
    enabled: false,
    send_along: false,
    tool_states: [{ tool: "claude", state: index % 2 ? "shared" : "missing" }],
    ...overrides,
  };
}

test("market screen escapes skill text and shows review before enable", () => {
  const html = renderMarket({
    found: [row(1, { name: '<img src=x onerror="run()">', description: '<script>run()</script>' })],
    enabled: [],
    preview: {
      name: '<img src=x onerror="run()">',
      body: '<svg onload="run()">',
      digest: "hash",
      warnings: ["<iframe>"],
    },
  });
  assert.match(html, /&lt;img src=x onerror=&quot;run\(\)&quot;&gt;/);
  assert.match(html, /&lt;script&gt;run\(\)&lt;\/script&gt;/);
  assert.match(html, /&lt;svg onload=&quot;run\(\)&quot;&gt;/);
  assert.match(html, /Turn on/);
  assert.doesNotMatch(html, /<script>run\(\)<\/script>/);
});

test("market filters source and tool state and bounds a long list", () => {
  const rows = Array.from({ length: 2000 }, (_, index) => row(index));
  const filtered = filterMarketRows(rows, {
    query: "skill-19",
    source: "claude",
    tool: "shared",
  });
  assert.ok(filtered.length > 0 && filtered.length < rows.length);
  assert.ok(filtered.every((item) => item.source === "claude"));
  assert.ok(filtered.every((item) => item.tool_states.some((tool) => tool.state === "shared")));
  const html = renderMarket({ found: rows, enabled: [] });
  assert.match(html, /2000 skills/);
  assert.ok((html.match(/class="fa-market-item"/g) || []).length <= 8 * 7);
  assert.match(html, /Show \d+ more/);
  assert.match(renderMarket({ found: rows, enabled: [], selected: "faraday:skill-0" }), /No sharing status yet/);
});

test("changed installed skill explains that the approved files differ", () => {
  const html = renderMarket({
    found: [],
    enabled: [row(1, { changed: true, installed: true, enabled: false })],
    selected: "faraday:skill-1",
  });
  assert.match(html, /changed since it was approved/i);
  assert.match(html, /Scan changes/);
});

test("installed skills expose turn-off and managed share controls", () => {
  const html = renderMarket({
    found: [],
    enabled: [row(3, { installed: true, approved: true, enabled: true })],
    shared: [
      { skill: "skill-3", tool: "claude", state: "shared" },
      { skill: "skill-3", tool: "gemini", state: "unverified" },
    ],
    selected: "faraday:skill-3",
  });
  assert.match(html, /Turn off/);
  assert.match(html, /Stop sharing/);
  assert.match(html, /Share with agents/);
  assert.match(html, /Works with claude/);
  assert.match(html, /Not checked: gemini/);
});
