// Connection views for the marketplace and wizard: catalog + scan + proof, and the
// guarded check and install actions. Pure functions take their inputs as arguments;
// realDetectDeps() is the only place that touches the filesystem.

import { accessSync, constants, existsSync, statSync } from "node:fs";
import { delimiter } from "node:path";
import type { ConnectionInstallPlan, ConnectionState, ConnectionView, Passport } from "@faraday/protocol";
import type { ConnectorEntry } from "./catalog.ts";
import { scanConnectors, type DetectDeps, type DetectedConnector } from "./detect.ts";
import { connectionState, nextStep, type ConnectionProof } from "./state.ts";

/** Filesystem deps for scanConnectors. Reads PATH and checks files only. Never runs a binary. */
export function realDetectDeps(env: NodeJS.ProcessEnv = process.env): DetectDeps {
  return {
    pathDirs: (env.PATH ?? "").split(delimiter).filter(Boolean),
    exists: (path) => existsSync(path) && statSync(path).isFile(),
    isExecutable: (path) => {
      try {
        accessSync(path, constants.X_OK);
        return true;
      } catch {
        return false;
      }
    },
  };
}

/**
 * Maps the version-aware helper passport to a connection proof.
 * proven: passed. A failed run leaves evidence without proven: failed.
 * Never run, lapsed, or unavailable: null (installed, check not yet passed).
 */
export function proofFromPassport(passport: Passport | undefined): ConnectionProof {
  if (!passport) return null;
  if (passport.status === "proven") return { passed: true, at: passport.provedAt };
  if (passport.status === "experimental" && passport.evidenceHash) return { passed: false };
  return null;
}

export interface BuildConnectionsInput {
  catalog: ConnectorEntry[];
  detected: DetectedConnector[];
  proofFor(id: string): ConnectionProof;
}

export function buildConnections(input: BuildConnectionsInput): ConnectionView[] {
  return input.catalog
    .filter((entry) => !(entry.blockedReason && entry.kind === "agent-cli"))
    .map((entry) => {
      const detected = input.detected.find((d) => d.id === entry.id);
      const proof = input.proofFor(entry.id);
      const state: ConnectionState = connectionState(entry, detected, proof);
      const actionable = entry.kind === "agent-cli" && !entry.userOperatedOnly && !entry.blockedReason;
      return {
        id: entry.id,
        name: entry.name,
        kind: entry.kind,
        summary: entry.summary,
        route: entry.route,
        bestFor: entry.bestFor,
        userOperatedOnly: entry.userOperatedOnly === true,
        blockedReason: entry.blockedReason,
        installed: Boolean(detected?.found),
        state,
        nextStep: nextStep(entry, detected, proof),
        loginSteps: entry.loginSteps,
        canCheck: actionable,
        canInstall: actionable && entry.installRecipes.some((recipe) => recipe.command.trim().length > 0),
        provedAt: proof?.passed ? proof.at : undefined,
      };
    });
}

/** Why a check must not run, or null when it may run. Checked before any prover is called. */
export function checkRefusal(entry: ConnectorEntry | undefined): string | null {
  if (!entry) return "Unknown connection.";
  if (entry.userOperatedOnly) return `${entry.name} is run by hand in a terminal. Faraday does not check it.`;
  if (entry.blockedReason) return entry.blockedReason;
  if (entry.kind !== "agent-cli") return `${entry.name} has no check to run.`;
  return null;
}

/** Runs the existing proof only when checkRefusal allows it. */
export async function runConnectionCheck(
  entry: ConnectorEntry | undefined,
  prove: (id: string) => Promise<{ ok: boolean; message: string }>,
): Promise<{ ok: boolean; message: string }> {
  const refusal = checkRefusal(entry);
  if (refusal) return { ok: false, message: refusal };
  return prove(entry!.id);
}

/** Picks the recipe for the platform, else an "any" recipe. Refuses entries Faraday does not install. */
export function planInstall(
  entry: ConnectorEntry | undefined,
  platform: string,
): { ok: true; plan: ConnectionInstallPlan } | { ok: false; status: number; message: string } {
  if (!entry) return { ok: false, status: 404, message: "Unknown connection." };
  if (entry.userOperatedOnly) return { ok: false, status: 400, message: `${entry.name} is run by hand in a terminal. Faraday does not install it.` };
  if (entry.blockedReason) return { ok: false, status: 400, message: entry.blockedReason };
  if (entry.kind !== "agent-cli") return { ok: false, status: 400, message: `${entry.name} has no install step.` };
  const recipe =
    entry.installRecipes.find((r) => r.platform === platform) ?? entry.installRecipes.find((r) => r.platform === "any");
  if (!recipe) return { ok: false, status: 400, message: `No install step is listed for ${entry.name} on ${platform}.` };
  return {
    ok: true,
    plan: { id: entry.id, command: recipe.command, note: recipe.note, loginSteps: entry.loginSteps },
  };
}

export function connectionsFor(catalog: ConnectorEntry[], fs: DetectDeps, proofFor: (id: string) => ConnectionProof): ConnectionView[] {
  return buildConnections({ catalog, detected: scanConnectors(fs), proofFor });
}
