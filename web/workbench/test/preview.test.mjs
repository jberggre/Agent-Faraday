import test from "node:test";
import assert from "node:assert/strict";

import { renderPreview, renderShell } from "../app-shell.js";

test("the preview frame is sandboxed to scripts only and never gets the App's origin", () => {
  const html = renderPreview({ found: true, entry: "index.html", html: '<p onclick="x">"hi"</p>', skipped: [] }, true);
  assert.match(html, /sandbox="allow-scripts"/);
  assert.doesNotMatch(html, /allow-same-origin/);
  assert.match(html, /referrerpolicy="no-referrer"/);
  assert.match(html, /srcdoc="&lt;p onclick=&quot;x&quot;&gt;&quot;hi&quot;&lt;\/p&gt;"/);
});

test("the preview says what is missing instead of showing an empty frame", () => {
  assert.match(renderPreview(null, false), /Open a project/);
  assert.match(renderPreview(null, true), /Loading/);
  assert.match(renderPreview({ found: false }, true), /No web page yet/);
  assert.match(renderPreview({ error: "The preview is unavailable: x" }, true), /unavailable/);
  assert.doesNotMatch(renderPreview({ found: false }, true), /<iframe/);
  assert.match(renderPreview({ found: true, entry: "i.html", html: "", skipped: ["big.png (too large)"] }, true), /Not shown: big.png/);
});

test("the side panel switches between Changes and Preview", () => {
  const route = { tab: "build", project: "/work/p" };
  const changes = renderShell({ route, sideTab: "changes" });
  const preview = renderShell({ route, sideTab: "preview", preview: { found: false } });
  assert.match(changes, /data-side="preview"/);
  assert.doesNotMatch(changes, /<iframe class="fa-app-preview"/);
  assert.match(preview, /No web page yet/);
  assert.match(preview, /aria-selected="true"/);
});
