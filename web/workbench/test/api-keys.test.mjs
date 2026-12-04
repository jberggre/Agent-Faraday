import assert from "node:assert/strict";
import test from "node:test";

import { renderApiKeys } from "../views/api-keys.js";

// ---------------------------------------------------------------------------
// Basic structure
// ---------------------------------------------------------------------------

test("renders the outer section with correct aria-label", () => {
  const html = renderApiKeys({ keys: [] });
  assert.match(html, /<section class="fa-keys"/);
  assert.match(html, /aria-label="API keys"/);
});

test("shows the heading and disclaimer text", () => {
  const html = renderApiKeys({ keys: [] });
  assert.match(html, /<h2>API keys<\/h2>/);
  assert.match(
    html,
    /Keys are kept in ~\/\.config\/faraday\/secrets\.env on this computer \(owner-only\)\. Faraday never shows them\./,
  );
});

test("renders the table with correct class", () => {
  const html = renderApiKeys({ keys: [] });
  assert.match(html, /<table class="fa-keys-table"/);
});

// ---------------------------------------------------------------------------
// Key rows — columns and words
// ---------------------------------------------------------------------------

test("key name appears in the first column", () => {
  const html = renderApiKeys({ keys: [{ name: "example_key", used_by: [], set: true, changed_at: "2025-01-01", last_used_ok: null }] });
  assert.match(html, />example_key</);
});

test("used-by labels appear in the second column", () => {
  const html = renderApiKeys({ keys: [{ name: "provider_key", used_by: ["builder", "review"], set: true, changed_at: "2025-01-01", last_used_ok: null }] });
  assert.match(html, /builder[^\u003c]*review/);
});

// ---------------------------------------------------------------------------
// Status column
// ---------------------------------------------------------------------------

test("shows 'Set' when the key is set", () => {
  const html = renderApiKeys({ keys: [{ name: "k", used_by: [], set: true, changed_at: null, last_used_ok: null }] });
  assert.match(html, />Set</);
});

test("shows 'Not set' when the key is not set", () => {
  const html = renderApiKeys({ keys: [{ name: "k", used_by: [], set: false, changed_at: null, last_used_ok: null }] });
  assert.match(html, />Not set</);
});

// ---------------------------------------------------------------------------
// Remove button only for set keys
// ---------------------------------------------------------------------------

test("shows the Remove button when key is set", () => {
  const html = renderApiKeys({ keys: [{ name: "k", used_by: [], set: true, changed_at: null, last_used_ok: null }] });
  assert.match(html, /data-action="key-remove" data-key="k"/);
});

test("does not show the Remove button when key is not set", () => {
  const html = renderApiKeys({ keys: [{ name: "k", used_by: [], set: false, changed_at: null, last_used_ok: null }] });
  assert.doesNotMatch(html, /data-action="key-remove"/);
});

// ---------------------------------------------------------------------------
// Edit form — no value attribute on input
// ---------------------------------------------------------------------------

test("editing key shows a form with data-action key-save", () => {
  const html = renderApiKeys({
    keys: [{ name: "k", used_by: [], set: true, changed_at: null, last_used_ok: null }],
    editing: "k",
  });
  assert.match(html, /data-action="key-save" data-key="k"/);
});

test("the password input has no value attribute", () => {
  const html = renderApiKeys({
    keys: [{ name: "k", used_by: [], set: true, changed_at: null, last_used_ok: null }],
    editing: "k",
  });
  assert.doesNotMatch(html, /value=/);
});

test("the edit form appears only for the editing key", () => {
  const html = renderApiKeys({
    keys: [
      { name: "a", used_by: [], set: true, changed_at: null, last_used_ok: null },
      { name: "b", used_by: [], set: true, changed_at: null, last_used_ok: null },
    ],
    editing: "a",
  });
  assert.match(html, /data-action="key-save" data-key="a"/);
  assert.doesNotMatch(html, /data-action="key-save" data-key="b"/);
});

// ---------------------------------------------------------------------------
// Remove confirmation — sentence names the key
// ---------------------------------------------------------------------------

test("confirmRemove shows the key name in the sentence", () => {
  const html = renderApiKeys({
    keys: [{ name: "example_key", used_by: [], set: true, changed_at: null, last_used_ok: null }],
    confirmRemove: "example_key",
  });
  assert.match(html, /Remove the example_key key\?/);
});

