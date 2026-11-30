import { escapeAttr, escapeHtml } from "./ui.js";
import { renderMarkdown } from "./components/markdown.js";
import { isActiveRunStatus, mergeApproval } from "./state.js";

const FILE_TOOLS = new Set(["fs_write", "fs_patch", "fs_edit", "fs_multi_edit"]);
const READ_TOOLS = new Set(["fs_read", "read_file", "fs_list", "fs_search", "grep", "glob"]);
const SHELL_TOOLS = new Set(["shell_run", "proc_start", "test_run"]);
const TERMINAL_STATUSES = {
  "run.done": "done",
  "run.failed": "failed",
  "run.cancelled": "cancelled",
};
const ROUTE_STORAGE_KEY = "faraday.workbench.route-choice.v1";
const ROUTE_CHOICES = new Set(["auto", "deep", "fast", "private"]);
const ROUTE_OPTIONS = [
  ["auto", "Auto", "Faraday picks the best fit for this message."],
  ["deep", "Deep think", "Takes more time to think through bigger changes."],
  ["fast", "Fast", "Uses a quicker answer for simple requests."],
  ["private", "Private", "Nothing leaves this computer."],
];

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

function hasRoutedDetails(value) {
  const routed = asObject(value);
  return routed.private === true
    || ["route", "seat", "provider", "model", "reason", "fellBackTo"]
      .some((field) => typeof routed[field] === "string" && routed[field].trim());
}

export function loadRouteChoice(projectPath, storage) {
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    const stored = JSON.parse(target.getItem(ROUTE_STORAGE_KEY) || "{}");
    const choice = asObject(stored)[String(projectPath || "")];
    return ROUTE_CHOICES.has(choice) ? choice : "auto";
  } catch {
    return "auto";
  }
}

export function saveRouteChoice(projectPath, choice, storage) {
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    const stored = JSON.parse(target.getItem(ROUTE_STORAGE_KEY) || "{}");
    const preferences = asObject(stored);
    if (!String(projectPath || "") || !ROUTE_CHOICES.has(choice)) return;
    target.setItem(ROUTE_STORAGE_KEY, JSON.stringify({ ...preferences, [String(projectPath)]: choice }));
  } catch {
    // The selector remains usable when browser storage is unavailable.
  }
}

export function buildRunRequest({ prompt, workspace, sessionId, route } = {}) {
  return {
    prompt: String(prompt || ""),
    workspace: String(workspace || ""),
    agent: "builder",
    mode: "build",
    perms: "smart",
    session_id: String(sessionId || ""),
    route: ROUTE_CHOICES.has(route) ? route : "auto",
  };
}

function cloneTurns(turns) {
  return (Array.isArray(turns) ? turns : []).map((item) => {
    const value = asObject(item);
    return {
      ...value,
      steps: [...(Array.isArray(value.steps) ? value.steps : [])],
      files: [...(Array.isArray(value.files) ? value.files : [])],
      approvals: [...(Array.isArray(value.approvals) ? value.approvals : [])],
    };
  });
}

function targetIndex(turns, runId) {
  if (runId) {
    const index = turns.findIndex((item) => String(item.id || "") === runId || String(item.runId || "") === runId);
    if (index >= 0) return index;
  }
  return turns.length ? turns.length - 1 : -1;
}

function writtenFiles(data) {
  const tool = String(data.tool || "");
  if (!FILE_TOOLS.has(tool)) return [];
  const args = asObject(data.arguments);
  const candidates = [args.path, args.file, args.file_path, data.target];
  const files = [];
  for (const candidate of candidates) {
    const path = String(candidate ?? "").trim();
    if (path && !files.includes(path)) files.push(path);
  }
  return files;
}

export function collectChangedFiles(turns) {
  const seen = new Set();
  const files = [];
  for (const item of [...(Array.isArray(turns) ? turns : [])].reverse()) {
    const turn = asObject(item);
    for (const path of [...(Array.isArray(turn.files) ? turn.files : [])].reverse()) {
      const value = String(path ?? "");
      if (value && !seen.has(value)) {
        seen.add(value);
        files.push(value);
      }
    }
  }
  return files;
}

