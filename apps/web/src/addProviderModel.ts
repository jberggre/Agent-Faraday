// Add-provider wizard: view models, step state, validation and plain-word results. Pure, no React, no fetch.
import type { ProviderEntry, ProviderTestResult } from "./providerApi.ts";

export type WizardStep = "provider" | "identity" | "config";

export const WIZARD_STEPS: { id: WizardStep; label: string }[] = [
  { id: "provider", label: "Provider" },
  { id: "identity", label: "Identity" },
  { id: "config", label: "Config" },
];

const ORDER: WizardStep[] = ["provider", "identity", "config"];

export interface WizardState {
  step: WizardStep;
  providerId: string | null;
  /** A key was saved in this visit. The page never shows the key itself. */
  keySaved: boolean;
  /** The provider was added to Faraday in this visit. Test needs this. */
  added: boolean;
}

export const EMPTY_WIZARD: WizardState = { step: "provider", providerId: null, keySaved: false, added: false };

/** The daemon serves POST /api/providers/openrouter/oauth/start. */
export const OPENROUTER_OAUTH_ROUTE_EXISTS = true;

export const HAND_ONLY_NOTE ="Faraday cannot add this one. You use it by hand in your own terminal.";

export function nextStep(step: WizardStep): WizardStep {
  return ORDER[Math.min(ORDER.indexOf(step) + 1, ORDER.length - 1)] ?? step;
}

export function prevStep(step: WizardStep): WizardStep {
  return ORDER[Math.max(ORDER.indexOf(step) - 1, 0)] ?? step;
}

export function canOpenStep(state: WizardState, step: WizardStep): boolean {
  return step === "provider" || state.providerId !== null;
}

/** Picking a provider moves to Identity. A different provider starts with no saved key and no add. */
export function chooseProvider(state: WizardState, id: string): WizardState {
  if (id === state.providerId) return { ...state, step: "identity" };
  return { step: "identity", providerId: id, keySaved: false, added: false };
}

export function goToStep(state: WizardState, step: WizardStep): WizardState {
  return canOpenStep(state, step) ? { ...state, step } : state;
}

export type IdentityKind = "key" | "oauth" | "cli" | "hand-only";

export function identityKind(entry: ProviderEntry): IdentityKind {
  if (entry.handUseOnly) return "hand-only";
  if (entry.auth === "oauth-pkce") return "oauth";
  if (entry.auth === "cli-login") return "cli";
  return "key";
}

export interface ProviderTileView {
  id: string;
  label: string;
  note: string;
  signupUrl: string | null;
  action: "add" | "hand-only";
  /** Everything a person reads on the tile, in order. */
  text: string;
}

export function providerTileView(entry: ProviderEntry): ProviderTileView {
  const action = entry.handUseOnly ? "hand-only" : "add";
  const signupUrl = entry.signup ? entry.signup : null;
  const parts = [entry.label, entry.cardNote, signupUrl ?? "", action === "hand-only" ? HAND_ONLY_NOTE : ""];
  return {
    id: entry.id,
    label: entry.label,
    note: entry.cardNote,
    signupUrl,
    action,
    text: parts.filter((part) => part.length > 0).join("\n"),
  };
}

export function identityStatus(input: { hasSecret: boolean; keySaved: boolean }): string {
  return input.hasSecret || input.keySaved ? "Key saved" : "No key saved yet";
}

export function validateKey(value: string): string | null {
  return value.trim().length === 0 ? "Paste your key first." : null;
}

export function validateModel(model: string): string | null {
  return model.trim().length === 0 ? "Choose or type a model name." : null;
}

export function needsAccountId(entry: Pick<ProviderEntry, "baseUrlTemplate">): boolean {
  return Boolean(entry.baseUrlTemplate);
}

export function validateAccountId(entry: Pick<ProviderEntry, "baseUrlTemplate">, accountId: string): string | null {
  if (!needsAccountId(entry)) return null;
  return accountId.trim().length === 0 ? "Enter your account ID first." : null;
}

export function buildAddProviderPayload(model: string, accountId?: string): { model: string; accountId?: string } {
  const trimmedAccountId = accountId?.trim() ?? "";
  return trimmedAccountId.length > 0
    ? { model: model.trim(), accountId: trimmedAccountId }
    : { model: model.trim() };
}

/** CLI-login providers are used through their own CLI sign-in window, so Step 2 ends the wizard. */
export function endsAfterIdentity(entry: ProviderEntry): boolean {
  return identityKind(entry) === "cli";
}

/** Add needs a saved key for key providers. CLI and OAuth providers hold their own sign-in. */
export function canAddProvider(entry: ProviderEntry, keySaved: boolean): boolean {
  const kind = identityKind(entry);
  if (kind === "hand-only") return false;
  return kind === "key" ? keySaved : true;
}

export function oauthSignInState(routeExists: boolean): { enabled: boolean; note: string } {
  return routeExists
    ? { enabled: true, note: "Opens OpenRouter so you can approve this app." }
    : { enabled: false, note: "Sign in with OpenRouter is coming soon. Paste a key below instead." };
}

export interface TestOutcome {
  tone: "ok" | "bad";
  message: string;
}

/** Turns the daemon's test status into a sentence a person can act on. Raw error text is never shown. */
export function testOutcome(result: ProviderTestResult): TestOutcome {
  if (result.ok) return { tone: "ok", message: "Connected. The model answered." };
  const status = result.status;
  if (status === "needs sign-in") return { tone: "bad", message: "The key was refused. Save a new key, then test again." };
  if (status === "not added") return { tone: "bad", message: "Add this provider first, then test." };
  if (status === "no key saved") return { tone: "bad", message: "No key is saved yet. Save one in step 2, then test." };
  const http = /^rejected \(HTTP (\d+)\)$/.exec(status);
  if (http) return { tone: "bad", message: `The provider turned the request away (error ${http[1]}). Check the model name and try again.` };
  if (status.startsWith("unreachable")) return { tone: "bad", message: "Could not reach the provider. Check your internet connection and try again." };
  return { tone: "bad", message: "The test did not work. Try again." };
}
