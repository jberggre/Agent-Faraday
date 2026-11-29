import { renderComposer } from "../components/composer.js";
import { liveText, friendlyFailure } from "../components/run-text.js";
import { renderRunPanel } from "./runs.js";
import { emptyState, escapeAttr, escapeHtml, fmtTime, sectionCard, statusBadge } from "../ui.js";

const ACTIVE_STATUSES = new Set(["running", "awaiting_approval", "queued"]);
const TERMINAL_EVENTS = new Set(["run.done", "run.failed", "run.cancelled"]);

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

function failureMessage(reason, text) {
  return `<article class="fw-message fw-message--assistant fw-run-failure">
    <header>Faraday</header>
    <div>Faraday could not finish. ${escapeHtml(friendlyFailure(reason))}${text ? `<br>${escapeHtml(text)}` : ""}</div>
  </article>`;
}

function runCard(run, events, approvals, record) {
  const row = run.run || run;
  const final = events.filter((event) => TERMINAL_EVENTS.has(event.kind)).at(-1);
  const data = final?.data || {};
  const status = String(row.status || data.status || "").toLowerCase();
  const active = ACTIVE_STATUSES.has(status);
  const reason = String(data.reason || row.reason || "");
  const finalText = String(data.text || "");
  const messages = record?.transcript || [];
  const hasAssistantMessage = messages.some((message) =>
    message?.role === "assistant" &&
    (message.run_id === row.id ||
      message.runId === row.id ||
      message.id === row.id ||
      (finalText && String(message.content || "") === finalText))
  );
  const showFailure = !active && ["failed", "cancelled"].includes(status) && !hasAssistantMessage;
  const live = active ? liveText(events) : "";

  if (active) {
    const visibleEvents = events.filter(
      (event) => event.kind !== "run.delta" && !TERMINAL_EVENTS.has(event.kind)
    );
    const filteredRun = { ...run, events: visibleEvents };
    if (run.run) filteredRun.run = { ...run.run, events: visibleEvents };
    return `${live ? `<article class="fw-message fw-message--assistant fw-live-message"><header>Faraday</header><div>${escapeHtml(live)}</div></article>` : ""}
      ${sectionCard("Active run", renderRunPanel({ run: filteredRun, events: visibleEvents, approvals, error: "" }), {
        className: "fw-embedded-run",
      })}`;
  }

  const budget =
    row.budget && typeof row.budget === "object" && Object.keys(row.budget).length
      ? row.budget
      : data.budget || {};
  // budget.minutes is the day's running total; only run_minutes belongs to this run.
  const minutes = budget.run_minutes == null ? NaN : Number(budget.run_minutes);
  const stepCount = Array.isArray(row.steps)
    ? row.steps.length
    : events.filter((event) => event.kind === "run.tool").length;
  const runApprovals = approvals.length ? approvals : run.approvals || [];
  const summary = [
    statusBadge(status || data.status || "unknown"),
    status === "failed" ? `<span class="fw-run-reason">${escapeHtml(friendlyFailure(reason, stepCount))}</span>` : "",
    `<span>${stepCount} ${stepCount === 1 ? "step" : "steps"}</span>`,
    ...runApprovals.map((approval) =>
      `<span data-status="${escapeAttr(approval.status || "unknown")}">Approval ${escapeHtml(approval.status || "unknown")}</span>`
    ),
    Number.isFinite(minutes) ? `<span>${minutes.toFixed(2)} min</span>` : "",
    `<a data-action="navigate" data-hash="#/runs/${escapeAttr(encodeURIComponent(row.id || ""))}">Inspect run</a>`,
  ].filter(Boolean).join(" · ");
  return `${showFailure ? failureMessage(reason, finalText) : ""}
    ${sectionCard("Run", `<div class="fw-run-summary">${summary}</div>`, { className: "fw-embedded-run" })}`;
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
  const row = run?.run || run;
  const runEvents = events.length ? events : run?.events || [];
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
      <div class="fw-chat-scroll">${transcript(record)}${run && row ? runCard(run, runEvents, approvals, record) : ""}</div>
      ${renderComposer({ draft, workspace, workspaces, mode, perms, busy, error: "" })}
    </section>
  </div>`;
}
