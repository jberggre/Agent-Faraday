// What state a connector is in, and the one plain-words step the owner should take next.

import type { ConnectorEntry } from "./catalog.ts";
import type { DetectedConnector } from "./detect.ts";

export type ConnectionState = "not_installed" | "installed" | "needs_login" | "connected";

/** Result of the entry's proofCommand, or null when it was never run. */
export type ConnectionProof = { passed: boolean; at?: number } | null;

export function connectionState(
  entry: ConnectorEntry,
  detected: DetectedConnector | undefined,
  proof: ConnectionProof,
): ConnectionState {
  if (!detected || !detected.found) return "not_installed";
  if (!proof) return "installed";
  if (proof.passed) return "connected";
  return "needs_login";
}

/** One sentence, plain English, no code or punctuation noise. Says what the owner does next. */
export function nextStep(
  entry: ConnectorEntry,
  detected: DetectedConnector | undefined,
  proof: ConnectionProof,
): string {
  const state = connectionState(entry, detected, proof);

  if (state === "not_installed") {
    return `Install ${entry.name} to get started.`;
  }

  if (state === "installed") {
    if (entry.userOperatedOnly) {
      return `You can use ${entry.name} by hand in a terminal.`;
    }
    return `Run a quick check to confirm ${entry.name} works.`;
  }

  if (state === "needs_login") {
    if (entry.loginSteps.length > 0) {
      return entry.loginSteps[0];
    }
    return `Log in to ${entry.name} to continue.`;
  }

  // connected
  return `${entry.name} is ready.`;
}