export function applyRunEvent(turns, event) {
  const current = Array.isArray(turns) ? turns : [];
  if (!event || typeof event !== "object") return current;
  const kind = String(event.kind || "");
  const data = asObject(event.data);
  const runId = String(event.run_id || data.run_id || "");

  if (kind === "run.started") {
    const next = cloneTurns(current);
    const id = runId || String(data.run_id || "");
    const index = id ? next.findIndex((item) => String(item.id || "") === id || String(item.runId || "") === id) : -1;
    const routed = { ...asObject(index >= 0 ? next[index].routed : null) };
    for (const field of ["route", "seat", "provider", "model", "reason"]) {
      if (data[field] !== undefined) routed[field] = String(data[field] ?? "");
      else if (routed[field] === undefined) routed[field] = "";
    }
    if (typeof data.private === "boolean") routed.private = data.private;
    else if (typeof routed.private !== "boolean") routed.private = false;
    if (index >= 0) {
      next[index] = {
        ...next[index],
        prompt: String(next[index].prompt || "") || String(data.prompt || ""),
        status: "running",
        sessionId: String(next[index].sessionId || "") || String(data.session_id || ""),
        routed,
      };
      return next;
    }
    if (!id && !data.prompt) return current;
    return [
      ...next,
      {
        id: id || `run-${next.length + 1}`,
        prompt: String(data.prompt || ""),
        status: "running",
        text: "",
        steps: [],
        files: [],
        approvals: [],
        sessionId: String(data.session_id || ""),
        routed,
      },
    ];
  }

  if (kind === "run.model_fallback") {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    const routed = { ...asObject(next[index].routed) };
    for (const field of ["route", "seat", "provider", "model", "reason"]) {
      if (routed[field] === undefined) routed[field] = "";
    }
    if (typeof routed.private !== "boolean") routed.private = false;
    if (data.to !== undefined && data.to !== null) routed.fellBackTo = String(data.to);
    else if (routed.fellBackTo === undefined) routed.fellBackTo = "";
    next[index].routed = routed;
    return next;
  }

  if (kind === "run.delta") {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    next[index].text = `${String(next[index].text || "")}${String(data.text || "")}`;
    if (!TERMINAL_STATUSES[kind]) next[index].status = "streaming";
    return next;
  }

  if (kind === "run.tool") {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    next[index].steps.push({
      tool: String(data.tool || ""),
      target: String(data.target || ""),
      ok: asObject(data.result).ok === true,
    });
    for (const path of writtenFiles(data)) {
      if (!next[index].files.includes(path)) next[index].files.push(path);
    }
    return next;
  }

  if (kind === "run.approval") {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    const id = String(data.approval_id || data.id || "");
    if (!id) return current;
    const status = String(data.status || "pending");
    const change = { ...data, approval_id: id, status };
    if (runId && !change.run_id) change.run_id = runId;
    next[index].approvals = mergeApproval(next[index].approvals, change);
    if (status === "pending") next[index].status = "awaiting_approval";
    else if (status === "approved") next[index].status = "running";
    return next;
  }

  if (TERMINAL_STATUSES[kind]) {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    next[index].status = TERMINAL_STATUSES[kind];
    if (data.reason !== undefined) next[index].reason = String(data.reason || "");
    if (data.text && !String(next[index].text || "")) next[index].text = String(data.text);
    if (data.session_id && !next[index].sessionId) next[index].sessionId = String(data.session_id);
    return next;
  }

  return current;
}

function stepLabel(step) {
  const tool = String(step?.tool || "");
  const target = String(step?.target || "");
  if (FILE_TOOLS.has(tool)) return target ? `Changed ${target}` : "Changed a file";
  if (READ_TOOLS.has(tool) || tool === "fs_read_file") return "Read a file";
  if (SHELL_TOOLS.has(tool)) return "Ran a command";
  if (tool === "web_fetch" || tool === "web_search") return "Looked something up";
  return "Took an action";
}

function renderSteps(steps) {
  const rows = steps.map((step) => {
    const value = asObject(step);
    const tone = value.ok === true ? "is-ok" : "is-bad";
    return `<li class="${tone}">${escapeHtml(stepLabel(value))}</li>`;
  });
  if (!rows.length) return "";
  return `<div class="fa-app-steps"><strong>Steps</strong><ul>${rows.join("")}</ul></div>`;
}

