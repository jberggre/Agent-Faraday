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

export function filterChats(chats, query = "") {
  const trimmed = String(query || "").trim();
  if (!trimmed) return Array.isArray(chats) ? chats : [];
  const lower = trimmed.toLowerCase();
  return (Array.isArray(chats) ? chats : []).filter((chat) =>
    chatTitle(chat).toLowerCase().includes(lower),
  );
}

export function renderChatSearch(query = "") {
  const value = escapeAttr(String(query || ""));
  return `<div class="fa-chat-search-wrap"><input type="search" class="fa-chat-search" data-chat-search value="${value}" placeholder="Search chats..." aria-label="Search chats"></div>`;
}

export function renderChatRows(chats, { activeKey = "", projects = [], query = "", renamingId = "", renameValue = "", searchResults = [] } = {}) {
  const list = Array.isArray(chats) ? chats : [];
  const filtered = filterChats(list, query);

  if (!list.length) return '<p class="fa-app-project-empty">Nothing here yet. Start a chat from the box on the right.</p>';
  if (filtered.length === 0 && searchResults.length === 0) {
    return '<p class="fa-app-project-empty">No matching chats.</p>';
  }

  const rows = filtered.map((chat) => {
    const id = String(chat?.id ?? "");
    const active = activeKey === chatKey(id);
    const owner = chat?.project ? projects.find((item) => item?.path === chat.project) : null;
    const tag = chat?.project
      ? `<span class="fa-chat-project-tag">${escapeHtml(String(owner?.name || chat.project.split("/").pop() || "Project"))}</span>`
      : "";

    if (renamingId === id) {
      const val = escapeAttr(renameValue || chatTitle(chat));
      return `<div class="fa-app-project-row fa-app-chat-row">
        <button type="button" class="fa-chat-item${active ? " is-active" : ""}" data-chat-id="${escapeAttr(id)}" title="${escapeAttr(chatTitle(chat))}">
          ${icon("chat")}
          <span class="fa-app-project-name">${escapeHtml(chatTitle(chat))}</span>
          ${tag}
        </button>
        <span class="fa-chat-rename" role="group">
          <input type="text" class="fa-chat-rename-input" data-chat-rename-input data-chat-id="${escapeAttr(id)}" value="${val}" maxlength="80" autocomplete="off" aria-label="Rename chat">
          <button type="button" class="fa-chat-rename-save" data-action="rename-chat-save" data-chat-id="${escapeAttr(id)}">Save</button>
          <button type="button" class="fa-chat-rename-cancel" data-action="rename-chat-cancel">Cancel</button>
        </span>
      </div>`;
    }

    return `<div class="fa-app-project-row fa-app-chat-row">
      <button type="button" class="fa-chat-item${active ? " is-active" : ""}" data-chat-id="${escapeAttr(id)}" title="${escapeAttr(chatTitle(chat))}">
        ${icon("chat")}
        <span class="fa-app-project-name">${escapeHtml(chatTitle(chat))}</span>
        ${tag}
      </button>
      <button type="button" class="fa-app-chat-action" data-action="rename-chat" data-chat-id="${escapeAttr(id)}" aria-label="Rename ${escapeAttr(chatTitle(chat))}" title="Rename">Rename</button>
      <button type="button" class="fa-app-chat-action" data-action="move-chat" data-chat-id="${escapeAttr(id)}" aria-label="Move ${escapeAttr(chatTitle(chat))} into a project" title="Move into a project">${icon("folder")}</button>
      <button type="button" class="fa-app-project-remove" data-action="remove-chat" data-chat-id="${escapeAttr(id)}" aria-label="Delete ${escapeAttr(chatTitle(chat))}" title="Move to trash">×</button>
    </div>`;
  }).join("");

  // Render search hits from past conversations not already in chats.
  let historyHits = "";
  if (query && String(query || "").trim() && searchResults.length) {
    const existingIds = new Set(list.map((c) => String(c?.session_id || c?.id)));
    const hits = searchResults.filter((s) => !existingIds.has(String(s?.session_id || s?.id)));
    if (hits.length) {
      historyHits = `<div class="fa-chat-history-hits">${hits.map((hit) => {
        const title = escapeHtml(chatTitle(hit));
        const ts = hit?.updated_at ? new Date(hit.updated_at).toLocaleString() : "";
        return `<div class="fa-chat-history-hit"><strong>${title}</strong>${ts ? ` <small>(${escapeHtml(ts)})</small>` : ""}</div>`;
      }).join("")}</div>`;
    }
  }

  return `${rows}${historyHits}`;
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
export function createChatController({ state, api, render, navigate, describe = String, confirm = (msg) => (globalThis.confirm ? globalThis.confirm(msg) : true) }) {
  const scratch = {};

  if (state.chatQuery === undefined) state.chatQuery = "";
  if (state.chatSearchResults === undefined) state.chatSearchResults = [];
  if (state.chatRenameId === undefined) state.chatRenameId = "";
  if (state.chatRenameValue === undefined) state.chatRenameValue = "";

  function find(id) {
    return (Array.isArray(state.chats) ? state.chats : []).find((item) => String(item?.id) === String(id)) || null;
  }

  async function load() {
    try {
      const payload = await api.get("/workbench/chats");
      if (Array.isArray(payload?.chats)) state.chats = payload.chats;
      if (state.errors) state.errors.chat = "";
    } catch (error) {
      (state.errors ??= {}).chat = describe(error);
    }
    render();
  }

  function adopt(payload) {
    if (Array.isArray(payload?.chats)) state.chats = payload.chats;
  }

  /** Start a chat, optionally bound to an existing project folder. */
  async function create(title = "", project = "") {
    const body = {};
    if (title) body.title = title;
    if (project) body.project = project;
    const payload = await api.post("/workbench/chats/create", body);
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

  async function rename(id, title) {
    const trimmed = String(title || "").trim();
    if (!trimmed) return;
    const chat = find(id);
    let chatError = "";
    try {
      adopt(await api.post("/workbench/chats/update", { id, title: trimmed }));
    } catch (error) {
      chatError = describe(error);
    }
    if (chat?.session_id) {
      try {
        await api.post(`/workbench/conversations/${encodeURIComponent(chat.session_id)}/rename`, { title: trimmed });
      } catch (error) {
        if (!chatError) chatError = describe(error);
      }
    }
    if (chatError) (state.errors ??= {}).chat = chatError;
    else if (state.errors) state.errors.chat = "";
    state.chatRenameId = "";
    state.chatRenameValue = "";
    render();
  }

  async function search(query) {
    state.chatQuery = String(query || "");
    const trimmed = String(state.chatQuery || "").trim();
    if (!trimmed) {
      state.chatSearchResults = [];
      if (state.errors) state.errors.chat = "";
      render();
      return;
    }
    render();
    try {
      const payload = await api.get("/workbench/conversations", { q: trimmed, limit: 20 });
      state.chatSearchResults = Array.isArray(payload?.rows)
        ? payload.rows
        : (Array.isArray(payload?.conversations) ? payload.conversations : []);
      if (state.errors) state.errors.chat = "";
    } catch (error) {
      state.chatSearchResults = [];
      (state.errors ??= {}).chat = describe(error);
    }
    render();
  }

  async function remove(id) {
    const chat = find(id);
    if (!confirm(`Move "${chatTitle(chat)}" to trash?`)) return;
    const sessionId = chat?.session_id;
    let chatError = "";
    try {
      adopt(await api.post("/workbench/chats/remove", { id }));
    } catch (error) {
      chatError = describe(error);
    }
    if (sessionId) {
      try {
        await api.post(`/workbench/conversations/${encodeURIComponent(sessionId)}/trash`, { confirm: sessionId });
      } catch (error) {
        if (!chatError) chatError = describe(error);
      }
    }
    if (chatError) (state.errors ??= {}).chat = chatError;
    else if (state.errors) state.errors.chat = "";
    if (state.route?.project === chatKey(id)) navigate({ tab: "build", project: "" });
    else render();
  }

  function onClick(event) {
    const target = event.target?.closest?.("[data-chat-id], [data-action='move-chat-close'], [data-action='rename-chat'], [data-action='rename-chat-cancel'], [data-action='rename-chat-save']");
    if (!target) return false;
    if (target.dataset?.chatRenameInput !== undefined) return false;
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
    } else if (action === "rename-chat") {
      const found = find(id);
      state.chatRenameId = id;
      state.chatRenameValue = chatTitle(found);
      render();
    } else if (action === "rename-chat-cancel") {
      state.chatRenameId = "";
      state.chatRenameValue = "";
      render();
    } else if (action === "rename-chat-save") {
      const inputEl = target.closest?.(".fa-chat-rename")?.querySelector?.("[data-chat-rename-input]");
      const value = inputEl?.value ?? state.chatRenameValue;
      void rename(id, value);
    } else if (id) {
      state.errors.chat = "";
      navigate(chatRoute(id));
    }
    return true;
  }

  function onInput(event) {
    const target = event.target;
    if (!target) return;
    if (target.dataset?.chatSearch !== undefined) {
      void search(target.value);
    } else if (target.dataset?.chatRenameInput !== undefined) {
      state.chatRenameValue = target.value;
    }
  }

  return { find, load, create, workspaceOf, knownWorkspace, projectOf, remember, move, remove, rename, search, onClick, onInput };
}
