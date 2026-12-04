/* Chats are light standalone threads. They have their own key space so a chat
 * is never mistaken for a project folder: "chat:<id>" instead of a path.
 */
import { escapeAttr, escapeHtml, icon } from "../ui.js";

const PREFIX = "chat:";
const ID_PATTERN = /^[A-Za-z0-9_-]{1,120}$/;

export function chatKey(id) {
  return `${PREFIX}${String(id || "")}`;
}

export function isChatKey(value) {
  const text = String(value || "");
  return text.startsWith(PREFIX) && ID_PATTERN.test(text.slice(PREFIX.length));
}

export function chatIdOf(value) {
  return isChatKey(value) ? String(value).slice(PREFIX.length) : "";
}

export function chatTitle(chat) {
  const title = String(chat?.title || "").trim();
  return title || "New chat";
}

export function chatRoute(id) {
  return { tab: "build", project: chatKey(id) };
}

/** The chat id in a `#/chat/<id>` hash, or "" when the hash is not one. */
export function chatHashId(hash = "") {
  const match = String(hash || "").replace(/^#/, "").match(/^\/chat\/([^/]+)$/);
  if (!match) return "";
  let id = "";
  try {
    id = decodeURIComponent(match[1]);
  } catch {
    return "";
  }
  return ID_PATTERN.test(id) ? id : "";
}

export function chatHash(key) {
  return `#/chat/${encodeURIComponent(chatIdOf(key))}`;
}

export function renderChatRows(chats, { activeKey = "", projects = [] } = {}) {
  const list = Array.isArray(chats) ? chats : [];
  if (!list.length) return '<p class="fa-app-project-empty">Nothing here yet. Start a chat from the box on the right.</p>';
  return list.map((chat) => {
    const id = String(chat?.id ?? "");
    const active = activeKey === chatKey(id);
    const owner = chat?.project ? projects.find((item) => item?.path === chat.project) : null;
    const tag = chat?.project
      ? `<span class="fa-chat-project-tag">${escapeHtml(String(owner?.name || chat.project.split("/").pop() || "Project"))}</span>`
      : "";
    return `<div class="fa-app-project-row fa-app-chat-row">
      <button type="button" class="fa-chat-item${active ? " is-active" : ""}" data-chat-id="${escapeAttr(id)}" title="${escapeAttr(chatTitle(chat))}">
        ${icon("chat")}
        <span class="fa-app-project-name">${escapeHtml(chatTitle(chat))}</span>
        ${tag}
      </button>
      <button type="button" class="fa-app-chat-action" data-action="move-chat" data-chat-id="${escapeAttr(id)}" aria-label="Move ${escapeAttr(chatTitle(chat))} into a project" title="Move into a project">${icon("folder")}</button>
      <button type="button" class="fa-app-project-remove" data-action="remove-chat" data-chat-id="${escapeAttr(id)}" aria-label="Delete ${escapeAttr(chatTitle(chat))}">×</button>
    </div>`;
  }).join("");
}

/** The move menu: one button per project the chat could join. */
export function renderMoveMenu(chat, projects) {
  const list = (Array.isArray(projects) ? projects : []).filter((item) => item?.path);
  if (!chat) return "";
  const rows = list.length
    ? list.map((item) => `<button type="button" class="fa-chat-move-option${chat.project === item.path ? " is-active" : ""}" data-action="move-chat-to" data-chat-id="${escapeAttr(String(chat.id))}" data-path="${escapeAttr(String(item.path))}">${icon("folder")} <span>${escapeHtml(String(item.name || item.path))}</span></button>`).join("")
    : '<p class="fa-app-project-empty">No projects yet. Use Add project first.</p>';
  return `<div class="fa-chat-move-menu" role="menu" aria-label="Move this chat into a project">
    <strong>Move into a project</strong>${rows}
    <button type="button" class="fa-app-secondary" data-action="move-chat-close">Cancel</button>
  </div>`;
}

/** State and requests for chats; app-main owns the rendering and the router. */
export function createChatController({ state, api, render, navigate, describe = String }) {
  const scratch = {};

  function find(id) {
    return (Array.isArray(state.chats) ? state.chats : []).find((item) => String(item?.id) === String(id)) || null;
  }

  async function load() {
    try {
      const payload = await api.get("/workbench/chats");
      if (Array.isArray(payload?.chats)) state.chats = payload.chats;
    } catch {
      // The list is a convenience; the chat box still works without it.
    }
    render();
  }

  function adopt(payload) {
    if (Array.isArray(payload?.chats)) state.chats = payload.chats;
  }

  /** Start a chat. Only a row is written: no project, no folder. */
  async function create(title = "") {
    const payload = await api.post("/workbench/chats/create", title ? { title } : {});
    adopt(payload);
    const id = String(payload?.created?.id || "");
    if (!id) throw new Error("Faraday could not start the chat.");
    return chatKey(id);
  }

  /** The folder a run for this key uses: the chat's project when it has one, else its private scratch folder. */
  async function workspaceOf(key) {
    const id = chatIdOf(key);
    if (!id) return String(key || "");
    const chat = find(id);
    if (chat?.project) return String(chat.project);
    if (scratch[id]) return scratch[id];
    const payload = await api.post("/workbench/chats/workspace", { id });
    const path = String(payload?.workspace || "");
    if (!path) throw new Error("Faraday could not prepare the chat.");
    scratch[id] = path;
    return path;
  }

  /** The folder when it is already known without asking, else "". */
  function knownWorkspace(key) {
    const id = chatIdOf(key);
    if (!id) return String(key || "");
    return String(find(id)?.project || scratch[id] || "");
  }

  /** The project a chat was moved into, or "" for a chat on its own. */
  function projectOf(key) {
    return String(find(chatIdOf(key))?.project || "");
  }

  async function remember(key, fields) {
    const id = chatIdOf(key);
    if (!id) return;
    try {
      adopt(await api.post("/workbench/chats/update", { id, ...fields }));
    } catch {
      // Remembering the title is best effort; the run itself already started.
    }
  }

  async function move(id, project) {
    try {
      adopt(await api.post("/workbench/chats/move", { id, project }));
      state.errors.chat = "";
    } catch (error) {
      state.errors.chat = describe(error);
    }
    state.chatMoveId = "";
    render();
  }

  async function remove(id) {
    try {
      adopt(await api.post("/workbench/chats/remove", { id }));
    } catch (error) {
      state.errors.chat = describe(error);
    }
    if (state.route.project === chatKey(id)) navigate({ tab: "build", project: "" });
    else render();
  }

  function onClick(event) {
    const target = event.target?.closest?.("[data-chat-id], [data-action='move-chat-close']");
    if (!target) return false;
    const action = target.dataset.action || "";
    const id = target.dataset.chatId || "";
    if (action === "move-chat") {
      state.chatMoveId = state.chatMoveId === id ? "" : id;
      render();
    } else if (action === "move-chat-close") {
      state.chatMoveId = "";
      render();
    } else if (action === "move-chat-to") {
      void move(id, target.dataset.path || "");
    } else if (action === "remove-chat") {
      void remove(id);
    } else if (id) {
      state.errors.chat = "";
      navigate(chatRoute(id));
    }
    return true;
  }

  return { find, load, create, workspaceOf, knownWorkspace, projectOf, remember, move, remove, onClick };
}