function approvalText(approval) {
  const tool = String(approval?.tool || "");
  const kind = String(approval?.kind || "");
  const target = String(approval?.target || "");
  if (FILE_TOOLS.has(tool) || kind === "write") {
    return target ? `Faraday wants to change ${target}` : "Faraday wants to change a file";
  }
  if (kind === "gpu") {
    return "Today's computer time is used up. Add more time so Faraday can keep going?";
  }
  if (kind === "network") {
    return "Faraday wants to use the internet";
  }
  if (kind === "delegate") {
    return "Faraday wants to send part of this to another AI helper";
  }
  if (SHELL_TOOLS.has(tool) || kind === "shell") {
    return "Faraday wants to run a command";
  }
  return target ? `Faraday wants to use ${target}` : "Faraday wants your permission";
}

function decidedText(status) {
  if (status === "approved") return "Allowed";
  if (status === "denied") return "Not now";
  if (status === "expired" || status === "cancelled") return "No longer available";
  return status;
}

function renderApprovalCard(approval) {
  const value = asObject(approval);
  const id = String(value.id || value.approval_id || "");
  const runId = String(value.run_id || value.runId || "");
  const target = String(value.target || "");
  const status = String(value.status || "pending");
  const pending = status === "pending";
  const allowLabel = String(value.kind || "") === "gpu" ? "Add time" : "Allow";
  const actions = pending
    ? `<div class="fa-app-approval-actions"><button type="button" class="fa-app-primary" data-action="build-approve" data-approved="true" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">${allowLabel}</button><button type="button" class="fa-app-secondary" data-action="build-approve" data-approved="false" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">Not now</button></div>`
    : `<p class="fa-app-approval-status">${escapeHtml(decidedText(status))}</p>`;
  return `<section class="fa-app-approval${pending ? "" : " is-decided"}" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}" data-status="${escapeAttr(status)}">
    <p class="fa-app-approval-question">${escapeHtml(approvalText(value))}</p>
    ${target ? `<p class="fa-app-approval-target">${escapeHtml(target)}</p>` : ""}
    ${actions}
  </section>`;
}

function renderTurn(turn) {
  const value = asObject(turn);
  const status = String(value.status || "queued");
  const note = {
    queued: "Faraday is starting…",
    running: "Faraday is working…",
    streaming: "Faraday is working…",
    awaiting_approval: "Waiting for your answer",
    done: "Done",
    cancelled: "Stopped",
  }[status];
  const answer = String(value.text || "")
    ? `<div class="fa-app-turn-answer">${status === "done" ? renderMarkdown(value.text) : escapeHtml(value.text)}</div>`
    : note && ["queued", "running", "streaming", "awaiting_approval"].includes(status)
      ? `<p class="fa-app-turn-note">${escapeHtml(note)}</p>`
      : "";
  const routed = asObject(value.routed);
  const hasRouted = value.routed && typeof value.routed === "object" && !Array.isArray(value.routed);
  let routedLine = "";
  if (hasRouted && routed.private === true) {
    routedLine = '<p class="fa-app-turn-routed"><span aria-hidden="true">🔒</span> Private, this computer</p>';
  } else if (hasRouted) {
    const model = String(routed.model || "").trim();
    const seat = String(routed.seat || "").trim();
    const fellBackTo = String(routed.fellBackTo || "").trim();
    const answerParts = model
      ? `Answered by ${escapeHtml(model)}${seat ? ` (${escapeHtml(seat)})` : ""}`
      : seat
        ? `Answered by ${escapeHtml(seat)}`
        : "";
    const text = [
      answerParts,
      fellBackTo ? `then ${escapeHtml(fellBackTo)} took over` : "",
    ].filter(Boolean).join(", ");
    if (text) routedLine = `<p class="fa-app-turn-routed">${text}</p>`;
  }
  const reasonText = String(value.reason || "").trim();
  const terminalNote = status === "failed" ? reasonText || "Something went wrong." : note;
  const statusLine = ["done", "cancelled", "failed"].includes(status)
    ? `<p class="fa-app-turn-status">${escapeHtml(terminalNote)}</p>`
    : "";
  const reason = status !== "failed" && status !== "cancelled" && status !== "done" && reasonText
    ? `<p class="fa-app-turn-error">${escapeHtml(reasonText)}</p>`
    : "";
  const approvals = (Array.isArray(value.approvals) ? value.approvals : []).map(renderApprovalCard).join("");
  const minutes = Number(asObject(value.extend).minutes);
  const extend = status === "failed" && Number.isFinite(minutes) && minutes > 0
    ? `<div class="fa-app-approval-actions"><button type="button" class="fa-app-primary" data-action="build-extend" data-run-id="${escapeAttr(value.runId || value.id || "")}">Add ${escapeHtml(String(Math.round(minutes)))} minutes and try again</button></div>`
    : "";
  const changed = Array.isArray(value.files) ? value.files.filter(Boolean) : [];
  const revert = ["done", "failed", "cancelled"].includes(status) && changed.length && !value.reverted
    ? `<div class="fa-app-approval-actions"><button type="button" class="fa-app-secondary" data-action="revert-turn" data-run-id="${escapeAttr(value.runId || value.id || "")}">Revert this turn (${escapeHtml(String(changed.length))} file${changed.length === 1 ? "" : "s"})</button></div>`
    : "";
  return `<article class="fa-app-turn fa-app-turn--${escapeAttr(status)}" data-run-id="${escapeAttr(value.runId || value.id || "")}">
    <p class="fa-app-turn-prompt">${escapeHtml(value.prompt || "")}</p>
    ${answer}${routedLine}${reason}${statusLine}${renderSteps(Array.isArray(value.steps) ? value.steps : [])}${approvals}${extend}${revert}
  </article>`;
}

