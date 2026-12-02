import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

import { renderShell } from "../app-shell.js";
import { renderBuildPanel } from "../app-chat.js";

test("changed files are clickable and inline diffs escape and style lines", () => {
  const html = renderShell({
    route: { tab: "build", project: "/work/project" },
    projects: [{ name: "Project", path: "/work/project", exists: true }],
    turns: [{ id: "run-1", files: ["src/<unsafe>.js"] }],
    activeDiff: {
      file: "src/<unsafe>.js",
      diff: "+<b>added</b>\n-removed\n@@ hunk @@",
    },
  });
  assert.match(html, /data-action="inspect-diff" data-file="src\/&lt;unsafe&gt;\.js"/);
  assert.match(html, /data-action="close-diff"/);
  assert.match(html, /fa-app-diff-add"><code|fa-app-diff-add">/);
  assert.match(html, /&lt;b&gt;added&lt;\/b&gt;/);
  assert.ok(!html.includes("+<b>added</b>"));
});

test("composer renders image attach controls and attachment chips", () => {
  const html = renderBuildPanel({
    project: { name: "Project", path: "/work/project" },
    attachedImages: [{ name: "shot.png", path: ".faraday_attachments/shot.png" }],
    contextMenuOpen: true,
  });
  assert.match(html, /type="file" accept="image\/png,image\/jpeg,image\/webp" data-action="attach-file"/);
  assert.match(html, /data-action="attach-image"/);
  assert.match(html, /fa-app-attachment-chip/);
  assert.match(html, /data-action="remove-attachment"/);
});

test("main app wires paste, upload, diff actions, and removal confirmation", async () => {
  const source = await readFile(new URL("../app-main.js", import.meta.url), "utf8");
  assert.match(source, /addEventListener\("paste"/);
  assert.match(source, /\/workbench\/projects\/attach/);
  assert.match(source, /inspect-diff/);
  assert.match(source, /close-diff/);
  assert.match(source, /globalThis\.confirm/);
  assert.match(source, /\[Attached image: \$\{item\.path\} — inspect with fs_view_image\]/);
});
