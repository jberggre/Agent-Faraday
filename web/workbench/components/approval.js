import { escapeAttr, escapeHtml, fmtTime, statusBadge } from "../ui.js";

const NEVER_STANDING_ACTIONS = new Set(["purchase", "payment", "create_account", "delete", "money_transfer", "live_trading", "other_account"]);

// What the owner must see before approving: whether the call reaches the
// network and whether it runs outside the sandbox.
function approvalBadges(approval) {
  const badges = [];
  const sites = (Array.isArray(approval?.sites) ? approval.sites : []).map(String).filter(Boolean);
  if (approval?.network) badges.push(sites.length ? `network: only ${sites.join(", ")}` : "network on");
  for (const key of Array.isArray(approval?.keys) ? approval.keys : []) badges.push(`uses ${key}`);
  const unsandboxed = approval?.sandbox === "off" || Boolean(approval?.sandbox_note);
  if (unsandboxed && (approval?.kind === "shell" || approval?.tool === "shell_run" || approval?.tool === "test_run")) {
    badges.push("no sandbox");
  }
  return badges
    .map((label) => `<span class="fw-badge fw-badge--bad fw-approval-badge">${escapeHtml(label)}</span>`)
    .join("");
}

function approvalArguments(value) {
  if (value === undefined || value === null) return "";
  if (typeof value === "object" && !Array.isArray(value) && Object.keys(value).length === 0) return "";
  let text;
  try {
    text = JSON.stringify(value, null, 2);
  } catch {
    text = String(value);
  }
  return `<pre class="fw-code fw-approval-arguments">${escapeHtml(text)}</pre>`;
}

function renderQuestion(approval, id, runId, pending, status) {
  const ids = `data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}"`;
  const choices = Array.isArray(approval?.arguments?.choices) ? approval.arguments.choices : [];
  const buttons = choices
    .map((choice) => `<button type="button" class="fw-btn" data-action="answer" data-answer="${escapeHtml(String(choice))}" ${ids}>${escapeHtml(String(choice))}</button>`)
    .join("");
  return `<section class="fw-approval${pending ? "" : " is-decided"}" data-approval="${escapeHtml(id)}" data-status="${escapeHtml(status)}">
    <header><div><strong>Question</strong></div>${statusBadge(status)}</header>
    <p class="fw-approval-target">${escapeHtml(approval?.target || "")}</p>
    ${pending ? `<div class="fw-approval-actions">${buttons}<button type="button" class="fw-btn" data-action="answer" ${ids}>Type an answer</button><button type="button" class="fw-btn" data-action="answer-skip" ${ids}>Let Faraday decide</button></div>` : ""}
  </section>`;
}

function renderScreenApproval(approval, id, runId, pending, status) {
  const picture = typeof approval?.picture === "string"
    && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(approval.picture)
    ? `<img class="fw-screen-approval-picture" alt="Screen preview with the target marked" style="max-width:100%;height:auto" src="${escapeHtml(approval.picture)}">`
    : "";
  const imageLabel = approval?.whole_window ? "Whole window shown." : "Target crop shown.";
  return `<section class="fw-approval fw-approval--screen${pending ? "" : " is-decided"}" data-approval="${escapeHtml(id)}" data-status="${escapeHtml(status)}">
    <header><div><strong>${pending ? "Screen approval required" : `Screen approval ${escapeHtml(status)}`}</strong><span>${escapeHtml(approval?.tool || "screen action")}</span></div>${statusBadge(status)}</header>
    <p class="fw-approval-target">${escapeHtml(approval?.target || "Screen action")}</p>
    ${picture}
    <p class="fw-approval-reason">${imageLabel}</p>
    ${approval?.text_so_far ? `<p class="fw-approval-reason">Text typed so far: <q>${escapeHtml(approval.text_so_far)}</q></p>` : ""}
    ${approval?.screen_text ? `<p class="fw-approval-reason">Text to type: <q>${escapeHtml(approval.screen_text)}</q></p>` : ""}
    ${approval?.reason ? `<p class="fw-approval-reason">Why: <q>${escapeHtml(approval.reason)}</q></p>` : ""}
    ${pending ? `<p class="fw-muted">One action only · expires ${escapeHtml(fmtTime(approval?.expires_at))}. No remembered approval.</p><div class="fw-approval-actions"><button type="button" class="fw-btn fw-btn--primary" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="true">Allow once</button><button type="button" class="fw-btn fw-btn--danger" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="false">Deny</button></div>` : ""}
  </section>`;
}