export function renderBuildPanel({
  project = {},
  turns = [],
  draft = "",
  busy = false,
  error = "",
  approvals = [],
  routeChoice = "auto",
  attachedImages = [],
} = {}) {
  const name = String(project?.name || project?.path || "this project");
  const selectedRoute = project?.private === true
    ? "private"
    : ROUTE_CHOICES.has(routeChoice)
      ? routeChoice
      : "auto";
  const routeOptions = ROUTE_OPTIONS.map(([value, label, title]) =>
    `<option value="${value}" title="${escapeAttr(title)}"${selectedRoute === value ? " selected" : ""}>${label}</option>`
  ).join("");
  const rows = Array.isArray(turns) ? turns : [];
  const conversation = rows.length
    ? rows.map(renderTurn).join("")
    : '<p class="fa-app-turn-empty">Tell Faraday what you would like to build.</p>';
  const attachmentChips = (Array.isArray(attachedImages) ? attachedImages : []).map((item) =>
    `<span class="fa-app-attachment-chip">
      <span>${escapeHtml(String(item?.name || item?.path || "Image"))}</span>
      <button type="button" data-action="remove-attachment" data-path="${escapeAttr(String(item?.path || ""))}" aria-label="Remove attached image">×</button>
    </span>`
  ).join("");
  const seen = new Set();
  for (const item of rows) {
    for (const value of Array.isArray(asObject(item).approvals) ? asObject(item).approvals : []) {
      seen.add(String(asObject(value).id || asObject(value).approval_id || ""));
    }
  }
  const extra = (Array.isArray(approvals) ? approvals : [])
    .filter((value) => !seen.has(String(asObject(value).id || asObject(value).approval_id || "")))
    .map(renderApprovalCard)
    .join("");
  const errorHtml = error ? `<p class="fa-app-build-error" role="alert">${escapeHtml(error)}</p>` : "";
  return `<div class="fa-app-chat">
    <h1 class="fa-app-chat-title">What should we build in ${escapeHtml(name)}?</h1>
    <div class="fa-app-conversation" aria-live="polite">${conversation}${extra}</div>
    ${errorHtml}
    <form class="fa-app-composer" data-action="build-send">
      <label class="fw-sr-only" for="build-prompt">Message Faraday</label>
      <textarea id="build-prompt" name="prompt" rows="3" maxlength="16000" placeholder="Tell Faraday what to build…"${busy ? " disabled" : ""}>${escapeHtml(draft)}</textarea>
      ${attachmentChips ? `<div class="fa-app-attachment-chips">${attachmentChips}</div>` : ""}
      <div class="fa-app-composer-row">
        <label class="fw-sr-only" for="build-route">How Faraday should answer</label>
        <select id="build-route" name="route" aria-label="How Faraday should answer"${project?.private === true ? " disabled" : ""}>${routeOptions}</select>
        <button type="button" class="fa-app-secondary fa-app-attach-button" data-action="attach-image"${busy ? " disabled" : ""}>Attach image</button>
        <input type="file" accept="image/png,image/jpeg,image/webp" data-action="attach-file" hidden>
        <button type="submit" class="fa-app-primary" data-action="build-send"${busy ? " disabled" : ""}>Send</button>
        ${busy ? '<button type="button" class="fa-app-secondary" data-action="build-stop">Stop</button>' : ""}
      </div>
      <p class="fa-app-composer-note">Enter sends · Shift+Enter adds a line.</p>
    </form>
  </div>`;
}