// ---------------------------------------------------------------------------
// Key log — order preserved
// ---------------------------------------------------------------------------

test("the log keeps the order it is given (newest first)", () => {
  const html = renderApiKeys({
    keys: [],
    log: [
      { at: "2025-03-01T10:00:00Z", name: "k1", action: "created" },
      { at: "2025-02-01T10:00:00Z", name: "k2", action: "removed" },
    ],
  });
  // k1 should appear before k2 in the HTML (ordered list)
  const firstLi = html.indexOf("<li>");
  const secondLi = html.indexOf("<li>", firstLi + 1);
  assert.ok(firstLi < secondLi, "first li must come before second li");
  assert.match(html, /\b\d{1,2} Mar 2025\b/);
  assert.match(html, /\b\d{1,2} Feb 2025\b/);
  assert.ok(html.indexOf("Mar 2025") < html.indexOf("Feb 2025"), "newest stays first");
});

test("empty log shows 'No changes yet.'", () => {
  const html = renderApiKeys({ keys: [], log: [] });
  assert.match(html, /No changes yet\./);
});

// ---------------------------------------------------------------------------
// Escaping — names and labels never raw
// ---------------------------------------------------------------------------

test("names are escaped (<b>x> never raw)", () => {
  const html = renderApiKeys({ keys: [{ name: "<b>x</b>", used_by: [], set: true, changed_at: null, last_used_ok: null }] });
  assert.doesNotMatch(html, /<b>x<\/b>/);
  assert.match(html, />&lt;b&gt;x&lt;\/b&gt;</);
});

test("used-by labels are escaped", () => {
  const html = renderApiKeys({ keys: [{ name: "k", used_by: ["<script>"], set: true, changed_at: null, last_used_ok: null }] });
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, />&lt;script&gt;</);
});

test("log entries are escaped", () => {
  const html = renderApiKeys({
    keys: [],
    log: [{ at: "<time>", name: "k", action: "<act>" }],
  });
  assert.doesNotMatch(html, /<time>/);
  assert.doesNotMatch(html, /<act>/);
});

// ---------------------------------------------------------------------------
// Error and notice
// ---------------------------------------------------------------------------

test("error shows in fa-keys-error paragraph", () => {
  const html = renderApiKeys({ keys: [], error: "fail" });
  assert.match(html, /class="fa-keys-error"/);
  assert.match(html, />fail</);
});

test("notice shows in fa-keys-notice paragraph", () => {
  const html = renderApiKeys({ keys: [], notice: "ok" });
  assert.match(html, /class="fa-keys-notice"/);
  assert.match(html, />ok</);
});

// ---------------------------------------------------------------------------
// Loading state
// ---------------------------------------------------------------------------

test("loaded false shows 'Loading keys.'", () => {
  const html = renderApiKeys({ keys: [], loaded: false });
  assert.match(html, />Loading keys\./);
});

// ---------------------------------------------------------------------------
// Hub rendering — assistants and tools show fa-keys, developer does not
// ---------------------------------------------------------------------------

import { renderConnectionsHub } from "../views/connections-hub.js";

test("assistants tab contains fa-keys", () => {
  const html = renderConnectionsHub({ activeTab: "assistants", apiKeys: { keys: [], log: [] }, keysError: "", keyEditing: "", keyConfirmRemove: "", keysNotice: "" });
  assert.match(html, /class="fa-keys"/);
});

test("tools tab contains fa-keys", () => {
  const html = renderConnectionsHub({ activeTab: "tools", apiKeys: { keys: [], log: [] }, keysError: "", keyEditing: "", keyConfirmRemove: "", keysNotice: "" });
  assert.match(html, /class="fa-keys"/);
});

test("developer tab does not contain fa-keys", () => {
  const html = renderConnectionsHub({ activeTab: "developer", showDevTools: true, apiKeys: null, keysError: "", keyEditing: "", keyConfirmRemove: "", keysNotice: "" });
  assert.doesNotMatch(html, /class="fa-keys"/);
});

// ---------------------------------------------------------------------------
// Every data-action="key-*" from api-keys.js is handled in app-main.js
// ---------------------------------------------------------------------------

import { readFileSync } from "node:fs";
const read = (name) => readFileSync(new URL(`../${name}`, import.meta.url), "utf8");

