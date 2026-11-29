import { renderApprovals } from "../components/approval.js";
import { mergeDeltas } from "../components/run-text.js";
import { renderToolEvents } from "../components/tool-card.js";
import { emptyState, escapeHtml, fmtTime, sectionCard, statusBadge, truncate } from "../ui.js";

function eventFacts(event, { showFinalText = true } = {}) {
  if (!event?.data) return "";
  const data = event.data;
  if (event.kind === "run.started") {
    return `<p class="fw-muted">${escapeHtml(data.agent || "builder")} · ${escapeHtml(data.mode || "build")} · ${escapeHtml(data.perms || "smart")} · ${escapeHtml(data.workspace || "")}</p>`;
  }
  if (event.kind === "run.delta") return `<span class="fw-live-text">${escapeHtml(data.text || "")}</span>`;
  if (event.kind === "run.done" || event.kind === "run.failed" || event.kind === "run.cancelled") {
    return `<p class="fw-run-reason">${escapeHtml(data.reason || data.status || "")}</p>${showFinalText && data.text ? `<pre class="fw-code">${escapeHtml(truncate(data.text, 6000))}</pre>` : ""}`;
  }
  if (event.kind === "run.approval" && data.status === "expired") return `<p class="fw-form-error">Approval expired. Nothing ran.</p>`;
  return "";
}

function displayStatus(row, final) {
  const data = final?.data || {};
  const outcome = String(row.outcome || data.outcome || "").toLowerCase();
  const reason = String(data.reason || row.reason || "");
  if (
    row.refused === true ||
    data.refused === true ||
    outcome === "blocked" ||
    outcome === "refused" ||
    /^(?:desk busy:|run refused:|refused:|blocked:)/i.test(reason)
  ) {
    return "waiting";
  }
  return row.status;
}

export function renderRunPanel({ run, events = [], approvals = [], busy = false, error = "" }) {
  if (!run) return emptyState("No run selected", "Start a chat or open a run from Home.");
  const row = run.run || run;
  const allEvents = events.length ? events : run.events || [];
  const allApprovals = approvals.length ? approvals : run.approvals || [];
  const active = ["running", "awaiting_approval", "queued"].includes(row.status);
  const final = allEvents.filter((event) => ["run.done", "run.failed", "run.cancelled"].includes(event.kind)).at(-1);
  const status = displayStatus(row, final);
  const rowBudget =
    row.budget && typeof row.budget === "object" && Object.keys(row.budget).length
      ? row.budget
      : null;
  const budget = rowBudget || final?.data?.budget || {};
  const spent = Number(budget.minutes);
  const cap = Number(budget.cap);
  const runMinutes = Number(budget.run_minutes);
  const budgetText =
    Number.isFinite(spent) && Number.isFinite(cap)
      ? `${spent.toFixed(2)} / ${cap.toFixed(0)} min${Number.isFinite(runMinutes) ? ` (run ${runMinutes.toFixed(2)})` : ""}`
      : "—";
  const segments = mergeDeltas(allEvents);
  const streamedText = segments.join("");
  let segmentIndex = 0;
  let inDeltaSegment = false;
  const timelineItems = [];
  for (const event of allEvents) {
    if (event.kind === "run.delta") {
      if (!inDeltaSegment) {
        const text = segments[segmentIndex++] || "";
        timelineItems.push(`<div class="fw-event fw-event--run-delta">${eventFacts({ kind: "run.delta", data: { text } })}</div>`);
        inDeltaSegment = true;
      }
      continue;
    }
    if (event.kind === "run.tool" || event.kind === "run.approval" || ["run.done", "run.failed", "run.cancelled"].includes(event.kind)) {
      inDeltaSegment = false;
    }
    if (!["run.started", "run.approval", "run.done", "run.failed", "run.cancelled"].includes(event.kind)) continue;
    const showFinalText = !event.data?.text || event.data.text !== streamedText;
    timelineItems.push(
      `<div class="fw-event fw-event--${escapeHtml(event.kind.replace(".", "-"))}">${eventFacts(event, { showFinalText })}</div>`
    );
  }
  const timeline = timelineItems.join("");
  return `<div class="fw-run">
    <header class="fw-run-head">
      <div><p class="fw-eyebrow">Run inspector</p><h1>${escapeHtml(row.id || "Run")}</h1><p class="fw-muted">${escapeHtml(row.agent || "builder")} · ${escapeHtml(row.mode || "build")} · ${escapeHtml(row.perms || "smart")}</p></div>
      <div class="fw-run-actions">${statusBadge(status)}${active ? `<button type="button" class="fw-btn fw-btn--danger" data-action="cancel-run" data-run="${escapeHtml(row.id)}" ${busy ? "disabled" : ""}>Cancel</button>` : ""}</div>
    </header>
    ${error ? `<p class="fw-form-error" role="alert">${escapeHtml(error)}</p>` : ""}
    <div class="fw-run-grid">
      <div>
        ${sectionCard("Prompt", `<p class="fw-prompt">${escapeHtml(row.prompt || "No prompt recorded.")}</p><p class="fw-muted">Workspace: <code>${escapeHtml(row.workspace || "—")}</code> · started ${escapeHtml(fmtTime(row.created_at))}</p>`)}
        ${renderApprovals(allApprovals, row.id)}
        ${sectionCard("Timeline", `${timeline || `<p class="fw-muted">Waiting for the first event…</p>`}${renderToolEvents(allEvents)}`)}
      </div>
      <aside class="fw-run-side">
        ${sectionCard("Evidence", `<dl class="fw-kv"><dt>Terminal</dt><dd>${statusBadge(status)}</dd><dt>Reason</dt><dd>${escapeHtml(final?.data?.reason || row.reason || "—")}</dd><dt>GPU budget</dt><dd>${escapeHtml(budgetText)}</dd><dt>Events</dt><dd>${allEvents.length}</dd><dt>Updated</dt><dd>${escapeHtml(fmtTime(row.updated_at))}</dd></dl>`)}
        ${sectionCard("Safety", `<p class="fw-muted">Writes, shell and network tools are single-use approved. Cancel stops the child process group and leaves refusal paths untouched.</p>`)}
      </aside>
    </div>
  </div>`;
}

export function renderRuns(props) {
  return renderRunPanel(props);
}
