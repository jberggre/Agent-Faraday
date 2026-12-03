/** Connect an AI assistant: choose it, sign in with its own program, then check it answers.
 *
 * Signing in always happens in the assistant's own program, in a terminal the owner
 * types into, so Faraday never sees a password or a token. Faraday can open that
 * terminal for the owner, and afterwards asks the assistant one tiny question to
 * confirm it is connected.
 */

import { escapeAttr, escapeHtml, icon } from "../ui.js";
import { AI_ASSISTANTS, measuredAssistantState } from "../views/connections-hub.js";

const STEPS = ["Provider", "Sign in", "Check"];

function assistantById(id) {
  return AI_ASSISTANTS.find((item) => item.id === id) || null;
}

function helperRows(setup) {
  return Array.isArray(setup?.helpers) ? setup.helpers : [];
}

/** The helper to sign in for an assistant: one that needs it first, then the first installed. */
export function signinHelperName(id, setup) {
  const assistant = assistantById(id);
  if (!assistant?.helpers) return "";
  const rows = helperRows(setup).filter((row) => assistant.helpers.includes(String(row?.name || "")));
  const pick = rows.find((row) => row.state === "needs_sign_in")
    || rows.find((row) => row.state !== "not_installed" && row.state !== "blocked")
    || rows[0];
  return pick ? String(pick.name) : "";
}

function stepper(step) {
  return `<ol class="fa-signin-steps">${STEPS.map((label, index) => {
    const number = index + 1;
    const state = number === step ? " is-current" : number < step ? " is-done" : "";
    return `<li class="fa-signin-step${state}"><span class="fa-signin-step-num">${number}</span> ${escapeHtml(label)}</li>`;
  }).join("")}</ol>`;
}

function stepProvider(setup) {
  const choices = AI_ASSISTANTS.filter((item) => !item.backendGap && (item.helpers || item.localModels));
  return `<p class="fa-signin-lead">Choose the assistant to connect.</p>
    <div class="fa-signin-grid">${choices.map((item) => {
      const measured = measuredAssistantState(item.id, setup) || { status: "", tone: "muted" };
      return `<button type="button" class="fa-signin-choice" data-action="signin-pick" data-assistant="${escapeAttr(item.id)}">
        <strong>${escapeHtml(item.name)}</strong>
        <span class="fa-connections-status fa-connections-status--${escapeAttr(measured.tone)}">${escapeHtml(measured.status)}</span>
      </button>`;
    }).join("")}</div>`;
}

function stepSignIn(signin, setup) {
  const assistant = assistantById(signin.id);
  if (assistant?.localModels) {
    return `<p class="fa-signin-lead">${escapeHtml(assistant.name)} runs on this computer and needs no account.</p>
      <p>If it is not running, start it in a terminal:</p>
      <div class="fa-signin-command"><code>ollama serve</code><button type="button" class="fa-device-copy" data-action="copy-code">Copy</button></div>
      <footer class="fa-signin-foot">
        <button type="button" class="fa-app-secondary" data-action="signin-back">Back</button>
        <button type="button" class="fa-app-primary" data-action="signin-next">Next: check</button>
      </footer>`;
  }
  const name = signinHelperName(signin.id, setup);
  const row = helperRows(setup).find((item) => item.name === name) || {};
  const command = String(signin.opened?.command || row.command || name || "");
  const hint = String(signin.opened?.hint || row.hint || "");
  const opened = signin.opened
    ? signin.opened.opened
      ? '<p class="fa-signin-note is-ok">A terminal window opened. Finish signing in there, then come back and press "Next: check".</p>'
      : `<p class="fa-signin-note">${escapeHtml(signin.opened.why || "Run the command yourself in a terminal.")}</p>`
    : "";
  return `<p class="fa-signin-lead">Sign in to ${escapeHtml(assistant?.name || name)} with its own program. You type your account details there; Faraday never sees your password or tokens.</p>
    ${hint ? `<p class="fa-signin-hint">${escapeHtml(hint)}</p>` : ""}
    <div class="fa-signin-command"><code>${escapeHtml(command)}</code><button type="button" class="fa-device-copy" data-action="copy-code">Copy</button></div>
    ${signin.error ? `<p class="fa-app-dash-error" role="alert">${escapeHtml(signin.error)}</p>` : ""}
    ${opened}
    <footer class="fa-signin-foot">
      <button type="button" class="fa-app-secondary" data-action="signin-back">Back</button>
      <button type="button" class="fa-app-secondary" data-action="signin-terminal" data-helper="${escapeAttr(name)}"${signin.busy ? " disabled" : ""}>${icon("bolt")} Open sign-in</button>
      <button type="button" class="fa-app-primary" data-action="signin-next">Next: check</button>
    </footer>`;
}

function stepCheck(signin, setup) {
  const assistant = assistantById(signin.id);
  const label = assistant?.name || signin.id;
  const result = signin.result;
  let outcome = '<p class="fa-signin-lead">Faraday will ask it one tiny question to confirm it answers. This uses one request from its allowance.</p>';
  if (assistant?.localModels) {
    const measured = measuredAssistantState(signin.id, setup);
    outcome = measured?.status === "Ready"
      ? `<p class="fa-signin-note is-ok">${escapeHtml(label)} is running: ${escapeHtml(measured.detail)}.</p>`
      : `<p class="fa-signin-note">${escapeHtml(measured?.detail || "Ollama is not answering yet.")}</p>`;
  } else if (signin.busy) {
    outcome = '<p class="fa-signin-note">Asking…</p>';
  } else if (result?.ok) {
    outcome = `<p class="fa-signin-note is-ok">${escapeHtml(label)} is connected. Faraday can use it now.</p>`;
  } else if (result) {
    outcome = `<p class="fa-signin-note">${escapeHtml(label)} did not answer: ${escapeHtml(result.reason || "no answer")}. Finish signing in, then check again.</p>`;
  }
  const checkButton = assistant?.localModels
    ? '<button type="button" class="fa-app-secondary" data-action="signin-refresh">Check again</button>'
    : `<button type="button" class="fa-app-secondary" data-action="signin-check" data-helper="${escapeAttr(signinHelperName(signin.id, setup))}"${signin.busy ? " disabled" : ""}>${result ? "Check again" : "Check"}</button>`;
  return `${outcome}
    <footer class="fa-signin-foot">
      <button type="button" class="fa-app-secondary" data-action="signin-back">Back</button>
      ${checkButton}
      <button type="button" class="fa-app-primary" data-action="close-modal">Done</button>
    </footer>`;
}

export function renderSigninModal({ signin = null, setup = null } = {}) {
  const value = signin && typeof signin === "object" ? signin : { step: 1 };
  const step = value.id ? Math.min(3, Math.max(1, Number(value.step) || 2)) : 1;
  const body = step === 1 ? stepProvider(setup) : step === 2 ? stepSignIn(value, setup) : stepCheck(value, setup);
  return `<div class="fa-modal-backdrop" role="dialog" aria-modal="true" aria-label="Connect an assistant">
    <div class="fa-modal-card fa-signin-card">
      <header class="fa-modal-head">
        <h2>Connect an assistant</h2>
        <button type="button" class="fa-icon-btn" data-action="close-modal" aria-label="Close">${icon("xmark")}</button>
      </header>
      ${stepper(step)}
      <div class="fa-modal-body">${body}</div>
    </div>
  </div>`;
}
