import test from "node:test";
import assert from "node:assert/strict";

import {
  createChatController,
  filterChats,
  renderChatRows,
  renderChatSearch,
} from "../components/chats.js";
import { renderShell } from "../app-shell.js";

test("filterChats filters chats by title case-insensitively", () => {
  const chats = [
    { id: "a1", title: "Pricing audit", project: "" },
    { id: "b2", title: "Landing page", project: "/work/site" },
    { id: "c3", title: "Tax prep", project: "" },
  ];
  assert.deepEqual(filterChats(chats, "").map((c) => c.id), ["a1", "b2", "c3"]);
  assert.deepEqual(filterChats(chats, "land").map((c) => c.id), ["b2"]);
  assert.deepEqual(filterChats(chats, "PRICING").map((c) => c.id), ["a1"]);
});

test("renderChatSearch and renderChatRows render search input, rename button, inline rename form, and trash button", () => {
  const searchHtml = renderChatSearch("audit");
  assert.match(searchHtml, /data-chat-search/);
  assert.match(searchHtml, /value="audit"/);

  const normalHtml = renderChatRows(
    [{ id: "a1", title: "Pricing audit", project: "" }],
    { activeKey: "chat:a1", projects: [] },
  );
  assert.match(normalHtml, /data-action="rename-chat" data-chat-id="a1"/);
  assert.match(normalHtml, /data-action="remove-chat" data-chat-id="a1"/);

  const renamingHtml = renderChatRows(
    [{ id: "a1", title: "Pricing audit", project: "" }],
    { activeKey: "chat:a1", projects: [], renamingId: "a1", renameValue: "Q4 Pricing" },
  );
  assert.match(renamingHtml, /data-chat-rename-input/);
  assert.match(renamingHtml, /value="Q4 Pricing"/);
  assert.match(renamingHtml, /data-action="rename-chat-save" data-chat-id="a1"/);
  assert.match(renamingHtml, /data-action="rename-chat-cancel"/);
});

test("renderShell includes chat search input and filters sidebar chats by chatQuery", () => {
  const html = renderShell({
    route: { tab: "build", project: "" },
    chats: [
      { id: "a1", title: "Pricing audit", project: "" },
      { id: "b2", title: "Landing page", project: "" },
    ],
    chatQuery: "Pricing",
  });
  assert.match(html, /data-chat-search/);
  assert.match(html, /Pricing audit/);
  assert.doesNotMatch(html, /Landing page/);
});

test("chatController renames, trashes with confirmation, and searches past conversations", async () => {
  const posts = [];
  const gets = [];
  let renders = 0;
  const navigated = [];
  const state = {
    route: { tab: "build", project: "chat:a1" },
    chats: [{ id: "a1", title: "Old title", session_id: "sess-1", project: "" }],
    chatQuery: "",
    chatSearchResults: [],
    chatRenameId: "",
    chatRenameValue: "",
    errors: { chat: "" },
  };
  const api = {
    async get(path, params) {
      gets.push({ path, params });
      return { conversations: [{ session_id: "sess-9", title: "Old invoice thread", updated_at: "2026-12-01T10:00:00Z" }] };
    },
    async post(path, body) {
      posts.push({ path, body });
      if (path === "/workbench/chats/update") {
        return { chats: [{ id: "a1", title: body.title, session_id: "sess-1", project: "" }] };
      }
      if (path === "/workbench/chats/remove") {
        return { chats: [] };
      }
      return { ok: true };
    },
  };
  const ctl = createChatController({
    state,
    api,
    render: () => { renders += 1; },
    navigate: (route) => { navigated.push(route); },
    confirm: () => true,
  });

  await ctl.rename("a1", "New title");
  assert.equal(state.chats[0].title, "New title");
  assert.ok(posts.some((p) => p.path === "/workbench/chats/update" && p.body.title === "New title"));
  assert.ok(posts.some((p) => p.path === "/workbench/conversations/sess-1/rename" && p.body.title === "New title"));

  await ctl.search("invoice");
  assert.equal(state.chatQuery, "invoice");
  assert.ok(gets.some((g) => g.path === "/workbench/conversations" && g.params?.q === "invoice"));
  assert.equal(state.chatSearchResults.length, 1);
  assert.equal(state.chatSearchResults[0].session_id, "sess-9");

  await ctl.remove("a1");
  assert.equal(state.chats.length, 0);
  assert.ok(posts.some((p) => p.path === "/workbench/chats/remove" && p.body.id === "a1"));
  assert.ok(posts.some((p) => p.path === "/workbench/conversations/sess-1/trash" && p.body.confirm === "sess-1"));
  assert.deepEqual(navigated.at(-1), { tab: "build", project: "" });
  assert.ok(renders >= 3);
});

test("chatController does not trash when confirmation is declined", async () => {
  const posts = [];
  const state = {
    route: { tab: "build", project: "chat:a1" },
    chats: [{ id: "a1", title: "Keep me", session_id: "sess-1", project: "" }],
    errors: { chat: "" },
  };
  const api = {
    async post(path, body) {
      posts.push({ path, body });
      return { chats: [] };
    },
  };
  const ctl = createChatController({
    state,
    api,
    render: () => {},
    navigate: () => {},
    confirm: () => false,
  });

  await ctl.remove("a1");
  assert.equal(posts.length, 0);
  assert.equal(state.chats.length, 1);
});

test("chatController onClick saves inline rename without relying on global root and ignores clicks inside rename input", async () => {
  const posts = [];
  const navigated = [];
  const state = {
    route: { tab: "build", project: "chat:a1" },
    chats: [{ id: "a1", title: "Draft", project: "" }],
    chatRenameId: "a1",
    chatRenameValue: "Final Title",
    errors: { chat: "" },
  };
  const api = {
    async post(path, body) {
      posts.push({ path, body });
      return { chats: [{ id: "a1", title: body.title, project: "" }] };
    },
  };
  const ctl = createChatController({ state, api, render: () => {}, navigate: (r) => navigated.push(r) });

  // Clicking the rename input itself must not navigate away.
  const inputTarget = { dataset: { chatRenameInput: "", chatId: "a1" }, closest: () => inputTarget };
  assert.equal(ctl.onClick({ target: inputTarget }), false);
  assert.equal(navigated.length, 0);

  // Clicking Save reads the input inside .fa-chat-rename (or state.chatRenameValue) without ReferenceError.
  const saveTarget = {
    dataset: { action: "rename-chat-save", chatId: "a1" },
    closest: (sel) => (sel === ".fa-chat-rename" ? { querySelector: () => ({ value: "Renamed via DOM" }) } : saveTarget),
  };
  assert.equal(ctl.onClick({ target: saveTarget }), true);
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(posts.some((p) => p.path === "/workbench/chats/update" && p.body.title === "Renamed via DOM"));
});
