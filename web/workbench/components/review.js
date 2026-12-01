import { escapeAttr, escapeHtml } from "../ui.js";

/** The button under a finished turn. */
export function renderReviewButton(runId) {
  return runId ? `<button type="button" class="fa-app-secondary" data-action="review-open" data-run-id="${escapeAttr(runId)}">What happened</button>` : "";
}

const list = (title, items) => items.length
  ? `<h3>${escapeHtml(title)}</h3><ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : "";
const array = (value) => (Array.isArray(value) ? value : []);

/** What one run did. It only reports what was recorded. */
export function renderReviewPanel(found) {
  if (!found || typeof found !== "object") return "";
  const rows = array(found.timeline).map((item) => {
    const times = Number(item?.times) > 1 ? ` ×${Number(item.times)}` : "";
    const at = Number.isFinite(item?.at) ? `${item.at} s` : "";
    return `<li class="${item?.ok === false ? "is-bad" : "is-ok"}"><span>${escapeHtml(at)}</span> ${escapeHtml(String(item?.what || ""))}${times}</li>`;
  }).join("");
  const facts = [found.model, found.steps ? `${found.steps} steps` : "", Number.isFinite(found.seconds) ? `${found.seconds} s` : ""].filter(Boolean).join(", ");
  return `<section class="fa-app-inline-diff fa-app-review" aria-label="What happened in this turn">
    <div class="fa-app-inline-diff-head"><strong>What happened</strong>
      <button type="button" class="fa-app-secondary" data-action="review-close">Close</button></div>
    ${found.message ? `<p role="status">${escapeHtml(found.message)}</p>` : `<p>${escapeHtml(String(found.ending || ""))}${facts ? ` ${escapeHtml(facts)}.` : ""}</p>
    ${list("What went wrong", array(found.notes))}
    ${list("Next time", array(found.advice))}
    ${list("Changed", array(found.changed))}
    ${list("Asked", array(found.asked).map((item) => `${item?.what || ""}: ${item?.answer || ""}`))}
    ${rows ? `<h3>Step by step</h3><ol class="fa-app-review-steps">${rows}</ol>` : ""}`}
  </section>`;
}

export async function openReview({ api, runId, describe = String }) {
  try {
    return { ...(await api.get(`/workbench/runs/${encodeURIComponent(runId)}/review`)), runId };
  } catch (error) {
    return { runId, message: `Could not read it: ${describe(error)}` };
  }
}
