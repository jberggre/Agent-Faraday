// Action policy for the virtual desktop. Pure: given one action, the step's scope and
// whether a grant is active, it says allow or refuse. Refusals say whether the owner
// can approve the action (needsOwner) or whether it is never allowed.

import type { GuiScope } from "@faraday/protocol";

export type { GuiScope };

export type GuiAction = {
  type: "read" | "navigate" | "type" | "click" | "press";
  target?: string;
  url?: string;
  text?: string;
  fieldName?: string;
  key?: string;
  fromScreenText?: boolean;
};

export type PolicyResult =
  | { allow: true }
  | { allow: false; reason: string; needsOwner: boolean };

const ALLOWED_PROTOCOLS = new Set(["http:", "https:"]);
const SUBMIT_KEYS = new Set(["enter", "return", "kp_enter", "submit"]);
const SENSITIVE_LABEL = /\b(send|pay|delete|sign in|sign-in|log in|login|install|allow|submit|purchase|buy|confirm|transfer)\b/i;
const SENSITIVE_FIELD = /\b(password|passcode|passphrase|pin|secret|token|api[_ -]?key|otp|one[- ]time code)\b/i;
const SECRET_TEXT = /\b(password|passwd|passcode|passphrase|secret|token|api[_ -]?key|private key|one[- ]time code)\b/i;
const LONG_TOKEN = /\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{20,}\b/;
const CARD_OR_ID = /\b(\d{13,19}|\d{3}-\d{2}-\d{4})\b/;

function refuse(reason: string, needsOwner: boolean): PolicyResult {
  return { allow: false, reason, needsOwner };
}

function requiredAction(action: GuiAction): GuiScope["actions"][number] {
  if (action.type === "press") {
    return SUBMIT_KEYS.has((action.key ?? "").toLowerCase()) ? "click" : "type";
  }
  return action.type;
}

function checkUrl(url: string): PolicyResult | { url: URL } {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return refuse("url is not valid", false);
  }
  if (!ALLOWED_PROTOCOLS.has(parsed.protocol)) {
    return refuse(`${parsed.protocol} URLs are never allowed`, false);
  }
  return { url: parsed };
}

export function authorize(
  action: GuiAction,
  scope: GuiScope,
  state: { grantActive: boolean },
): PolicyResult {
  if (!state.grantActive) return refuse("no active grant", false);

  if (action.url !== undefined) {
    const checked = checkUrl(action.url);
    if (!("url" in checked)) return checked;
  }

  const needed = requiredAction(action);
  if (!scope.actions.includes(needed)) {
    return refuse(`action "${needed}" is not in the step's scope`, false);
  }

  if (action.type === "navigate") {
    if (action.url === undefined) return refuse("navigate needs a url", false);
    const host = new URL(action.url).hostname.toLowerCase();
    const allowed = scope.hostnames.some((h) => h.toLowerCase() === host);
    if (!allowed) return refuse(`host ${host} is not in the step's scope`, false);
  }

  if (action.type === "type") {
    if (!action.fieldName) return refuse("type needs a named field", false);
    if (action.fromScreenText) return refuse("text read from a screen is never typed", false);
    if (SENSITIVE_FIELD.test(action.fieldName)) return refuse("credential fields are never typed by Faraday", false);
    const text = action.text ?? "";
    if (SECRET_TEXT.test(text) || LONG_TOKEN.test(text) || CARD_OR_ID.test(text)) {
      return refuse("text looks like a secret or identifier", false);
    }
  }

  if (action.type === "press" && needed === "click") {
    return refuse("submitting with Enter needs the owner", true);
  }

  if (action.type === "click" || action.type === "type" || action.type === "press") {
    const label = `${action.target ?? ""} ${action.fieldName ?? ""}`;
    if (SENSITIVE_LABEL.test(label)) return refuse("this action needs the owner", true);
  }

  return { allow: true };
}
