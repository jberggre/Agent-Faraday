import { modelText } from "./components/model-name.js";
import { renderReviewButton } from "./components/review.js";
import { ROUTE_OPTIONS, renderModelPickerPopover } from "./components/model-picker.js";
import { escapeAttr, escapeHtml, icon } from "./ui.js";
import { WorkbenchApi } from "./api.js";
import { renderMarkdown } from "./components/markdown.js";
import { isActiveRunStatus, mergeApproval } from "./state.js";
import {
  followUpChipsForTurn,
  friendlyApprovalCopy,
  friendlyStepLabel,
  normalizeExperience,
  quickHelpLabel,
  starterPromptsForLevel,
  uiLevelFlags,
} from "./components/experience.js";

const FILE_TOOLS = new Set(["fs_write", "fs_patch", "fs_edit", "fs_multi_edit"]);
const READ_TOOLS = new Set(["fs_read", "read_file", "fs_list", "fs_search", "grep", "glob"]);
const SHELL_TOOLS = new Set(["shell_run", "proc_start", "test_run"]);
const TERMINAL_STATUSES = {
  "run.done": "done",
  "run.failed": "failed",
  "run.cancelled": "cancelled",
};
const REPORT_LIMIT = 12000;
const ROUTE_STORAGE_KEY = "faraday.workbench.route-choice.v1";
const ROUTE_CHOICES = new Set(ROUTE_OPTIONS.map(([id]) => id));
const PERMS_CHOICES = new Set(["manual", "smart", "full_access"]);
const PERMS_OPTIONS = [
  { id: "manual", label: "Ask for approval", detail: "Faraday asks before every command and file change.", iconName: "hand", danger: false },
  { id: "smart", label: "Auto", detail: "Faraday decides for routine actions and asks for the rest. This is the default.", iconName: "shield", danger: false },
  { id: "full_access", label: "Full access", detail: "Nothing is asked. You must type a phrase to turn this on.", iconName: "shield", danger: true },
];
/** The phrase the owner types before Full access is allowed (exported for the handler and tests). */
export const PERMS_CONFIRM_PHRASE = "I allow full access";
/** Plain names for each approval choice, so a screen reader and a newcomer read the same words. */
export const PERMS_LABELS = Object.freeze({
  manual: "Ask for approval",
  smart: "Auto",
  full_access: "Full access",
});
const screenPictureApi = new WorkbenchApi();
const screenPictureRequests = new Map();

function requestScreenPicture(runId, approvalId) {
  const key = `${runId}:${approvalId}`;
  if (screenPictureRequests.has(key)) return;
  const request = screenPictureApi
    .get(`/workbench/runs/${encodeURIComponent(runId)}`)
    .then((payload) => {
      const approval = (Array.isArray(payload.approvals) ? payload.approvals : [])
        .find((item) => String(item?.id || "") === approvalId && item?.status === "pending");
      const picture = typeof approval?.picture === "string"
        && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(approval.picture)
        ? approval.picture
        : "";
      const nodes = globalThis.document?.querySelectorAll?.("[data-screen-picture]") || [];
      for (const node of nodes) {
        if (node.dataset.runId !== runId || node.dataset.approvalId !== approvalId) continue;
        if (picture) {
          node.src = picture;
          node.hidden = false;
          const status = node.parentElement?.querySelector?.("[data-screen-picture-status]");
          if (status) status.remove();
        } else {
          const status = node.parentElement?.querySelector?.("[data-screen-picture-status]");
          if (status) status.textContent = "Screen picture unavailable.";
        }
      }
    })
    .catch(() => {
      const nodes = globalThis.document?.querySelectorAll?.("[data-screen-picture]") || [];
      for (const node of nodes) {
        if (node.dataset.runId !== runId || node.dataset.approvalId !== approvalId) continue;
        const status = node.parentElement?.querySelector?.("[data-screen-picture-status]");
        if (status) status.textContent = "Screen picture unavailable.";
      }
    })
    .finally(() => screenPictureRequests.delete(key));
  screenPictureRequests.set(key, request);
}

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