// Run refusals and failures arrive in the server's words. A person needs to know what to do.
export function friendlyRunError(error) {
  const text = String(error instanceof Error ? error.message : error ?? "").trim();
  const lowered = text.toLowerCase();
  if (lowered.includes("already owns this workspace")) {
    return "Faraday is still working on this project. Wait for it to finish, or press Stop.";
  }
  if (lowered.includes("gpu") && (lowered.includes("allowance") || lowered.includes("budget"))) {
    return "Today's computer time is used up. You can add more time from the Dashboard.";
  }
  if (lowered.includes("bubblewrap")) return text;
  if (lowered.includes("too hot") || lowered.includes("thermal")) {
    return "The computer is running hot, so Faraday paused. Try again in a few minutes.";
  }
  return text ? `Something went wrong: ${text}` : "Something went wrong. Please try again.";
}

function runTimestamp(value) {
  const parsed = Date.parse(String(value || ""));
  return Number.isFinite(parsed) ? parsed : 0;
}

function normalizedRunRow(row) {
  const value = asObject(row);
  const id = String(value.id || value.run_id || "");
  const workspace = String(value.workspace || value.path || "");
  const status = String(value.status || "").toLowerCase();
  if (!id || !workspace || !status) return null;
  return {
    ...value,
    id,
    workspace,
    status,
    prompt: String(value.prompt || ""),
    reason: String(value.reason || ""),
    created_at: String(value.created_at || ""),
    updated_at: String(value.updated_at || value.created_at || ""),
    session_id: String(value.session_id || ""),
  };
}

export function pickActiveRun(runs, projectPath) {
  const path = String(projectPath || "");
  if (!path) return null;
  const rows = (Array.isArray(runs) ? runs : [])
    .map(normalizedRunRow)
    .filter((row) => row && row.workspace === path)
    .sort((a, b) => runTimestamp(b.updated_at) - runTimestamp(a.updated_at) || runTimestamp(b.created_at) - runTimestamp(a.created_at));
  const active = rows.find((row) => isActiveRunStatus(row.status));
  if (active) return active;
  return rows.find((row) => !isActiveRunStatus(row.status)) || null;
}

function runStatusToTurnStatus(status) {
  const value = String(status || "").toLowerCase();
  if (value === "succeeded" || value === "done") return "done";
  if (value === "failed") return "failed";
  if (value === "cancelled") return "cancelled";
  if (value === "awaiting_approval") return "awaiting_approval";
  if (value === "queued") return "queued";
  return "running";
}

export function turnFromRun(runPayload) {
  const payload = asObject(runPayload);
  const run = asObject(payload.run);
  const runId = String(run.id || run.run_id || "");
  let turns = [
    {
      id: runId || "run",
      prompt: String(run.prompt || ""),
      status: runStatusToTurnStatus(run.status),
      text: "",
      steps: [],
      files: [],
      approvals: [],
      sessionId: String(run.session_id || ""),
    },
  ];
  const events = Array.isArray(payload.events) ? payload.events : [];
  for (const event of events) turns = applyRunEvent(turns, event);
  const index = targetIndex(turns, runId);
  if (index >= 0) {
    const turn = turns[index];
    if (!turn.prompt && run.prompt) turn.prompt = String(run.prompt);
    if (!turn.sessionId && run.session_id) turn.sessionId = String(run.session_id);
    const hasTerminal = events.some((event) => TERMINAL_STATUSES[String(asObject(event).kind || "")]);
    if (!hasTerminal) turn.status = runStatusToTurnStatus(run.status);
    if (run.reason && !turn.reason) turn.reason = String(run.reason);
  }
  return turns[index >= 0 ? index : 0];
}

// Re-attaching to a project's newest run must add to the conversation the person already has, not
// replace it (returning from the Dashboard tab wiped multi-turn history, found by review 2026-11-28).
export function mergeReattachedTurn(turns, turn) {
  const existing = Array.isArray(turns) ? turns : [];
  if (!existing.length) return [turn];
  const index = existing.findIndex(
    (item) => item && (item.id === turn.id || (turn.runId && item.runId === turn.runId)),
  );
  if (index === -1) return [...existing, turn];
  const replacement = hasRoutedDetails(turn.routed) || !hasRoutedDetails(existing[index]?.routed)
    ? turn
    : { ...turn, routed: existing[index].routed };
  return existing.map((item, position) => (position === index ? replacement : item));
}
