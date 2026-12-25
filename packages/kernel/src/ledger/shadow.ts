// Shadow mode for the best-fit router: runs the new router beside the old helper choice and
// writes one audit row per delegation. It never changes behaviour, never throws, and writes
// only ids, the step kind and the two choices. No prompt text reaches the audit.
import { DatabaseSync } from "node:sqlite";
import type { StepKind } from "@faraday/protocol";
import { HELPER_ADAPTERS } from "../helperRegistry.ts";
import { openLedger } from "./openLedger.ts";
import { loadRoutingConfig } from "./routingConfig.ts";
import type { RoutingConfig } from "./routingConfigTypes.ts";
import { route as routeDefault, type Candidate, type RouteResult, type RouteStep } from "./route.ts";
import { matchingPools, readPool } from "./ledgerWindows.ts";

export type ShadowAuditOptions = { sessionId?: string; runId?: string; data?: Record<string, unknown> };
export type ShadowAudit = (kind: string, summary: string, options: ShadowAuditOptions) => unknown;
type RouterFn = (step: RouteStep, candidates: Candidate[], cfg: RoutingConfig, now: string) => RouteResult;

export type ShadowDeps = {
  cfg: RoutingConfig;
  audit: ShadowAudit;
  /** Injected in tests; defaults to the real router. */
  route?: RouterFn;
  log?: (message: string) => void;
  /** Set after the first failure, so the log is written once per wiring. */
  failed?: boolean;
};

export type ShadowWiring = { db: DatabaseSync; deps: ShadowDeps };

export type ShadowInput = {
  mode: string | undefined;
  helperId: string;
  now: string;
  private: boolean;
  ready?: ReadonlySet<string>;
  sessionId?: string;
  runId?: string;
};

const SHADOW_UNITS = { requests: 1, tokensIn: 0, tokensOut: 0, usd: 0 };
const SHADOW_DURATION_MS = 600_000;
const STEP_KIND_BY_MODE: Record<string, StepKind> = { research: "research", plan: "plan", build: "build", review: "review" };

/** Maps the delegate mode to a step kind. Anything unrecognised is a chat step. */
export function stepKindForMode(mode: string | undefined): StepKind {
  return (mode !== undefined && STEP_KIND_BY_MODE[mode]) || "chat";
}

function reportFailure(deps: ShadowDeps, error: unknown): void {
  try {
    if (deps.failed) return;
    deps.failed = true;
    deps.log?.(`router shadow skipped: ${error instanceof Error ? error.message : String(error)}`);
  } catch {
    // Logging must never throw either.
  }
}

/** Runs the router for one step and records what it would have chosen. Never throws. */
export function runShadow(
  step: RouteStep,
  candidates: Candidate[],
  now: string,
  oldChoice: string,
  deps: ShadowDeps,
  ids: { sessionId?: string; runId?: string } = {},
): void {
  try {
    const decide = deps.route ?? routeDefault;
    const result = decide(step, candidates, deps.cfg, now);
    const newChoice = result.choice;
    deps.audit("router.shadow", `Shadow router for a ${step.kind} step: old ${oldChoice}, new ${newChoice}`, {
      sessionId: ids.sessionId,
      runId: ids.runId,
      data: { stepKind: step.kind, oldChoice, newChoice, reason: result.reason, differs: newChoice !== oldChoice },
    });
  } catch (error) {
    reportFailure(deps, error);
  }
}

/** Automatable unless the registry marks the helper as web-only or blocked. Unknown providers are automatable. */
function automatableProvider(providerId: string): boolean {
  const adapter = HELPER_ADAPTERS.find((a) => a.id === providerId);
  return adapter === undefined ? true : adapter.kind !== "web" && !adapter.blockedReason;
}

/** One candidate per provider that has a pool member, with its pools read at `now`. */
export function buildShadowCandidates(db: DatabaseSync, now: string, ready?: ReadonlySet<string>): Candidate[] {
  const rows = db.prepare("SELECT DISTINCT provider FROM pool_member ORDER BY provider").all() as Array<{ provider: string }>;
  return rows.map(({ provider }) => ({
    providerId: provider,
    model: "*",
    automatable: automatableProvider(provider) && (ready === undefined || ready.has(provider)),
    pools: matchingPools(db, provider, "*").map((pool) => {
      const read = readPool(db, pool, now);
      return { kind: read.kind, windows: read.windows.map((w) => w.state) };
    }),
  }));
}

/** Shadow call for one delegation. Skipped silently when no wiring is attached. Never throws. */
export function shadowDelegation(wiring: ShadowWiring | undefined, input: ShadowInput): void {
  if (wiring === undefined) return;
  try {
    const candidates = buildShadowCandidates(wiring.db, input.now, input.ready);
    const step: RouteStep = {
      kind: stepKindForMode(input.mode),
      private: input.private,
      estUnits: SHADOW_UNITS,
      estDurationMs: SHADOW_DURATION_MS,
    };
    runShadow(step, candidates, input.now, input.helperId, wiring.deps, { sessionId: input.sessionId, runId: input.runId });
  } catch (error) {
    reportFailure(wiring.deps, error);
  }
}

const wiringByDataDir = new Map<string, ShadowWiring | null>();

/**
 * The shadow wiring for a data folder, or undefined unless FARADAY_SHADOW_ROUTER=1.
 * The ledger opens lazily on first use, under `ledger.db` in the data folder, and is seeded.
 * A failure to open it is logged once and disables shadow mode for that folder.
 */
export function shadowWiringFor(dataDir: string, audit: ShadowAudit): ShadowWiring | undefined {
  if (process.env.FARADAY_SHADOW_ROUTER !== "1") return undefined;
  const cached = wiringByDataDir.get(dataDir);
  if (cached !== undefined) return cached ?? undefined;
  let wiring: ShadowWiring | null = null;
  try {
    const db = openLedger(dataDir, new Date().toISOString());
    wiring = { db, deps: { cfg: loadRoutingConfig(db), audit, log: (message) => console.warn(message) } };
  } catch (error) {
    console.warn(`router shadow disabled: ${error instanceof Error ? error.message : String(error)}`);
  }
  wiringByDataDir.set(dataDir, wiring);
  return wiring ?? undefined;
}

/** Closes cached shadow ledger DB handle(s) for clean shutdown or test teardown. */
export function closeShadowLedger(dataDir?: string): void {
  if (dataDir !== undefined) {
    const wiring = wiringByDataDir.get(dataDir);
    if (wiring) {
      try { wiring.db.close(); } catch { /* ignore already closed */ }
    }
    wiringByDataDir.delete(dataDir);
    return;
  }
  for (const wiring of wiringByDataDir.values()) {
    if (wiring) {
      try { wiring.db.close(); } catch { /* ignore already closed */ }
    }
  }
  wiringByDataDir.clear();
}