export function buildRunRequest({ prompt, workspace, sessionId, route, worktree, until, planFirst, approvedPlan, model, providers, perms } = {}) {
  const chosenModel = String(model || "").trim();
  const allowed = Array.isArray(providers)
    ? providers.map((name) => String(name || "").trim()).filter(Boolean)
    : [];
  const rawPrompt = String(prompt || "");
  const planMatch = rawPrompt.match(/^\s*\/plan(?:\s+([\s\S]*))?$/i);
  const isPlanSlash = Boolean(planMatch) && !approvedPlan;
  const effectivePrompt = isPlanSlash
    ? (String(planMatch[1] || "").trim() || "Plan the next steps without making changes yet.")
    : rawPrompt;
  const cleanPerms = PERMS_CHOICES.has(perms) ? perms : "smart";
  return {
    prompt: effectivePrompt,
    workspace: String(workspace || ""),
    agent: "builder",
    // A plan changes nothing and lists the approvals it needs; the build that
    // follows carries the ones the owner ticked.
    mode: isPlanSlash || (planFirst === true && !approvedPlan) ? "plan" : "build",
    perms: cleanPerms,
    session_id: String(sessionId || ""),
    route: ROUTE_CHOICES.has(route) ? route : "auto",
    worktree: ["commit", "off"].includes(worktree) ? worktree : "ask",
    ...(String(until || "").trim() ? { until: String(until).trim() } : {}),
    ...(approvedPlan ? { approved_plan: approvedPlan } : {}),
    ...(chosenModel ? { model: chosenModel } : {}),
    ...(allowed.length ? { providers: allowed } : {}),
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
    const worktree = String(data.worktree || "");
    const notices = data.worktree_note ? [String(data.worktree_note)] : [];
    const hasBanner = data.route_banner !== undefined || data.routeBanner !== undefined;
    const routeBanner = hasBanner ? String(data.route_banner ?? data.routeBanner ?? "") : "";
    const hasExplanation = data.route_explanation !== undefined || data.routeExplanation !== undefined;
    const routeExplanation = hasExplanation ? (data.route_explanation ?? data.routeExplanation ?? null) : null;
    if (index >= 0) {
      next[index] = {
        ...next[index],
        prompt: String(next[index].prompt || "") || String(data.prompt || ""),
        status: "running",
        sessionId: String(next[index].sessionId || "") || String(data.session_id || ""),
        routed,
        worktree,
        notices,
        ...(hasBanner ? { routeBanner } : {}),
        ...(hasExplanation ? { routeExplanation } : {}),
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
        worktree,
        notices,
        ...(hasBanner ? { routeBanner } : {}),
        ...(hasExplanation ? { routeExplanation } : {}),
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
    const resultData = asObject(asObject(data.result).data);
    next[index].steps.push({
      tool: String(data.tool || ""),
      target: String(data.target || ""),
      ok: asObject(data.result).ok === true,
      ...(data.tool === "quick_help"
        ? {
            provider: String(resultData.provider || ""),
            helperKind: String(resultData.kind || ""),
            ms: Number(resultData.duration_ms) || 0,
          }
        : {}),
    });
    for (const path of writtenFiles(data)) {
      if (!next[index].files.includes(path)) next[index].files.push(path);
    }
    return next;
  }

  if (kind === "run.check") {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    next[index].steps.push({ tool: "check", target: String(data.command || ""), ok: data.ok === true });
    // What comes next is another try, not more of the same answer.
    next[index].text = "";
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
    else if (status === "approved" || isQuestion(next[index].approvals, id)) next[index].status = "running";
    return next;
  }

  if (kind === "run.steer") {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    const text = String(data.text || "").trim();
    if (index < 0 || !text) return current;
    next[index].notes = [...(Array.isArray(next[index].notes) ? next[index].notes : []), text];
    return next;
  }

  if (TERMINAL_STATUSES[kind]) {
    const next = cloneTurns(current);
    const index = targetIndex(next, runId);
    if (index < 0) return current;
    next[index].status = TERMINAL_STATUSES[kind];
    if (data.reason !== undefined) next[index].reason = String(data.reason || "");
    const report = String(data.text || "");
    const streamed = String(next[index].text || "");
    if (report && (!streamed || report.length < REPORT_LIMIT || streamed.length < report.length)) next[index].text = report;
    if (data.session_id && !next[index].sessionId) next[index].sessionId = String(data.session_id);
    if (Array.isArray(data.planned)) next[index].planned = normalizePlanned(data.planned);
    return next;
  }

  return current;
}

function isQuestion(approvals, id) {
  return (Array.isArray(approvals) ? approvals : []).some((item) => item?.id === id && item?.kind === "question");
}

/** The question a running turn is waiting on, if any. */
export function pendingQuestion(turns = []) {
  for (const turn of [...(Array.isArray(turns) ? turns : [])].reverse()) {
    if (!isActiveRunStatus(turn?.status)) continue;
    const found = (Array.isArray(turn?.approvals) ? turn.approvals : [])
      .find((item) => item?.kind === "question" && String(item?.status || "pending") === "pending");
    if (found) return { ...found, run_id: String(found.run_id || turn.runId || turn.id || "") };
  }
  return null;
}

function stepLabel(step, simpleLabels = false) {
  if (simpleLabels) return friendlyStepLabel(step, true);
  const tool = String(step?.tool || "");
  if (tool === "quick_help") return quickHelpLabel(step);
  const target = String(step?.target || "");
  if (FILE_TOOLS.has(tool)) return target ? `Changed ${target}` : "Changed a file";
  if (READ_TOOLS.has(tool) || tool === "fs_read_file") return "Read a file";
  if (tool === "check") return `Checked: ${target} ${step?.ok === true ? "passed" : "did not pass"}`;
  if (tool === "git_commit") return "Made a commit";
  if (SHELL_TOOLS.has(tool)) return "Ran a command";
  if (tool === "web_fetch" || tool === "web_search") return "Looked something up";
  return "Took an action";
}

function renderSteps(steps, { active = false, simpleLabels = false } = {}) {
  const rows = steps.map((step) => {
    const value = asObject(step);
    const tone = value.ok === true ? "is-ok" : "is-bad";
    return `<li class="${tone}">${escapeHtml(stepLabel(value, simpleLabels))}</li>`;
  });
  if (!rows.length) return "";
  const count = rows.length;
  const latest = stepLabel(asObject(steps[steps.length - 1]), simpleLabels);
  const summaryText = active
    ? `<span class="fa-live-dot" aria-hidden="true"></span><span>Steps · ${escapeHtml(latest)}</span>`
    : `${icon("check")}<span>Steps (${count} ${count === 1 ? "action" : "actions"})</span>`;
  return `<details class="fa-app-steps-pill"${active ? " open" : ""}>
    <summary>${summaryText}</summary>
    <ul class="fa-app-steps-list">${rows.join("")}</ul>
  </details>`;
}

function approvalText(approval, simpleLabels = false) {
  if (simpleLabels) return friendlyApprovalCopy(approval, true).headline;
  const tool = String(approval?.tool || "");
  const kind = String(approval?.kind || "");
  const target = String(approval?.target || "");
  if (tool === "git_commit") return target ? `Faraday wants to commit ${target}` : "Faraday wants to make a commit";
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

function renderQuestionCard(value, id, runId) {
  const status = String(value.status || "pending");
  const pending = status === "pending";
  const choices = Array.isArray(asObject(value.arguments).choices) ? value.arguments.choices : [];
  const ids = `data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}"`;
  const buttons = choices.slice(0, 6).map((choice) =>
    `<button type="button" class="fa-app-secondary" data-action="build-answer" data-answer="${escapeAttr(String(choice))}" ${ids}>${escapeHtml(String(choice))}</button>`,
  ).join("");
  const settled = status === "answered" && value.answer ? `You answered: ${String(value.answer)}` : "Not answered";
  const waitNote = pending && value.waiting_note ? `<p class="fa-app-approval-target">${escapeHtml(String(value.waiting_note))}</p>` : "";
  return `<section class="fa-app-approval${pending ? "" : " is-decided"}" ${ids} data-status="${escapeAttr(status)}">
    <p class="fa-app-approval-question">${escapeHtml(String(value.target || "Faraday has a question"))}</p>
    ${waitNote}
    ${pending
      ? `<div class="fa-app-approval-actions">${buttons}<button type="button" class="fa-app-secondary" data-action-digest="${escapeAttr(String(value.action_digest || ""))}" data-action="build-skip" ${ids}>Let Faraday decide</button></div>`
      : `<p class="fa-app-approval-status">${escapeHtml(settled)}</p>`}
  </section>`;
}

/** What the owner should know before saying yes. */
export function approvalWarnings(approval) {
  const value = asObject(approval);
  const warnings = [];
  const sites = (Array.isArray(value.sites) ? value.sites : []).map(String).filter(Boolean);
  if (value.network) warnings.push(sites.length ? `Uses the network, only ${sites.join(", ")}` : "Uses the network");
  for (const key of Array.isArray(value.keys) ? value.keys : []) warnings.push(`Uses ${key}`);
  const shell = value.kind === "shell" || value.tool === "shell_run" || value.tool === "test_run";
  if (shell && (value.sandbox === "off" || value.sandbox_note)) warnings.push("No sandbox");
  return warnings;
}

/** Everything that is being approved, not only its first line. */
function approvalDetail(value, collapseTech = false) {
  const preview = asObject(value.preview);
  const diff = String(value.diff || preview.diff || "");
  const command = [].concat(value.command || preview.command || []).map(String).join(" ");
  const why = String(value.reason || preview.reason || "");
  const warningsHtml = approvalWarnings(value).map((text) => `<p class="fa-app-approval-warning">${escapeHtml(text)}</p>`).join("");
  const waitHtml = value.waiting_note ? `<p class="fa-app-approval-target">${escapeHtml(String(value.waiting_note))}</p>` : "";
  const whyHtml = why ? `<p class="fa-app-approval-target">${escapeHtml(why)}</p>` : "";
  const techBlocks = [
    command && command !== String(value.target || "") ? `<pre class="fa-app-approval-detail">${escapeHtml(command)}</pre>` : "",
    diff ? `<pre class="fa-app-approval-detail">${escapeHtml(diff)}</pre>` : "",
  ].filter(Boolean).join("");
  const techWrap = techBlocks
    ? (collapseTech
        ? `<details class="fa-app-approval-tech"><summary>View technical details</summary>${techBlocks}</details>`
        : techBlocks)
    : "";
  return `${warningsHtml}${waitHtml}${whyHtml}${techWrap}`;
}

/** An approval that ran out keeps what was proposed: the owner can still read it, and copy it. */
function keptProposal(value) {
  const proposed = asObject(value.proposed);
  const args = asObject(proposed.arguments);
  const text = String(proposed.diff || args.content || args.text || value.diff || "");
  if (!text) return "";
  return `<details class="fa-app-approval-kept"><summary>What Faraday was about to do (kept, nothing was changed)</summary><pre class="fa-app-approval-detail">${escapeHtml(text)}</pre></details>`;
}

export function renderApprovalCard(approval, runIdOverride = "", options = {}) {
  const value = asObject(approval);
  const simpleLabels = Boolean(options?.simpleLabels);
  const collapseTech = Boolean(options?.collapseTech);
  const id = String(value.id || value.approval_id || "");
  const runId = String(value.run_id || value.runId || runIdOverride || "");
  const digestAttr = `data-action-digest="${escapeAttr(String(value.action_digest || ""))}"`;
  if (String(value.kind || "") === "question") return renderQuestionCard(value, id, runId);
  if (String(value.kind || "") === "screen") {
    const status = String(value.status || "pending");
    const pending = status === "pending";
    if (pending && !value.picture && runId) requestScreenPicture(runId, id);
    const picture = typeof value.picture === "string"
      && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(value.picture)
      ? `<img class="fa-app-screen-picture" alt="Screen preview with the target marked" style="max-width:100%;height:auto" src="${escapeAttr(value.picture)}">`
      : `<span data-screen-picture-status>Loading screen picture…</span><img class="fa-app-screen-picture" data-screen-picture data-run-id="${escapeAttr(runId)}" data-approval-id="${escapeAttr(id)}" alt="Screen preview with the target marked" style="max-width:100%;height:auto" hidden>`;
    const actions = pending
      ? `<div class="fa-app-approval-actions"><button type="button" class="fa-app-primary" ${digestAttr} data-action="build-approve" data-approved="true" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">Allow once</button><button type="button" class="fa-app-secondary" ${digestAttr} data-action="build-approve" data-approved="false" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">Deny</button></div>`
      : `<p class="fa-app-approval-status">${escapeHtml(decidedText(status))}</p>`;
    return `<section class="fa-app-approval fa-app-approval--screen${pending ? "" : " is-decided"}" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}" data-status="${escapeAttr(status)}">
      <p class="fa-app-approval-question">Screen action needs your one-time approval</p>
      <p class="fa-app-approval-target">${escapeHtml(String(value.target || ""))}</p>
      ${picture}
      <p class="fa-app-approval-target">${value.whole_window === true ? "Full window" : "Zoomed target area"}</p>
      ${value.text_so_far ? `<p class="fa-app-approval-target">Text typed so far: <q>${escapeHtml(String(value.text_so_far))}</q></p>` : ""}
      ${value.screen_text ? `<p class="fa-app-approval-target">Text to type: <q>${escapeHtml(String(value.screen_text))}</q></p>` : ""}
      ${value.reason ? `<p class="fa-app-approval-target">Why: <q>${escapeHtml(String(value.reason))}</q></p>` : ""}
      ${actions}
    </section>`;
  }
  const target = String(value.target || "");
  const status = String(value.status || "pending");
  const pending = status === "pending";
  const kind = String(value.kind || "");
  const allowLabel = kind === "gpu" ? "Add time" : "Allow";
  const allowRunBtn = pending && !value.network && ["write", "shell"].includes(kind)
    ? `<button type="button" class="fa-app-secondary" ${digestAttr} data-action="build-approve" data-approved="true" data-grant-run="true" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">Allow all this turn</button>`
    : "";
  const autoReason = String(value.auto_reason || value.reason || "in the plan you approved");
  const actions = pending
    ? `<div class="fa-app-approval-actions"><button type="button" class="fa-app-primary" ${digestAttr} data-action="build-approve" data-approved="true" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">${allowLabel}</button><button type="button" class="fa-app-secondary" ${digestAttr} data-action="build-approve" data-approved="false" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}">Not now</button>${allowRunBtn}</div>`
    : `<p class="fa-app-approval-status">${escapeHtml(decidedText(status))}${
        value.auto === true && status === "approved" ? ` — ${escapeHtml(autoReason)}` : ""
      }</p>`;
  return `<section class="fa-app-approval${pending ? "" : " is-decided"}" data-approval-id="${escapeAttr(id)}" data-run-id="${escapeAttr(runId)}" data-status="${escapeAttr(status)}">
    <p class="fa-app-approval-question">${escapeHtml(approvalText(value, simpleLabels))}</p>
    ${target && !simpleLabels ? `<p class="fa-app-approval-target">${escapeHtml(target)}</p>` : ""}
    ${pending ? approvalDetail(value, collapseTech) : ""}
    ${actions}
    ${status === "expired" ? keptProposal(value) : ""}
  </section>`;
}

function normalizePlanned(items) {
  return items
    .map((item) => asObject(item))
    .filter((item) => ["write", "shell"].includes(String(item.kind || "")) && String(item.target || ""))
    .map((item) => ({ kind: String(item.kind), target: String(item.target) }));
}

// The approvals a plan asked for, each ticked, and one button that starts the
// build with the ones still ticked. Anything else the build needs will ask.
export function renderPlanApprovals(turn, runId) {
  const value = asObject(turn);
  const items = Array.isArray(value.planned) ? value.planned : [];
  if (value.planBuilt) {
    return `<p class="fa-app-approval-status">Building with the approvals you gave this plan</p>`;
  }
  const rows = items.map((item, index) => `<li><label><input type="checkbox" data-plan-item="${index}" checked> <span class="fa-app-plan-kind">${item.kind === "shell" ? "Run" : "Change"}</span> <code>${escapeHtml(item.target)}</code></label></li>`).join("");
  const intro = items.length
    ? "This plan needs these approvals. Untick any you do not want; anything else it needs will ask."
    : "This plan listed no approvals. Anything the build needs will ask.";
  return `<section class="fa-app-approval fa-app-plan-approvals" data-plan-run="${escapeAttr(runId)}">
    <p>${escapeHtml(intro)}</p>
    ${rows ? `<ul class="fa-app-plan-list">${rows}</ul>` : ""}
    <div class="fa-app-approval-actions"><button type="button" class="fa-app-primary" data-action="plan-build" data-run-id="${escapeAttr(runId)}">${items.length ? "Approve and build" : "Build it"}</button></div>
  </section>`;
}

function privacyBadgeMeta(boundary) {
  const key = String(boundary || "").trim().toLowerCase();
  if (key === "local") return { label: "Private on this PC", tone: "ok" };
  if (key === "microsoft_365") return { label: "Microsoft 365", tone: "muted" };
  if (key === "external_cloud") return { label: "Cloud helper", tone: "warn" };
  return null;
}

function renderTurn(turn, { simpleLabels = false, showTraces = true, hasPreview = false, isLast = false } = {}) {
  const value = asObject(turn);
  const status = String(value.status || "queued");
  const active = ["queued", "running", "streaming", "awaiting_approval"].includes(status);
  const note = {
    queued: "Faraday is starting…",
    running: "Faraday is working…",
    streaming: "Faraday is working…",
    awaiting_approval: "Waiting for your answer",
    done: "Done",
    cancelled: "Stopped",
  }[status];
  const answer = String(value.text || "")
    ? `<div class="fa-app-turn-answer${status === "done" ? "" : " fa-app-turn-answer--streaming"}">${status === "done" ? renderMarkdown(value.text) : escapeHtml(value.text)}</div>`
    : note && active
      ? `<p class="fa-app-turn-note"><span class="fa-live-dot" aria-hidden="true"></span> ${escapeHtml(note)}</p>`
      : "";
  const routed = asObject(value.routed);
  const hasRouted = value.routed && typeof value.routed === "object" && !Array.isArray(value.routed);
  const hasRouteBanner = Boolean(String(value.routeBanner || "").trim() || value.routeExplanation);
  let routedLine = "";
  if (hasRouteBanner) {
    const exp = asObject(value.routeExplanation);
    const boundaryKey = exp.privacy_boundary
      ?? exp.privacyBoundary
      ?? exp.boundary
      ?? exp.data_boundary
      ?? exp.trust_boundary
      ?? (exp.private === true ? "local" : "")
      ?? routed.privacy_boundary
      ?? routed.boundary
      ?? "";
    const privacyMeta = privacyBadgeMeta(boundaryKey);
    const privacyBadge = privacyMeta
      ? `<span class="fa-app-pill fa-app-pill--${escapeAttr(privacyMeta.tone)} fa-app-privacy-badge">${escapeHtml(privacyMeta.label)}</span>`
      : "";
    let bannerText = String(value.routeBanner || "").trim();
    if (!bannerText && typeof value.routeExplanation === "string") {
      bannerText = value.routeExplanation.trim();
    }
    if (!bannerText) {
      bannerText = String(exp.banner || exp.route_banner || exp.summary || exp.reason || "").trim();
    }
    let routedHtml = bannerText ? escapeHtml(bannerText) : "";
    if (!routedHtml && hasRouted) {
      if (routed.private === true) {
        routedHtml = `${icon("lock")} Private, this computer`;
      } else {
        const model = String(routed.model || "").trim();
        const seat = String(routed.seat || "").trim();
        const fellBackTo = String(routed.fellBackTo || "").trim();
        const answerParts = model
          ? `Answered by ${escapeHtml(modelText(model))}${seat && !simpleLabels ? ` (${escapeHtml(seat)})` : ""}`
          : seat && !simpleLabels
            ? `Answered by ${escapeHtml(seat)}`
            : "";
        routedHtml = [answerParts, fellBackTo ? `then ${escapeHtml(fellBackTo)} took over` : ""].filter(Boolean).join(", ");
      }
    }
    const parts = [privacyBadge, routedHtml ? `<span>${routedHtml}</span>` : ""].filter(Boolean).join(" ");
    if (parts) routedLine = `<p class="fa-app-turn-routed">${parts}</p>`;
  } else if (hasRouted && routed.private === true) {
    routedLine = `<p class="fa-app-turn-routed">${icon("lock")} Private, this computer</p>`;
  } else if (hasRouted) {
    const model = String(routed.model || "").trim();
    const seat = String(routed.seat || "").trim();
    const fellBackTo = String(routed.fellBackTo || "").trim();
    const answerParts = model
      ? `Answered by ${escapeHtml(modelText(model))}${seat && !simpleLabels ? ` (${escapeHtml(seat)})` : ""}`
      : seat && !simpleLabels
        ? `Answered by ${escapeHtml(seat)}`
        : "";
    const text = [
      answerParts,
      fellBackTo ? `then ${escapeHtml(fellBackTo)} took over` : "",
    ].filter(Boolean).join(", ");
    if (text) routedLine = `<p class="fa-app-turn-routed">${text}</p>`;
  }
  const reasonText = String(value.reason || "").trim();
  const terminalNote = status === "failed"
    ? reasonText || "Something went wrong."
    : status === "cancelled" && reasonText
      ? `Stopped — ${reasonText}`
      : note;
  const statusLine = ["done", "cancelled", "failed"].includes(status)
    ? `<p class="fa-app-turn-status">${escapeHtml(terminalNote)}</p>`
    : "";
  const reason = status !== "failed" && status !== "cancelled" && status !== "done" && reasonText
    ? `<p class="fa-app-turn-error">${escapeHtml(reasonText)}</p>`
    : "";
  const runId = String(value.runId || value.id || "");
  const approvals = (Array.isArray(value.approvals) ? value.approvals : [])
    .map((approval) => renderApprovalCard(approval, runId, { simpleLabels, collapseTech: simpleLabels }))
    .join("");
  const notes = (Array.isArray(value.notes) ? value.notes : [])
    .map((text) => `<p class="fa-app-turn-said">You added: ${escapeHtml(String(text))}</p>`).join("");
  const notices = (Array.isArray(value.notices) ? value.notices : [])
    .map((text) => `<p class="fa-app-turn-note">${escapeHtml(String(text))}</p>`).join("");
  const minutes = Number(asObject(value.extend).minutes);
  const extend = status === "failed" && Number.isFinite(minutes) && minutes > 0
    ? `<div class="fa-app-approval-actions"><button type="button" class="fa-app-primary" data-action="build-extend" data-run-id="${escapeAttr(runId)}">Add ${escapeHtml(String(Math.round(minutes)))} minutes and try again</button></div>`
    : "";
  const changed = Array.isArray(value.files) ? value.files.filter(Boolean) : [];
  const revert = ["done", "failed", "cancelled"].includes(status) && changed.length && !value.reverted
    ? `<button type="button" class="fa-app-quiet-btn" data-action="revert-turn" data-run-id="${escapeAttr(runId)}">${icon("undo")} Undo this turn (${escapeHtml(String(changed.length))} file${changed.length === 1 ? "" : "s"})</button>`
    : "";
  const review = ["done", "failed", "cancelled"].includes(status) && showTraces
    ? renderReviewButton(runId)
    : "";
  const footer = revert || review || routedLine
    ? `<div class="fa-app-turn-footer">${revert}${review}${routedLine}</div>`
    : "";
  const followUps = isLast && status === "done" && simpleLabels
    ? `<div class="fa-app-followups">${followUpChipsForTurn(value, hasPreview).map((chip) =>
        `<button type="button" class="fa-app-followup-chip" data-action="starter-prompt" data-prompt="${escapeAttr(chip?.prompt ?? chip)}">${escapeHtml(String(chip?.label ?? chip?.prompt ?? chip))}</button>`,
      ).join("")}</div>`
    : "";
  const planCard = status === "done" && Array.isArray(value.planned) ? renderPlanApprovals(value, runId) : "";
  const stepsHtml = renderSteps(Array.isArray(value.steps) ? value.steps : [], {
    active,
    simpleLabels,
  });

  return `<article class="fa-app-turn fa-app-turn--${escapeAttr(status)}" data-run-id="${escapeAttr(runId)}">
    <p class="fa-app-turn-prompt">${escapeHtml(value.prompt || "")}</p>
    <div class="fa-app-assistant-row">
      <img class="fa-app-avatar" src="/faraday/assets/media/faraday-mark-32.png" alt="" aria-hidden="true">
      <div class="fa-app-assistant-body">
        ${notes}${notices}${stepsHtml}${answer}${reason}${approvals}${planCard}${extend}${statusLine}${footer}${followUps}
      </div>
    </div>
  </article>`;
}

export function renderComposerBox({
  project = {},
  turns = [],
  draft = "",
  busy = false,
  listening = false,
  routeChoice = "auto",
  modelCatalogue = [],
  modelsError = "",
  modelChoice = "",
  providerChoice = [],
  modelBoxOpen = false,
  routeMenuOpen = false,
  modelPickerSearch = "",
  modelPickerRail = "favorites",
  modelFavorites = [],
  attachedImages = [],
  contextItems = [],
  contextMenuOpen = false,
  contextEntryMode = "",
  contextEntryValue = "",
  contextPickerOpen = false,
  contextPickerFiles = [],
  contextPickerQuery = "",
  contextPickerSelected = 0,
  contextMention = false,
  until = "",
  untilOpen = false,
  permsChoice = "smart",
  permsMenuOpen = false,
  permsMenuFlip = false,
  permsConfirmOpen = false,
  permsConfirmText = "",
  permsConfirmError = "",
  projectChoices = [],
  experienceLevel = "know_a_little",
  showTechnical = false,
  hasProject = true,
} = {}) {
  const flags = uiLevelFlags(experienceLevel, showTechnical);
  const selectedRoute = project?.private === true
    ? "private"
    : ROUTE_CHOICES.has(routeChoice)
      ? routeChoice
      : "auto";
  const rows = Array.isArray(turns) ? turns : [];
  const locked = busy && !listening;
  const question = busy && listening ? pendingQuestion(rows) : null;
  const placeholder = question
    ? "Answer in your own words"
    : listening && busy ? "Add a note while Faraday works" : "Describe what to build or ask a question";
  const sendLabel = question ? "Answer" : listening && busy ? "Send note" : "Send";

  const attachmentChips = (Array.isArray(attachedImages) ? attachedImages : []).map((item) =>
    `<span class="fa-app-attachment-chip">
      <span>${escapeHtml(String(item?.name || item?.path || "Image"))}</span>
      <button type="button" data-action="remove-attachment" data-path="${escapeAttr(String(item?.path || ""))}" aria-label="Remove attached image">×</button>
    </span>`,
  ).join("");
  const contextChips = (Array.isArray(contextItems) ? contextItems : []).map((item, index) => {
    const type = String(item?.type || "context");
    const value = type === "file" || type === "project"
      ? String(item?.path || "")
      : type === "link" ? String(item?.url || "") : String(item?.text || "");
    const label = type === "file" || type === "project"
      ? String(item?.path || "").split("/").pop() || String(item?.path || "")
      : value;
    return `<span class="fa-app-attachment-chip fa-app-context-chip">
      <span>${escapeHtml(label)}</span>
      <button type="button" data-action="remove-context-item" data-index="${index}" aria-label="Remove context item">×</button>
    </span>`;
  }).join("");

  const contextMenu = contextMenuOpen
    ? `<div class="fa-app-context-menu" role="menu" aria-label="Add context">
        <button type="button" data-action="attach-image" role="menuitem">${icon("eye")} Attach image</button>
        <button type="button" data-action="context-upload" role="menuitem">${icon("paperclip")} Upload a file</button>
        ${hasProject ? `<button type="button" data-action="context-pick" role="menuitem">${icon("folder")} Pick a project file</button>` : ""}
        <button type="button" data-action="context-link" role="menuitem">${icon("link")} Paste a link</button>
        <button type="button" data-action="context-note" role="menuitem">${icon("file-lines")} Write a note</button>
      </div>`
    : "";
  const contextEntry = contextEntryMode === "link" || contextEntryMode === "note"
    ? `<div class="fa-app-context-entry">
        ${contextEntryMode === "link"
          ? `<label for="context-entry-value">Paste a link</label><input id="context-entry-value" type="url" value="${escapeAttr(contextEntryValue)}" placeholder="https://example.com">`
          : `<label for="context-entry-value">Write a note</label><textarea id="context-entry-value" rows="3" maxlength="4000">${escapeHtml(contextEntryValue)}</textarea>`}
        <div class="fa-app-approval-actions">
          <button type="button" class="fa-app-secondary" data-action="context-entry-add">Add</button>
          <button type="button" class="fa-app-secondary" data-action="context-entry-cancel">Cancel</button>
        </div>
      </div>`
    : "";
  const contextPicker = contextPickerOpen || contextMention
    ? `<div class="fa-app-context-picker" role="listbox" aria-label="Project files">
        ${contextPickerOpen ? `<label class="fw-sr-only" for="context-file-search">Search project files</label><input id="context-file-search" type="search" value="${escapeAttr(contextPickerQuery)}" placeholder="Search project files">` : ""}
        ${Array.isArray(contextPickerFiles) && contextPickerFiles.length
          ? contextPickerFiles.map((path, index) =>
              `<button type="button" role="option" aria-selected="${index === contextPickerSelected}" class="fa-app-context-file${index === contextPickerSelected ? " is-active" : ""}" data-action="context-file-pick" data-path="${escapeAttr(path)}">${escapeHtml(path)}</button>`,
            ).join("")
          : '<p class="fa-app-context-empty">No matching project files.</p>'}
        ${contextPickerOpen ? '<button type="button" data-action="context-entry-cancel">Close</button>' : ""}
      </div>`
    : "";

  const catalogue = Array.isArray(modelCatalogue)
    ? modelCatalogue.filter((item) => item && Array.isArray(item.models))
    : [];
  const chosenModel = String(modelChoice || "");
  const chosenEntry = catalogue.flatMap((item) => item.models).find((item) => String(item.id) === chosenModel);
  const allowedProviders = Array.isArray(providerChoice) ? providerChoice.map(String) : [];
  const providerOn = (id) => allowedProviders.length === 0 || allowedProviders.includes(id);
  const chosenProvider = chosenEntry
    ? String(chosenEntry.provider || String(chosenEntry.id || "").split(":")[0])
    : "";
  const pickerLabel = chosenEntry
    ? `${chosenProvider === "ollama" ? "This computer" : chosenProvider} · ${String(chosenEntry.model)}`
    : "Auto";
  const offCount = catalogue.filter((provider) => !providerOn(String(provider.id))).length;
  const pickerSub = chosenModel
    ? "chosen for this project"
    : offCount
      ? `${offCount} provider${offCount === 1 ? "" : "s"} off for this project`
      : "Automatic (best match)";
  const modelPicker = renderModelPickerPopover({
    models: catalogue,
    modelsError,
    selectedModel: chosenModel,
    selectedProvider: Array.isArray(providerChoice) && providerChoice.length === 1 ? String(providerChoice[0]) : "",
    providerChoice,
    routingMode: selectedRoute,
    favorites: modelFavorites,
    search: modelPickerSearch,
    open: modelBoxOpen,
    activeRail: modelPickerRail || "favorites",
    routeMenuOpen,
    routeLocked: project?.private === true,
    showRoute: flags.showRoutePicker,
  });

  const currentPerms = PERMS_CHOICES.has(permsChoice) ? permsChoice : "smart";
  const activePermsOpt = PERMS_OPTIONS.find((opt) => opt.id === currentPerms) || PERMS_OPTIONS[1];
  // Where the next message goes. With no project open the composer cannot send at all, so it
  // offers the projects that exist instead of a send button that would refuse the message.
  const choiceRows = Array.isArray(projectChoices) ? projectChoices.filter((item) => item && item.path) : [];
  const projectChooser = !hasProject && choiceRows.length
    ? `<div class="fa-app-project-choices" role="group" aria-label="Which project should this go to?">
        <p class="fa-app-project-choices-label">${icon("folder")} Send to</p>
        ${choiceRows.map((item) => `<button type="button" class="fa-app-project-choice" data-action="composer-project" data-project="${escapeAttr(item.path)}">${escapeHtml(item.name)}</button>`).join("")}
      </div>`
    : "";
  const permsPicker = hasProject
    ? `<div class="fa-perms-wrap">
        <button type="button" class="fa-perms-btn${activePermsOpt.danger ? " is-full-access" : ""}" data-action="toggle-perms-picker" aria-expanded="${permsMenuOpen ? "true" : "false"}" title="How actions should be approved">${icon(activePermsOpt.iconName)} <span>${escapeHtml(activePermsOpt.label)}</span> ${icon("chevron-down")}</button>
        ${permsMenuOpen ? `<div class="fa-perms-popover${permsMenuFlip ? " is-flipped" : ""}" role="menu" aria-label="How should actions be approved?">
          <div class="fa-perms-popover-head">How should actions be approved?</div>
          ${PERMS_OPTIONS.map((opt) => `<button type="button" role="menuitemradio" aria-checked="${opt.id === currentPerms}" class="fa-perms-option${opt.id === currentPerms ? " is-active" : ""}${opt.danger ? " is-danger" : ""}" data-action="pick-perms" data-perms="${escapeAttr(opt.id)}">
            ${icon(opt.iconName)}
            <span class="fa-perms-option-body"><strong>${escapeHtml(opt.label)}</strong><small>${escapeHtml(opt.detail)}</small></span>
            ${opt.id === currentPerms ? icon("check") : ""}
          </button>`).join("")}
        </div>` : ""}
      </div>`
    : "";

  const untilControl = !busy && hasProject && (flags.showUntilLoop || experienceLevel !== "never_coded")
    ? `<details class="fa-app-advanced fa-app-until"${untilOpen || until ? " open" : ""}>
        <summary>Keep going until a check passes</summary>
        <label class="fw-sr-only" for="build-until">Command that must pass</label>
        <input id="build-until" name="until" type="text" maxlength="500" autocomplete="off" spellcheck="false" placeholder="A command, for example: pytest -q" value="${escapeAttr(until)}">
      </details>`
    : "";

  // Full access is confirmed by typing a phrase, never by one click, and the dialog appears
  // whether or not a project is open because the choice is remembered for the next one.
  const permsConfirm = permsConfirmOpen
    ? `<div class="fa-perms-confirm" role="dialog" aria-modal="true" aria-labelledby="perms-confirm-title">
        <h3 id="perms-confirm-title">${icon("shield")} Allow full access?</h3>
        <p>Faraday will run commands and change files without asking. This stays on until you choose Ask for approval or Auto.</p>
        <label for="perms-confirm-phrase">Type <strong>${escapeHtml(PERMS_CONFIRM_PHRASE)}</strong> to confirm</label>
        <input id="perms-confirm-phrase" name="perms-confirm-phrase" type="text" autocomplete="off" spellcheck="false" maxlength="80" value="${escapeAttr(permsConfirmText)}" placeholder="${escapeAttr(PERMS_CONFIRM_PHRASE)}" aria-invalid="${permsConfirmError ? "true" : "false"}"${permsConfirmError ? ' aria-describedby="perms-confirm-error"' : ""}>
        ${permsConfirmError ? `<p class="fa-perms-confirm-error" id="perms-confirm-error" role="alert">${escapeHtml(permsConfirmError)}</p>` : ""}
        <div class="fa-perms-confirm-actions">
          <button type="button" class="fa-app-secondary" data-action="cancel-perms-confirm">Cancel</button>
          <button type="button" class="fa-app-primary is-danger" data-action="confirm-perms-full" data-needs="${escapeAttr(PERMS_CONFIRM_PHRASE)}"${String(permsConfirmText || "").trim().toLowerCase() === PERMS_CONFIRM_PHRASE.toLowerCase() ? "" : " disabled"}>Allow full access</button>
        </div>
      </div>`
    : "";
  return `<div class="fa-app-composer-wrap">
    <form class="fa-app-composer" data-action="build-send">
      <label class="fw-sr-only" for="build-prompt">Message Faraday</label>
      <textarea id="build-prompt" name="prompt" rows="2" maxlength="16000" placeholder="${placeholder}"${locked ? " disabled" : ""}>${escapeHtml(draft)}</textarea>
      ${attachmentChips ? `<div class="fa-app-attachment-chips">${attachmentChips}</div>` : ""}
      ${contextChips ? `<div class="fa-app-attachment-chips">${contextChips}</div>` : ""}
      ${contextEntry}${contextPicker}
      ${projectChooser}
      ${untilControl}
      <div class="fa-app-composer-row">
        <div class="fa-app-composer-left">
          <button type="button" class="fa-app-plus-btn" data-action="add-context" aria-label="Add context or image" title="Add file, image, link, or note"${busy ? " disabled" : ""}>${icon("plus")}</button>
          ${contextMenu}
          <input type="file" accept=".txt,.md,.csv,.json,.yaml,.yml,.toml,.xml,.html,.css,.js,.ts,.py,.sh,.sql,.log,.pdf" data-action="context-file" hidden>
          <input type="file" accept="image/png,image/jpeg,image/webp" data-action="attach-file" hidden>
          
          ${modelPicker}
          ${permsPicker}
        </div>
        <div class="fa-app-composer-right">
          <a class="fa-icon-btn" href="/faraday/live.html" title="Voice & live camera" aria-label="Open Live Voice">${icon("mic")}</a>
          ${busy ? '<button type="button" class="fa-app-secondary" data-action="build-stop">Stop</button>' : ""}
          <button type="submit" class="fa-app-primary fa-app-send-circle" data-action="build-send"${locked ? " disabled" : ""}>${sendLabel}</button>
        </div>
      </div>
    </form>
    <p class="fa-app-composer-note">Enter sends · Shift+Enter adds a line</p>
    ${permsConfirm}
  </div>`;
}

export function renderBuildPanel({
  project = {},
  turns = [],
  draft = "",
  busy = false,
  permsConfirmOpen = false,
  permsConfirmText = "",
  permsConfirmError = "",
  listening = false,
  error = "",
  approvals = [],
  routeChoice = "auto",
  modelCatalogue = [],
  modelsError = "",
  modelChoice = "",
  providerChoice = [],
  modelBoxOpen = false,
  routeMenuOpen = false,
  modelPickerSearch = "",
  modelPickerRail = "favorites",
  modelFavorites = [],
  attachedImages = [],
  contextItems = [],
  contextMenuOpen = false,
  contextEntryMode = "",
  contextEntryValue = "",
  contextPickerOpen = false,
  contextPickerFiles = [],
  contextPickerQuery = "",
  contextPickerSelected = 0,
  contextMention = false,
  until = "",
  untilOpen = false,
  permsChoice = "smart",
  permsMenuOpen = false,
  permsMenuFlip = false,
  experienceLevel = "know_a_little",
  showTechnical = false,
  hasPreview = false,
} = {}) {
  const name = String(project?.name || project?.path || "this project");
  const normalizedLevel = normalizeExperience(experienceLevel);
  const flags = uiLevelFlags(normalizedLevel, showTechnical);
  const rows = Array.isArray(turns) ? turns : [];
  const starterItems = starterPromptsForLevel(normalizedLevel, name);
  const starterCards = starterItems.map((item) =>
    `<button type="button" class="fa-starter-card" data-action="starter-prompt" data-prompt="${escapeAttr(item.prompt)}">
      <strong>${icon(item.icon || "sparkles")} ${escapeHtml(item.label)}</strong>
      <span>${escapeHtml(item.prompt)}</span>
    </button>`,
  ).join("");

  const isEmpty = rows.length === 0;
  const heroHead = isEmpty
    ? `<div class="fa-hero-wrap">
        <div class="fa-hero-head">
          <img class="fa-hero-emblem" src="/faraday/assets/media/faraday-mark-180.png" alt="">
          <h1 class="fa-app-chat-title">What should we build in ${escapeHtml(name)}?</h1>
          <p>Describe what you want in plain words — Faraday handles the files and shows a live preview.</p>
        </div>
      </div>`
    : "";

  const conversation = !isEmpty
    ? rows.map((turn, idx) =>
        renderTurn(turn, {
          simpleLabels: normalizedLevel === "never_coded" && !showTechnical,
          showTraces: flags.showTraces || normalizedLevel !== "never_coded",
          hasPreview,
          isLast: idx === rows.length - 1,
        }),
      ).join("")
    : "";

  const seen = new Set();
  for (const item of rows) {
    for (const value of Array.isArray(asObject(item).approvals) ? asObject(item).approvals : []) {
      seen.add(String(asObject(value).id || asObject(value).approval_id || ""));
    }
  }
  const extra = (Array.isArray(approvals) ? approvals : [])
    .filter((value) => !seen.has(String(asObject(value).id || asObject(value).approval_id || "")))
    .map((approval) =>
      renderApprovalCard(approval, "", {
        simpleLabels: normalizedLevel === "never_coded" && !showTechnical,
        collapseTech: flags.simpleLabels,
      }),
    )
    .join("");
  const errorHtml = error ? `<p class="fa-app-build-error" role="alert">${escapeHtml(error)}</p>` : "";
  const composerMarkup = renderComposerBox({
    project,
    turns,
    draft,
    busy,
    listening,
    routeChoice,
    modelCatalogue,
    modelsError,
    modelChoice,
    providerChoice,
    modelBoxOpen,
    routeMenuOpen,
    modelPickerSearch,
    modelPickerRail,
    modelFavorites,
    permsChoice,
    permsMenuOpen,
    permsMenuFlip,
    permsConfirmOpen,
    permsConfirmText,
    permsConfirmError,
    attachedImages,
    contextItems,
    contextMenuOpen,
    contextEntryMode,
    contextEntryValue,
    contextPickerOpen,
    contextPickerFiles,
    contextPickerQuery,
    contextPickerSelected,
    contextMention,
    until,
    untilOpen,
    experienceLevel: normalizedLevel,
    showTechnical,
    hasProject: true,
  });

  if (isEmpty) {
    return `<div class="fa-app-chat is-empty-home">
      <div class="fa-home-stage">
        ${heroHead}
        ${errorHtml}
        ${composerMarkup}
        <div class="fa-starter-grid">${starterCards}</div>
      </div>
    </div>`;
  }

  return `<div class="fa-app-chat">
    <div class="fa-app-conversation" aria-live="polite">${conversation}${extra}</div>
    ${errorHtml}
    ${composerMarkup}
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
    return "Today's computer time is used up. You can add more time from Usage in Settings.";
  }
  if (lowered.includes("no model is configured")) {
    return "Faraday has no AI model to use yet. Start Ollama or connect a free assistant in Connections, then try again.";
  }
  if (lowered.includes("outside the configured roots") || String(error?.code || "") === "workspace_not_allowed") {
    return "That folder is outside your allowed workspaces. Add its path in Settings → Safety → Workspaces to let Faraday work there.";
  }
  if (lowered.includes("bubblewrap")) {
    return "The private safety container needs setup on this computer. Try switching or running setup.";
  }
  if (lowered.includes("too hot") || lowered.includes("thermal")) {
    return "The computer is running hot, so Faraday paused. Try again in a few minutes.";
  }
  return text ? `Something went wrong: ${text}` : "Something went wrong. Please try again.";
}

export function contextPromptLines(items = []) {
  return (Array.isArray(items) ? items : []).flatMap((item) => {
    if (item?.type === "file" && item.path) {
      return [`[Attached file: ${String(item.path)} — read it with fs_read]`];
    }
    if (item?.type === "project" && item.path) {
      return [`[Project file: ${String(item.path)}]`];
    }
    if (item?.type === "link" && item.url) {
      return [`[Link: ${String(item.url)} — fetch it with web_fetch]`];
    }
    if (item?.type === "note" && item.text) {
      return [`[Note: ${String(item.text)}]`];
    }
    return [];
  });
}

/** The @mention the caret is in. An @ inside a word, as in an email address, is not one. */
export function mentionAt(before) {
  const found = String(before).match(/(?:^|\s)@([^\s@]*)$/);
  return found ? { start: String(before).length - found[1].length - 1, query: found[1] } : null;
}

export function projectFilePickerKey(key, selectedIndex, count) {
  if (key === "Escape") {
    return { handled: true, action: "close", selectedIndex };
  }
  if (key === "Enter") {
    return count > 0
      ? { handled: true, action: "select", selectedIndex: Math.max(0, Math.min(selectedIndex, count - 1)) }
      : { handled: false, action: "none", selectedIndex };
  }
  if ((key === "ArrowDown" || key === "ArrowUp") && count > 0) {
    const delta = key === "ArrowDown" ? 1 : -1;
    return {
      handled: true,
      action: "move",
      selectedIndex: (Math.max(0, selectedIndex) + delta + count) % count,
    };
  }
  return { handled: false, action: "none", selectedIndex };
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
  turns = mergeRunApprovals(turns, payload.approvals, runId);
  const index = targetIndex(turns, runId);
  if (index >= 0) {
    const turn = turns[index];
    if (!turn.prompt && run.prompt) turn.prompt = String(run.prompt);
    if (!turn.sessionId && run.session_id) turn.sessionId = String(run.session_id);
    if (!turn.routeBanner && (run.route_banner !== undefined || run.routeBanner !== undefined)) {
      turn.routeBanner = String(run.route_banner ?? run.routeBanner ?? "");
    }
    if (!turn.routeExplanation && (run.route_explanation !== undefined || run.routeExplanation !== undefined)) {
      turn.routeExplanation = run.route_explanation ?? run.routeExplanation;
    }
    turn.worktree = String(run.worktree || turn.worktree || "");
    const hasTerminal = events.some((event) => TERMINAL_STATUSES[String(asObject(event).kind || "")]);
    if (!hasTerminal) turn.status = runStatusToTurnStatus(run.status);
    if (run.reason && !turn.reason) turn.reason = String(run.reason);
  }
  return turns[index >= 0 ? index : 0];
}

export function mergeRunApprovals(turns, approvals, runId = "") {
  const rows = Array.isArray(turns) ? cloneTurns(turns) : [];
  const index = targetIndex(rows, runId);
  if (index < 0 || !Array.isArray(approvals)) return rows;
  const existing = rows[index].approvals;
  const incoming = approvals.filter((item) => item && typeof item === "object");
  rows[index].approvals = incoming.map((item) => {
    const id = String(item.id || item.approval_id || "");
    const prior = existing.find((entry) => String(entry?.id || entry?.approval_id || "") === id);
    return { ...asObject(prior), ...item };
  });
  return rows;
}

export function mergeReattachedTurn(turns, turn) {
  const existing = Array.isArray(turns) ? turns : [];
  if (!existing.length) return [turn];
  const index = existing.findIndex(
    (item) => item && (item.id === turn.id || (turn.runId && item.runId === turn.runId)),
  );
  if (index === -1) return [...existing, turn];
  const prev = existing[index];
  let replacement = hasRoutedDetails(turn.routed) || !hasRoutedDetails(prev?.routed)
    ? turn
    : { ...turn, routed: prev.routed };
  if (!replacement.routeBanner && prev?.routeBanner) {
    replacement = { ...replacement, routeBanner: prev.routeBanner };
  }
  if (!replacement.routeExplanation && prev?.routeExplanation) {
    replacement = { ...replacement, routeExplanation: prev.routeExplanation };
  }
  return existing.map((item, position) => (position === index ? replacement : item));
}
