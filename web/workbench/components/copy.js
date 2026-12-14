import { escapeAttr, escapeHtml } from "../ui.js";

const SLOW = { timeoutMs: 150000 }; // git may have a large project to look through
const REVIEW_SLOW = { timeoutMs: 900000 }; // cloud reviewer may inspect a full diff
const s = (count) => (count === 1 ? "" : "s");

export function renderDiffLines(text) {
  return String(text || "").split("\n").map((line) => {
    const kind = line.startsWith("+") ? "add" : line.startsWith("-") ? "remove" : line.startsWith("@@") ? "hunk" : "";
    return `<code class="fa-app-diff-line${kind ? ` fa-app-diff-${kind}` : ""}">${escapeHtml(line)}</code>`;
  }).join("");
}

/** The button that opens the panel, for a conversation that works in its own copy of the project. */
export function renderCopyButton(turns, busy = false) {
  const rows = Array.isArray(turns) ? turns : [];
  const turn = [...rows].reverse().find((item) => item?.worktree);
  if (!turn || busy || turn !== rows[rows.length - 1]) return "";
  return `<button type="button" class="fa-app-secondary" data-action="copy-open" data-run-id="${escapeAttr(turn.runId || turn.id || "")}">See what is not in your project yet</button>`;
}

/** What is in the conversation's own copy and not in the project. Nothing here acts on its own. */
export function renderCopyPanel(copy) {
  if (!copy || typeof copy !== "object") return "";
  const files = Array.isArray(copy.files) ? copy.files : [];
  const run = escapeAttr(copy.runId || "");
  const off = copy.busy ? " disabled" : "";
  const message = copy.message ? `<p class="fa-app-copy-message" role="status">${escapeHtml(copy.message)}</p>` : "";
  const rev = copy.review && typeof copy.review === "object" ? copy.review : null;
  const revNote = rev?.guarded && rev?.approved
    ? `<p class="fa-app-copy-message">Approved by cloud reviewer <strong>${escapeHtml(rev.provider || "cloud")}</strong>.</p>`
    : rev?.guarded && rev?.verdict === "reject"
      ? `<p class="fa-app-copy-message" role="alert">Cloud reviewer <strong>${escapeHtml(rev.provider || "cloud")}</strong> did not approve:${rev.summary ? ` ${escapeHtml(rev.summary)}` : ""}</p>`
      : "";
  const list = copy.withheld
    ? `<p>This project is guarded. Changes stay hidden until a cloud reviewer approves this exact change.</p>`
    : files.length
      ? `<p>${files.length} file${s(files.length)} changed in this conversation's own copy. Your project folder does not have ${files.length === 1 ? "it" : "them"} yet.</p>
         <ul class="fa-app-changes-list">${files.map((name) => `<li>${escapeHtml(name)}</li>`).join("")}</ul>
         <pre class="fa-app-diff">${renderDiffLines(copy.diff)}</pre>`
      : copy.loaded ? "<p>Your project folder has everything from this conversation.</p>" : "";
  const askReview = copy.withheld
    ? `<button type="button" class="fa-app-primary" data-action="copy-review" data-run-id="${run}"${off}>Request cloud review</button>`
    : "";
  const bring = !copy.withheld && files.length
    ? `<button type="button" class="fa-app-primary" data-action="copy-bring" data-run-id="${run}"${off}>Bring into my project</button>`
    : "";
  const drop = !copy.withheld && copy.loaded && !files.length
    ? `<button type="button" class="fa-app-secondary" data-action="copy-drop" data-run-id="${run}"${off}>Remove this copy</button>`
    : "";
  return `<section class="fa-app-inline-diff" aria-label="This conversation's own copy">
    <div class="fa-app-inline-diff-head"><strong>This conversation's own copy</strong>
      <button type="button" class="fa-app-secondary" data-action="copy-close">Close</button></div>
    ${list}${revNote}${message}<div class="fa-app-approval-actions">${askReview}${bring}${drop}</div>
  </section>`;
}

/** Asked before a new conversation starts in a project with uncommitted work. */
export function renderTreeChoice(choice) {
  if (!choice?.message) return "";
  return `<section class="fa-app-approval" aria-label="Where should this conversation work?">
    <p class="fa-app-approval-question">Where should this conversation work?</p>
    <p class="fa-app-approval-target">It can have its own copy of your project, but ${escapeHtml(choice.message)}.</p>
    <div class="fa-app-approval-actions">
      <button type="button" class="fa-app-primary" data-action="tree-choice" data-choice="off">Work in my folder</button>
      <button type="button" class="fa-app-secondary" data-action="tree-choice" data-choice="commit">Own copy, without those changes</button>
      <button type="button" class="fa-app-secondary" data-action="tree-choice" data-choice="">Not now</button>
    </div>
  </section>`;
}

const at = (runId) => `/workbench/runs/${encodeURIComponent(runId)}/copy`;

/** Each step returns the panel's next state and never throws. */
export async function openCopy({ api, runId, message = "", describe = String }) {
  try {
    const found = await api.get(at(runId), {}, SLOW);
    return {
      runId, loaded: true, message, files: Array.isArray(found.files) ? found.files.map(String) : [],
      diff: String(found.diff || ""), digest: String(found.digest || ""),
      withheld: Boolean(found.withheld), review: found.review || null,
    };
  } catch (error) {
    return { runId, loaded: false, files: [], message: describe(error) };
  }
}

export async function reviewCopy({ api, copy, describe = String }) {
  try {
    const done = await api.post(`${at(copy.runId)}/review`, {}, REVIEW_SLOW);
    const msg = done?.approved
      ? `Approved by ${String(done.provider || "cloud reviewer")}.`
      : String(done?.reason || (done?.verdict === "reject" ? "The cloud reviewer rejected this change." : "Review did not approve this change."));
    return await openCopy({ api, runId: copy.runId, message: msg, describe });
  } catch (error) {
    return await openCopy({ api, runId: copy.runId, message: `Review failed: ${describe(error)}`, describe });
  }
}

export async function bringCopy({ api, copy, describe = String }) {
  try {
    const done = await api.post(`${at(copy.runId)}/bring`, { digest: copy.digest }, SLOW);
    const count = Array.isArray(done.files) ? done.files.length : 0;
    return await openCopy({ api, runId: copy.runId, message: `Brought ${count} file${s(count)} into your project. Nothing was committed.`, describe });
  } catch (error) {
    // What is shown may be out of date, so it is read again beside the reason.
    const now = await openCopy({ api, runId: copy.runId, describe });
    if (!now.loaded) return { ...now, message: `Faraday did not confirm it: ${describe(error)}` };
    const message = now.files.length
      ? `Nothing was changed: ${describe(error)}`
      : "Your project has the work, though the answer was lost on the way.";
    return { ...now, message };
  }
}

export async function dropCopy({ api, copy, confirm, describe = String }) {
  if (!confirm?.("Remove this conversation's own copy? Its work stays on its branch in git.")) return copy;
  try {
    const done = await api.post(`${at(copy.runId)}/drop`, {}, SLOW);
    return { runId: copy.runId, loaded: false, files: [], message: `Removed. The branch ${String(done.branch || "")} is kept.` };
  } catch (error) {
    return { ...copy, message: `It was not removed: ${describe(error)}` };
  }
}
