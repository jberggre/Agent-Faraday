import { renderComposer } from "../components/composer.js";
import { renderRunPanel } from "./runs.js";
import { emptyState, escapeAttr, escapeHtml, fmtTime, sectionCard } from "../ui.js";

function conversationList(rows, activeId) {
  if (!rows.length) return `<p class="fw-muted">No conversations yet.</p>`;
  return `<ul class="fw-conv-list">${rows
    .map(
      (row) => `<li><button type="button" class="fw-conv-row${row.session_id === activeId ? " is-active" : ""}" data-action="navigate" data-hash="#/chat/${escapeAttr(row.session_id)}">
        <span>${escapeHtml(row.title || "Untitled conversation")}</span><small>${escapeHtml(fmtTime(row.updated_at))}${row.available ? "" : " · unavailable"}</small>
      </button></li>`
    )
    .join("")}</ul>`;
}

function transcript(record) {
  const messages = record?.transcript || [];
  if (!messages.length) return `<div class="fw-empty"><h3>Start the conversation</h3><p>Tell Faraday what to inspect, explain or build. A workspace is required for coding runs.</p></div>`;
  return `<div class="fw-transcript">${messages
    .map(
      (message) => `<article class="fw-message fw-message--${escapeAttr(message.role || "message")}">
        <header>${escapeHtml(message.role || "message")}</header>
        <div>${escapeHtml(message.content || "")}</div>
      </article>`
    )
    .join("")}</div>`;
}

export function renderChat({
  conversation,
  conversations = [],
  query = "",
  run = null,
  events = [],
  approvals = [],
  draft = "",
  workspace = "",
  workspaces = [],
  mode = "build",
  perms = "smart",
  busy = false,
  error = "",
}) {
  const record = conversation?.record || null;
  const sessionId = conversation?.session_id || "";
  return `<div class="fw-chat">
    <aside class="fw-chat-list">
      <div class="fw-chat-list-head"><h2>Chats</h2><button type="button" class="fw-icon-btn" data-action="new-chat" aria-label="New chat">+</button></div>
      <form id="fw-conv-search" class="fw-search" data-action="search-conversations"><input type="search" name="q" value="${escapeAttr(query)}" placeholder="Search conversations…" aria-label="Search conversations"><button type="submit" class="fw-icon-btn" aria-label="Search">⌕</button></form>
      ${conversationList(conversations, sessionId)}
    </aside>
    <section class="fw-chat-main">
      <header class="fw-chat-head">
        <div><p class="fw-eyebrow">Conversation</p><h1>${escapeHtml(record?.title || (sessionId ? "Untitled conversation" : "New chat"))}</h1><p class="fw-muted">${sessionId ? `${escapeHtml(sessionId)} · ${escapeHtml(fmtTime(record?.updated_at))}` : "A new session is created when you send the first message."}</p></div>
        ${sessionId ? `<div class="fw-chat-actions"><button type="button" class="fw-btn fw-btn--small" data-action="rename-conversation" data-session="${escapeAttr(sessionId)}">Rename</button><button type="button" class="fw-btn fw-btn--small" data-action="export-conversation" data-session="${escapeAttr(sessionId)}">Export</button><button type="button" class="fw-btn fw-btn--small fw-btn--danger" data-action="trash-conversation" data-session="${escapeAttr(sessionId)}">Trash</button></div>` : ""}
      </header>
      ${error ? `<p class="fw-form-error" role="alert">${escapeHtml(error)}</p>` : ""}
      <div class="fw-chat-scroll">${transcript(record)}${run ? sectionCard("Active run", renderRunPanel({ run, events, approvals, error: "" }), { className: "fw-embedded-run" }) : ""}</div>
      ${renderComposer({ draft, workspace, workspaces, mode, perms, busy, error: "" })}
    </section>
  </div>`;
}
