// Plan routes: make a plan from a task, read it, change or remove a step, approve (which starts the
// run) and cancel. The server calls these only after the token check. They answer 404 "plans are off"
// unless FARADAY_PLANS=1, read on every request, so nothing changes for the owner by default.
// The plan service is built lazily, once per FaradayService, on the ledger file in the data folder.
import { isPersonalChat } from "../../../packages/kernel/src/reachRun.ts";
import type { DatabaseSync } from "node:sqlite";
import type { FaradayService } from "@faraday/kernel";
import type { RoutedPlan } from "@faraday/protocol";
// Relative imports: the planner and ledger are not in the package index, and the worktree's node_modules resolves @faraday/kernel outside it.
import { openLedger } from "../../../packages/kernel/src/ledger/openLedger.ts";
import { PlanService, type StepRunners } from "../../../packages/kernel/src/planner/planService.ts";
import { PlanStore } from "../../../packages/kernel/src/planner/planStore.ts";
import type { PlannerModel } from "../../../packages/kernel/src/planner/planTask.ts";
import { realPlannerModel, realReadyProviders, realRunners, workspaceOfSession } from "./planWiring.ts";

/** Test seam, like ServerOptions.mcpSpawn: tests pass a fake model, fake runners and a fixed clock. */
export interface PlanRouteOptions {
  plannerModel?: (sessionId: string) => PlannerModel;
  readyProviders?: () => ReadonlySet<string>;
  /** Replaces single runners; the step gates in front of them stay. */
  runners?: Partial<StepRunners>;
  now?: () => string;
}

export interface PlanRouteResult {
  status: number;
  body: { ok: true; plan: RoutedPlan; lastRun?: unknown } | { ok: false; error: string };
}

type Body = Record<string, unknown>;

const services = new WeakMap<FaradayService, { plans: PlanService; db: DatabaseSync }>();

function planServiceFor(service: FaradayService, options: PlanRouteOptions, now: string): PlanService {
  const cached = services.get(service);
  if (cached) return cached.plans;
  const db = openLedger(service.dataDir, now);
  const plans = new PlanService({
    db,
    plannerModel: options.plannerModel ?? ((sessionId) => realPlannerModel(service, sessionId)),
    readyProviders: options.readyProviders ?? (() => realReadyProviders(service)),
    runners: { ...realRunners(service), ...options.runners },
    // Reached only under FARADAY_PLANS=1: a helper step's limit error teaches the ledger its reset.
    learnLimits: true,
  });
  services.set(service, { plans, db });
  return plans;
}

/** Closes the plan ledger handle, if one was opened. Called when the daemon stops. */
export function closePlans(service: FaradayService): void {
  const cached = services.get(service);
  if (!cached) return;
  services.delete(service);
  cached.db.close();
}

/** Returns true when FARADAY_PLANS=1 is set on the daemon process. */
export function isPlansEnabled(): boolean {
  return process.env.FARADAY_PLANS === "1";
}

/** Returns the most recent persisted plan id for a session when plans are enabled, else null. */
export function latestPlanIdForSession(
  service: FaradayService,
  sessionId: string,
  options: PlanRouteOptions = {},
): string | null {
  if (!isPlansEnabled()) return null;
  const now = options.now?.() ?? new Date().toISOString();
  planServiceFor(service, options, now);
  const cached = services.get(service);
  if (!cached) return null;
  return new PlanStore(cached.db).latestPlanForSession(sessionId);
}

function fail(status: number, error: string): PlanRouteResult {
  return { status, body: { ok: false, error } };
}

function ok(plan: RoutedPlan, lastRun?: unknown): PlanRouteResult {
  return { status: 200, body: lastRun === undefined ? { ok: true, plan } : { ok: true, plan, lastRun } };
}

/** 404 for a missing plan, 409 for a plan in the wrong state, 400 for anything else refused. */
function statusFor(message: string): number {
  if (/^no plan /.test(message)) return 404;
  if (/ is (proposed|approved|rejected|running|done|failed); only /.test(message)) return 409;
  return 400;
}

function optionalString(body: Body, key: string): string | undefined | null {
  const value = body[key];
  if (value === undefined) return undefined;
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

/**
 * Answers a plan route. `parts` is the path split on "/" with "api" first.
 * Returns null for a path this module does not own.
 */
export async function routePlans(
  service: FaradayService,
  method: string | undefined,
  parts: string[],
  body: Body,
  options: PlanRouteOptions = {},
): Promise<PlanRouteResult | null> {
  if (parts[0] !== "api" || parts[1] !== "plans") return null;
  if (!isPlansEnabled()) return fail(404, "plans are off");
  const now = options.now?.() ?? new Date().toISOString();
  const [, , id, action, stepId, extra] = parts;
  if (method === "GET" && id === "__probe__" && action === undefined && stepId === undefined && extra === undefined) {
    return fail(404, "no plan __probe__");
  }
  try {
    if (method === "POST" && id === undefined) return await create(service, planServiceFor(service, options, now), body, now);
    const plans = planServiceFor(service, options, now);
    if (id === undefined || extra !== undefined) return null;
    if (method === "GET" && action === undefined) {
      const view = plans.view(id);
      return view === null ? fail(404, `no plan ${id}`) : ok(view.plan, view.lastRun);
    }
    if (method === "POST" && action === "approve" && stepId === undefined) return ok(plans.approve(id, now).plan);
    if (method === "POST" && (action === "reject" || action === "cancel") && stepId === undefined) return ok(plans.reject(id));
    if (action === "steps" && stepId !== undefined) {
      if (method === "DELETE") return ok(plans.removeStep(id, stepId));
      if (method === "POST") {
        const provider = optionalString(body, "provider");
        const model = optionalString(body, "model");
        if (provider === null || model === null) return fail(400, "provider and model must be non-empty text");
        if (provider === undefined && model === undefined) return fail(400, "give a provider or a model");
        return ok(plans.editStep(id, stepId, { provider, model }, now));
      }
    }
    return null;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return fail(statusFor(message), message);
  }
}

async function create(service: FaradayService, plans: PlanService, body: Body, now: string): Promise<PlanRouteResult> {
  const task = optionalString(body, "task");
  const sessionId = optionalString(body, "sessionId");
  if (!task) return fail(400, "a task is required");
  if (!sessionId) return fail(400, "a sessionId is required");
  let chatPrivate: boolean;
  try {
    const workspace = workspaceOfSession(service, sessionId);
    // A chat that holds the owner's own files or a private plugin's results is planned on this computer too.
    chatPrivate = workspace.private || service.runDefaults().route === "private" || isPersonalChat(service.store, sessionId);
  } catch (error) {
    return fail(400, error instanceof Error ? error.message : String(error));
  }
  // The caller can mark a task as untrusted outside text, never the reverse.
  const origin = body.origin === "untrusted" ? "untrusted" : "owner";
  return ok(await plans.create({ task, sessionId, chatPrivate, origin }, now));
}
