// Requests for the plan card. Built on the shared api helper, like providerApi.ts.
// The daemon has no list route for plans, so the web remembers the plan id it was given for each session.
import type { RoutedPlan } from "@faraday/protocol";
import { apiDelete, apiGet, apiPost } from "./api.ts";
import type { LastRunShape } from "./planCardModel.ts";

export interface PlanView {
  plan: RoutedPlan;
  lastRun?: LastRunShape;
}

const planIdBySession = new Map<string, string>();
const PLAN_STORAGE_PREFIX = "faraday.planId.";
let cachedPlansEnabled: boolean | undefined;

/**
 * Probes whether FARADAY_PLANS=1 is enabled on the daemon using GET /api/plans/__probe__.
 * The daemon answers 404 "plans are off" when disabled and 404 "no plan __probe__" when enabled.
 * Cached once per tab when using the default apiGet helper.
 */
export async function probePlansEnabled(get: (path: string) => Promise<unknown> = apiGet): Promise<boolean> {
  if (get === apiGet && cachedPlansEnabled !== undefined) return cachedPlansEnabled;
  let enabled = false;
  try {
    await get("/plans/__probe__");
    enabled = true;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    enabled = /^no plan __probe__$/.test(message);
  }
  if (get === apiGet) cachedPlansEnabled = enabled;
  return enabled;
}

function readStoredPlanId(sessionId: string): string | undefined {
  try {
    const value = globalThis.localStorage?.getItem(`${PLAN_STORAGE_PREFIX}${sessionId}`);
    return value && value.trim() !== "" ? value : undefined;
  } catch {
    return undefined;
  }
}

function writeStoredPlanId(sessionId: string, planId: string): void {
  try {
    globalThis.localStorage?.setItem(`${PLAN_STORAGE_PREFIX}${sessionId}`, planId);
  } catch {
    // Ignore storage errors (e.g. private browsing or non-browser test runtime).
  }
}

/** The plan id this page was given for a session, if any (in memory or localStorage). */
export function planIdForSession(sessionId: string): string | undefined {
  const cached = planIdBySession.get(sessionId);
  if (cached) return cached;
  const stored = readStoredPlanId(sessionId);
  if (stored) planIdBySession.set(sessionId, stored);
  return stored;
}

export function rememberPlanForSession(sessionId: string, planId: string): void {
  planIdBySession.set(sessionId, planId);
  writeStoredPlanId(sessionId, planId);
}

/** Clears the cached and stored plan id for a session. */
export function forgetPlanForSession(sessionId: string): void {
  planIdBySession.delete(sessionId);
  try {
    globalThis.localStorage?.removeItem(`${PLAN_STORAGE_PREFIX}${sessionId}`);
  } catch {
    // Ignore storage errors.
  }
}

/** Recovers the persisted plan id for a session from the daemon, falling back to localStorage. */
export async function recoverPlanIdForSession(sessionId: string): Promise<string | undefined> {
  try {
    const res = await apiGet<{ planId?: string }>(`/sessions/${sessionId}`);
    if (typeof res.planId === "string" && res.planId.trim() !== "") {
      rememberPlanForSession(sessionId, res.planId);
      return res.planId;
    }
  } catch {
    // Plans disabled, session missing, or transient error: fall back cleanly without console noise.
  }
  return planIdForSession(sessionId);
}

/** POST /api/plans. The daemon answers "plans are off" unless it runs with FARADAY_PLANS=1. */
export async function createPlan(task: string, sessionId: string): Promise<RoutedPlan> {
  const res = await apiPost<{ plan: RoutedPlan }>("/plans", { task, sessionId });
  rememberPlanForSession(sessionId, res.plan.id);
  return res.plan;
}

export async function loadPlan(id: string): Promise<PlanView> {
  return apiGet<PlanView>(`/plans/${id}`);
}

export async function approvePlan(id: string): Promise<RoutedPlan> {
  const res = await apiPost<{ plan: RoutedPlan }>(`/plans/${id}/approve`);
  return res.plan;
}

export async function rejectPlan(id: string): Promise<RoutedPlan> {
  const res = await apiPost<{ plan: RoutedPlan }>(`/plans/${id}/reject`);
  return res.plan;
}

/** Changes a step's provider or model. Either one may be given; the daemon checks both. */
export async function editPlanStep(
  id: string,
  stepId: string,
  change: { provider?: string; model?: string },
): Promise<RoutedPlan> {
  const res = await apiPost<{ plan: RoutedPlan }>(`/plans/${id}/steps/${stepId}`, change);
  return res.plan;
}

export async function removePlanStep(id: string, stepId: string): Promise<RoutedPlan> {
  const res = await apiDelete<{ plan: RoutedPlan }>(`/plans/${id}/steps/${stepId}`);
  return res.plan;
}
