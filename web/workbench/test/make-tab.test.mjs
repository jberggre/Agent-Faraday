import test from "node:test";
import assert from "node:assert/strict";
import { renderMakeTab } from "../components/make-tab.js";

test("renderMakeTab renders empty state and editable output cards with preview", () => {
  const empty = renderMakeTab({ outputs: [] });
  assert.match(empty, /Make/i);
  assert.match(empty, /No outputs yet/i);

  const html = renderMakeTab({
    outputs: [
      { id: "out-1", kind: "brief", title: "Morning Brief", content: "# Hello\nWorld", version: 2 },
      { id: "out-2", kind: "draft", title: "Client Email", content: "Hi team,", version: 1 },
    ],
    selectedId: "out-1",
    previewHtml: "<h1>Hello</h1><p>World</p>",
    revisions: [{ version: 1, saved_at: "2026-12-04T10:00:00Z" }],
  });
  assert.match(html, /Morning Brief/);
  assert.match(html, /Client Email/);
  assert.match(html, /<textarea/);
  assert.match(html, /data-action="make-save"/);
  assert.match(html, /v2/);
});
