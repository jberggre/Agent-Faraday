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
  assert.match(renderPreview(null, false), /Start building a website or app/);
  assert.match(renderPreview(null, true), /Loading/);
  assert.match(renderPreview({ found: false }, true), /No web page yet/);
  assert.match(renderPreview({ error: "The preview is unavailable: x" }, true), /unavailable/);
  assert.doesNotMatch(renderPreview({ found: false }, true), /<iframe/);
  assert.match(renderPreview({ found: true, entry: "i.html", html: "", skipped: ["big.png (too large)"] }, true), /Not shown: big.png/);
});

test("the side panel switches between Changes and Preview", () => {
  const route = { tab: "build", project: "/work/p" };
  const changes = renderShell({ route, sideTab: "changes", drawerOpen: true });
  const preview = renderShell({ route, sideTab: "preview", drawerOpen: true, preview: { found: false } });
  assert.match(changes, /data-side="preview"/);
  assert.doesNotMatch(changes, /<iframe class="fa-app-preview"/);
  assert.match(preview, /No web page yet/);
  assert.match(preview, /aria-selected="true"/);
});

test("preview errors render an Ask Faraday fix action", () => {
  const html = renderPreview({ ok: false, found: false, error: "The build failed" }, true);
  assert.match(html, /The build failed/);
  assert.match(html, /data-action="fix-preview-error"/);
  assert.match(html, /Ask Faraday to fix this/);
  assert.doesNotMatch(html, /<iframe/);
});

test("detected dev servers are shown without a static page", () => {
  const node = renderPreview({
    ok: true,
    found: false,
    dev_server: { kind: "node", command: "npm run dev", entry: "package.json" },
    note: "Run `npm run dev` to start the preview.",
  }, true);
  assert.match(node, /Dev server detected/);
  assert.match(node, /package\.json/);
  assert.match(node, /npm run dev/);
  assert.doesNotMatch(node, /<iframe/);

  const python = renderPreview({
    ok: true,
    found: false,
    dev_server: { kind: "python", command: "python app.py", entry: "app.py" },
  }, true);
  assert.match(python, /app\.py/);
  assert.match(python, /python app\.py/);
});

const preview = { found: true, entry: "index.html", html: "<p>hi</p>", skipped: [] };

test("preview size buttons mark the chosen size", () => {
  const html = renderPreview(preview, true, { viewport: "mobile" });

  assert.ok(
    /<button[^>]*data-viewport="mobile"[^>]*aria-pressed="true"/.test(html),
    "mobile button should have aria-pressed=true",
  );
  assert.ok(
    /<button[^>]*data-viewport="desktop"[^>]*aria-pressed="false"/.test(html),
    "desktop button should have aria-pressed=false",
  );
  assert.ok(
    html.includes("data-action=\"set-viewport\""),
    "buttons should include data-action set-viewport",
  );
  assert.ok(
    /<div[^>]*class="fa-app-preview-frame"[^>]*data-viewport="mobile"/.test(html),
    "wrapper div should carry data-viewport=mobile",
  );

  // is-active appears exactly once
  assert.ok(html.split("is-active").length - 1 === 1, "is-active should appear exactly once");
});

test("an unknown size falls back to desktop", () => {
  const htmlHuge = renderPreview(preview, true, { viewport: "huge" });
  assert.ok(
    /<div[^>]*class="fa-app-preview-frame"[^>]*data-viewport="desktop"/.test(htmlHuge),
    "unknown size 'huge' should fall back to data-viewport=desktop",
  );

  const htmlDefault = renderPreview(preview, true);
  assert.ok(
    /<div[^>]*class="fa-app-preview-frame"[^>]*data-viewport="desktop"/.test(htmlDefault),
    "no third argument should also default to data-viewport=desktop",
  );
});
