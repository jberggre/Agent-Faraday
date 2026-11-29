import { renderWidgetGrid } from "../components/layout-grid.js";
import { escapeAttr, escapeHtml, fmtCount, fmtTime, sectionCard, statusBadge } from "../ui.js";

function conversationRows(rows = []) {
  if (!rows.length) return `<p class="fw-muted">No indexed conversations yet. Start one from the composer.</p>`;
  return `<ul class="fw-list">${rows
    .slice(0, 7)
    .map(
      (row) => `<li><button type="button" class="fw-list-row" data-action="navigate" data-hash="#/chat/${escapeAttr(row.session_id)}">
        <span>${escapeHtml(row.title || "Untitled conversation")}</span><small>${fmtCount(row.turns)} ${Number(row.turns) === 1 ? "turn" : "turns"} · ${escapeHtml(fmtTime(row.updated_at))}</small>
      </button></li>`
    )
    .join("")}</ul>`;
}

export function renderHome({ bootstrap, preferences, conversations = [], activeRun = null, recentRuns = [], collapsedWidgets = [], error = "", busy = false }) {
  const counts = bootstrap?.counts || {};
  const widgets = preferences?.home_widgets || ["control", "runs", "conversations", "quick_actions"];
  const controlBody = `<div class="fw-stat-grid">
      <div class="fw-stat"><strong>${fmtCount(counts.conversations)}</strong><span>conversations</span></div>
      <div class="fw-stat"><strong>${fmtCount(counts.runs)}</strong><span>runs</span></div>
      <div class="fw-stat"><strong>${fmtCount(counts.open_approvals)}</strong><span>approvals waiting</span></div>
      <div class="fw-stat"><strong>${fmtCount(counts.workspaces)}</strong><span>workspaces</span></div>
    </div>${error ? `<p class="fw-form-error" role="alert">${escapeHtml(error)}</p>` : ""}
    <p class="fw-muted">Control ${bootstrap?.version ? `v${escapeHtml(bootstrap.version)}` : "not loaded"} · updated ${escapeHtml(fmtTime(bootstrap?.at))}</p>`;
  const active = activeRun || recentRuns[0];
  const runsBody = active
    ? `<div class="fw-run-strip">${statusBadge(active.status)}<div><strong>${escapeHtml(active.prompt || "Run")}</strong><small>${escapeHtml(fmtTime(active.created_at))} · ${escapeHtml(active.workspace || "")}</small></div><button type="button" class="fw-btn fw-btn--small" data-action="navigate" data-hash="#/runs/${escapeAttr(active.id)}">Inspect</button></div>`
    : `<p class="fw-muted">No run yet. Start one below; it will stream here and open the inspector.</p>`;
  const quickBody = `<div class="fw-action-grid">
      <button type="button" class="fw-action" data-action="new-chat"><strong>New chat</strong><span>Start a conversation</span></button>
      <button type="button" class="fw-action" data-action="navigate" data-hash="#/customize"><strong>Customize</strong><span>Panels & wallpaper</span></button>
      <button type="button" class="fw-action" data-action="cycle-wallpaper"><strong>Wallpaper</strong><span>${escapeHtml(preferences?.wallpaper || "off")}</span></button>
      <button type="button" class="fw-action" data-action="refresh"><strong>Refresh</strong><span>Re-read control state</span></button>
    </div>`;
  const renderers = {
    control: { title: "Host & control", body: controlBody },
    runs: { title: "Active run", body: runsBody },
    conversations: { title: "Recent conversations", body: conversationRows(conversations) },
    quick_actions: { title: "Quick actions", body: quickBody },
  };
  return `<div class="fw-home">
    <header class="fw-home-hero">
      <div><p class="fw-eyebrow">Owner workspace</p><h1>${busy ? "Reading the workbench…" : "What are we building?"}</h1><p class="fw-muted">One calm surface for conversations, coding runs and the host. Everything local.</p></div>
      <button type="button" class="fw-btn fw-btn--primary" data-action="new-chat">Start a chat</button>
    </header>
    ${renderWidgetGrid({ widgets, renderers, collapsed: collapsedWidgets })}
    ${sectionCard("Context", `<p class="fw-muted">The sidebar keeps the operational pages one keystroke away. ${bootstrap?.features?.runs ? "Coding runs are available." : "Coding runs are not available yet."}</p>`, { className: "fw-card--quiet" })}
  </div>`;
}