export function renderApproval(approval, runId = "") {
  const id = approval?.id || "";
  if (!id) return "";
  const status = approval?.status || "pending";
  const pending = status === "pending";

  // Unified outward approval card.
  if (approval?.kind === "outward" || approval?.action_kind) {
    const actionKind = String(approval.action_kind || "");
    const recipients = Array.isArray(approval.recipients) ? approval.recipients : [];
    const badges = approvalBadges(approval);

    let purchaseDetails = "";
    if (actionKind === "purchase") {
      const item = escapeHtml(approval.item || "");
      const store = escapeHtml(approval.store || "");
      const total = escapeHtml(approval.total_with_fees || "");
      const pm = escapeHtml(approval.payment_method || "");
      purchaseDetails = [
        item ? `<p class="fw-approval-item"><strong>Item:</strong> ${item}</p>` : "",
        store ? `<p class="fw-approval-store"><strong>Store:</strong> ${store}</p>` : "",
        total ? `<p class="fw-approval-total"><strong>Total with fees:</strong> ${total}</p>` : "",
        pm ? `<p class="fw-approval-payment"><strong>Payment method:</strong> ${pm}</p>` : "",
      ].filter(Boolean).join("");
    }

    const dontAskBtn = (pending && !NEVER_STANDING_ACTIONS.has(actionKind) && approval.allow_dont_ask_again && recipients.length > 0)
      ? `<button type="button" class="fw-btn fw-btn--small" data-grant-standing="true">Don't ask again for this recipient</button>`
      : "";

    return `<section class="fw-approval${pending ? "" : " is-decided"}" data-approval="${escapeHtml(id)}" data-status="${escapeHtml(status)}">
      <header><div><strong>${escapeHtml(actionKind)}</strong></div>${statusBadge(status)}</header>
      ${recipients.length ? `<p class="fw-approval-target">To: ${escapeHtml(recipients.join(", "))}</p>` : ""}
      ${purchaseDetails}
      <pre class="fw-code">${escapeHtml(approval.content || "")}</pre>
      ${pending ? `<div class="fw-approval-actions"><button type="button" class="fw-btn fw-btn--primary" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="true">Approve once</button><button type="button" class="fw-btn fw-btn--danger" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="false">Deny</button>${dontAskBtn}</div>` : ""}
    </section>`;
  }

  if (approval?.kind === "question") return renderQuestion(approval, id, runId, pending, status);
  if (approval?.kind === "screen") return renderScreenApproval(approval, id, runId, pending, status);
  const tool = approval?.tool || approval?.kind || "tool";
  const badges = approvalBadges(approval);
  const allowTurn = pending && !approval?.network && ["write", "shell"].includes(String(approval?.kind || ""))
    ? `<button type="button" class="fw-btn" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="true" data-grant-run="true">Allow all this turn</button>`
    : "";
  return `<section class="fw-approval${pending ? "" : " is-decided"}" data-approval="${escapeHtml(id)}" data-status="${escapeHtml(status)}">
    <header><div><strong>${pending ? "Approval required" : `Approval ${escapeHtml(status)}`}</strong><span>${escapeHtml(tool)}</span></div>${statusBadge(status)}</header>
    ${badges ? `<p class="fw-approval-badges">${badges}</p>` : ""}
    <p class="fw-approval-target">${escapeHtml(approval?.target || "No target preview")}</p>
    ${approval?.reason ? `<p class="fw-approval-reason">${escapeHtml(approval.reason)}</p>` : ""}
    ${approval?.sandbox_note ? `<p class="fw-approval-reason">${escapeHtml(approval.sandbox_note)}</p>` : ""}
    ${approval?.diff ? `<pre class="fw-code fw-code--diff">${escapeHtml(approval.diff)}</pre>` : approvalArguments(approval?.arguments)}
    ${pending ? `<p class="fw-muted">Single-use · expires ${escapeHtml(fmtTime(approval?.expires_at))}. Nothing runs until you approve.</p><div class="fw-approval-actions"><button type="button" class="fw-btn fw-btn--primary" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="true">Approve once</button><button type="button" class="fw-btn fw-btn--danger" data-action="approve" data-run="${escapeHtml(runId)}" data-approval-id="${escapeHtml(id)}" data-approved="false">Deny</button>${allowTurn}</div>` : ""}
  </section>`;
}

export function renderApprovals(approvals = [], runId = "") {
  return approvals.map((item) => renderApproval(item, runId)).join("");
}

export function renderStandingGrants(grants = []) {
  const list = Array.isArray(grants) ? grants : [];
  const rows = list.length
    ? list.map((g) => {
        const actionKind = escapeHtml(g?.action_kind || "");
        const recipient = escapeHtml(g?.recipient || "");
        const createdAt = escapeHtml(g?.created_at || "");
        const grantId = escapeAttr(g?.id || "");
        return `<div class="fa-standing-grant-row">
      <strong>${actionKind}</strong> → ${recipient}
      <small>${createdAt}</small>
      <button type="button" class="fw-btn fw-btn--small" data-action="revoke-standing-grant" data-grant-id="${grantId}">Revoke</button>
    </div>`;
      }).join("")
    : '<p class="fa-app-dash-empty">No remembered approvals yet.</p>';
  return `<section class="fa-settings-group">
    <h3>Remembered approvals</h3>
    ${rows}
  </section>`;
}
