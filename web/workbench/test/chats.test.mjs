import test from "node:test";
import assert from "node:assert/strict";

import { chatKey, isChatKey, chatIdOf, chatTitle, renderChatRows, chatRoute, chatHashId } from "../components/chats.js";
import { appRouteHash, parseAppRoute, renderShell } from "../app-shell.js";

test("a chat key never looks like a project path", () => {
  const key = chatKey("chat-abc123");
  assert.equal(key, "chat:chat-abc123");
  assert.equal(isChatKey(key), true);
  assert.equal(chatIdOf(key), "chat-abc123");
  assert.equal(isChatKey("/home/owner/project"), false);
  assert.equal(isChatKey(""), false);
  assert.equal(chatIdOf("/home/owner/project"), "");
});

test("chat titles fall back to a plain label", () => {
  assert.equal(chatTitle({ title: "Plan the launch" }), "Plan the launch");
  assert.equal(chatTitle({ title: "  " }), "New chat");
  assert.equal(chatTitle(null), "New chat");
});

test("chat routes round-trip through the hash", () => {
  const route = chatRoute("chat-abc123");
  assert.deepEqual(route, { tab: "build", project: "chat:chat-abc123" });
  const hash = appRouteHash(route);
  assert.equal(hash, "#/chat/chat-abc123");
  assert.deepEqual(parseAppRoute(hash), route);
  assert.equal(chatHashId("#/chat/chat-abc123"), "chat-abc123");
  assert.deepEqual(parseAppRoute("#/chat/%25bad"), { tab: "build", project: "" });
  assert.deepEqual(parseAppRoute("#/chat/"), { tab: "build", project: "" });
});

test("renderChatRows lists chats with a project tag and marks the active one", () => {
  const html = renderChatRows(
    [
      { id: "a1", title: "First idea", project: "" },
      { id: "b2", title: "Site <copy>", project: "/work/site" },
    ],
    { activeKey: "chat:a1", projects: [{ path: "/work/site", name: "Site" }] },
  );
  assert.match(html, /data-chat-id="a1"[^>]*>/);
  assert.match(html, /class="fa-chat-item is-active" data-chat-id="a1"/);
  assert.match(html, /Site &lt;copy&gt;/);
  assert.match(html, /fa-chat-project-tag[^>]*>Site</);
  assert.match(html, /data-action="move-chat" data-chat-id="a1"/);
  assert.match(html, /data-action="remove-chat" data-chat-id="a1"/);
});

test("the sidebar has separate Chats and Projects sections", () => {
  const html = renderShell({
    route: { tab: "build", project: "" },
    projects: [{ name: "Site", path: "/work/site", exists: true }],
    chats: [{ id: "a1", title: "First idea", project: "" }],
  });
  assert.match(html, /<span>Chats<\/span>/);
  assert.match(html, /<span>Projects<\/span>/);
  assert.match(html, /data-chat-id="a1"/);
  assert.doesNotMatch(html, /create your first project automatically/);
  assert.match(html, /data-action="new-project-chat" data-path="\/work\/site"/);
});

test("a chat route shows the chat title and no project workspace bar", () => {
  const html = renderShell({
    route: { tab: "build", project: "chat:a1" },
    projects: [],
    chats: [{ id: "a1", title: "First idea", project: "" }],
  });
  assert.match(html, /<strong class="fa-app-project-title">First idea<\/strong>/);
  assert.doesNotMatch(html, /fa-wb-/);
});

test("the sidebar chat button does not reuse the class of the main chat column", async () => {
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../app-nav.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /^\.fa-app-chat\b(?!-)/m);
});
