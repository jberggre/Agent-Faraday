import test from "node:test";
import assert from "node:assert/strict";

import {
  contextPromptLines,
  projectFilePickerKey,
  renderBuildPanel,
} from "../app-chat.js";

test("context items render escaped removable chips and an Add context menu", () => {
  const html = renderBuildPanel({
    project: { name: "Project", path: "/work/project" },
    contextItems: [
      { id: "file-1", type: "file", path: ".faraday_attachments/<notes>.txt" },
      { id: "note-1", type: "note", text: '<img src=x onerror="bad">' },
    ],
    contextMenuOpen: true,
  });

  assert.match(html, /data-action="add-context"/);
  assert.match(html, /Upload a file/);
  assert.match(html, /Pick a project file/);
  assert.match(html, /Paste a link/);
  assert.match(html, /Write a note/);
  assert.match(html, /&lt;notes&gt;\.txt/);
  assert.match(html, /&lt;img src=x onerror=&quot;bad&quot;&gt;/);
  assert.equal((html.match(/data-action="remove-context-item"/g) || []).length, 2);
  assert.doesNotMatch(html, /<img src=x/);
});

test("context items become the expected prompt lines", () => {
  assert.deepEqual(
    contextPromptLines([
      { type: "file", path: ".faraday_attachments/brief.md" },
      { type: "project", path: "src/app.js" },
      { type: "link", url: "https://example.test/a" },
      { type: "note", text: "Keep it simple\nand readable" },
    ]),
    [
      "[Attached file: .faraday_attachments/brief.md — read it with fs_read]",
      "[Project file: src/app.js]",
      "[Link: https://example.test/a — fetch it with web_fetch]",
      "[Note: Keep it simple\nand readable]",
    ],
  );
});

test("project-file picker handles navigation, selection, and dismissal keys", () => {
  assert.deepEqual(projectFilePickerKey("ArrowDown", 0, 3), {
    handled: true,
    action: "move",
    selectedIndex: 1,
  });
  assert.deepEqual(projectFilePickerKey("ArrowUp", 0, 3), {
    handled: true,
    action: "move",
    selectedIndex: 2,
  });
  assert.equal(projectFilePickerKey("Enter", 1, 3).action, "select");
  assert.equal(projectFilePickerKey("Escape", 1, 3).action, "close");
  assert.equal(projectFilePickerKey("Enter", 0, 0).handled, false);
});