test("every key-* action drawn by api-keys.js is handled in app-main.js", () => {
  const apiKeysMarkup = read("views/api-keys.js");
  const drawn = new Set([
    ...apiKeysMarkup.matchAll(/data-action="(key-[a-z-]+)"/g),
  ].map((m) => m[1]));

  const main = read("app-main.js");
  // Actions handled via click (dataset.action === "...") or form submit (form?.dataset.action === "...")
  const clickHandled = new Set([
    ...main.matchAll(/dataset\.action === "(key-[a-z-]+)"/g),
  ].map((m) => m[1]));
  const submitHandled = new Set([
    ...main.matchAll(/form\?\.dataset\.action === "(key-[a-z-]+)"/g),
  ].map((m) => m[1]));
  const allHandled = new Set([...clickHandled, ...submitHandled]);

  const dead = [...drawn].filter((name) => !allHandled.has(name));
  assert.deepEqual(dead, []);
});

// ---------------------------------------------------------------------------
// Password field is cleared after save (static check)
// ---------------------------------------------------------------------------

test("key-save handler calls form.reset()", () => {
  const main = read("app-main.js");
  // Find the key-save block and verify it contains form.reset()
  const keySaveBlock = main.match(/if \(form\?\.dataset\.action === "key-save"\)[\s\S]*?api\.post\([\s\S]*?\}\);[\s\S]*?return;[\s\S]*?\}/);
  assert.ok(keySaveBlock, "key-save handler should exist");
  assert.match(keySaveBlock[0], /form\.reset\(\)/);
});

test("the shell passes the loaded keys to the Connections page, on both tabs", async () => {
  const { renderShell } = await import("../app-shell.js");
  const apiKeys = {
    keys: [{ name: "DEEPSEEK_API_KEY", used_by: ["DeepSeek (chat model)"], set: true, changed_at: null, last_used_ok: null }],
    log: [{ at: "2026-12-03T10:00:00Z", name: "DEEPSEEK_API_KEY", action: "added" }],
  };
  for (const connectionsTab of ["assistants", "tools"]) {
    const html = renderShell({ route: { tab: "connections", project: "" }, connectionsTab, projects: [], apiKeys, keysNotice: "Saved." });
    assert.match(html, /DEEPSEEK_API_KEY/, connectionsTab);
    assert.match(html, /Saved\./, connectionsTab);
    assert.match(html, /DEEPSEEK_API_KEY\s+added|added/, connectionsTab);
  }
  const loading = renderShell({ route: { tab: "connections", project: "" }, connectionsTab: "assistants", projects: [], apiKeys: null });
  assert.match(loading, /Loading keys/);
});

test("loading the keys redraws the page", async () => {
  const { readFileSync } = await import("node:fs");
  const main = readFileSync(new URL("../app-main.js", import.meta.url), "utf8");
  const body = main.match(/async function loadApiKeys\(\) \{[\s\S]*?\n\}\n/)[0];
  assert.match(body, /render\(\)/);
});

test("times read as a person writes them, not as raw ISO text, in the table and the log", () => {
  const html = renderApiKeys({
    keys: [{ name: "K", used_by: ["A"], set: true, changed_at: "2026-12-03T21:42:13.035782+00:00", last_used_ok: "2026-12-03T22:00:00+00:00" }],
    log: [{ at: "2026-12-03T21:42:13.035782+00:00", name: "K", action: "added" }],
  });
  assert.doesNotMatch(html, /T21:42|\+00:00/);
  assert.match(html, /\b\d{1,2} Dec 2026\b/);
});

test("the status and action columns do not wrap and the last column has a heading", () => {
  const html = renderApiKeys({ keys: [{ name: "K", used_by: [], set: false, changed_at: null, last_used_ok: null }] });
  assert.match(html, /<th>Actions<\/th>/);
  assert.match(html, /class="fa-keys-status"/);
});

test("on a phone each key becomes a stacked card: cells carry their column names", async () => {
  const html = renderApiKeys({ keys: [{ name: "K", used_by: ["A"], set: true, changed_at: null, last_used_ok: null }] });
  for (const label of ["Key", "Used by", "Status", "Last changed", "Last worked"]) assert.match(html, new RegExp(`<td[^>]*data-label="${label}"`));
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../app.css", import.meta.url), "utf8");
  const block = css.slice(css.indexOf("/* ── API keys panel"));
  assert.match(block, /max-width: 720px\) \{[\s\S]*\.fa-keys-table tr \{\s*display: grid/);
  assert.match(block, /attr\(data-label\)/);
});
