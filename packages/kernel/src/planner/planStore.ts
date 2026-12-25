// Stores routed plans with the ledger database. A plan is kept as JSON; its state and approval
// time are columns so they can be read without parsing. Nothing here reads the system clock.
import type { DatabaseSync } from "node:sqlite";
import type { RoutedPlan, RoutedStep, Units } from "@faraday/protocol";
import { migrateLedger } from "../ledger/schema.ts";
import type { DispatchResult } from "./dispatchPlan.ts";

type PlanState = RoutedPlan["state"];

export class PlanStore {
  private readonly db: DatabaseSync;

  constructor(db: DatabaseSync) {
    this.db = db;
    migrateLedger(db);
  }

  /** Stores a new plan and optionally records the session it belongs to. Duplicate ids throw. */
  save(p: RoutedPlan, sessionId?: string): void {
    this.db
      .prepare("INSERT INTO routing_plan (id, state, body, approved_at) VALUES (?, ?, ?, NULL)")
      .run(p.id, p.state, JSON.stringify(p));
    if (sessionId !== undefined) this.setSession(p.id, sessionId);
  }

  /** Records or updates the session a plan belongs to so it survives daemon restarts. */
  setSession(planId: string, sessionId: string): void {
    this.db
      .prepare("INSERT OR REPLACE INTO routing_plan_session (plan_id, session_id) VALUES (?, ?)")
      .run(planId, sessionId);
  }

  /** Returns the persisted session id for a plan, or null if none was stored. */
  sessionFor(planId: string): string | null {
    const row = this.db
      .prepare("SELECT session_id FROM routing_plan_session WHERE plan_id = ?")
      .get(planId) as { session_id: string } | undefined;
    return row === undefined ? null : row.session_id;
  }

  /** Returns the most recently stored plan id for a session, or null if none exists. */
  latestPlanForSession(sessionId: string): string | null {
    const row = this.db
      .prepare("SELECT plan_id FROM routing_plan_session WHERE session_id = ? ORDER BY rowid DESC LIMIT 1")
      .get(sessionId) as { plan_id: string } | undefined;
    return row === undefined ? null : row.plan_id;
  }

  /** Persists the last DispatchResult (including any LocalOffer) for a plan. */
  setLastRun(planId: string, run: DispatchResult): void {
    this.db
      .prepare("INSERT OR REPLACE INTO routing_plan_last_run (plan_id, json) VALUES (?, ?)")
      .run(planId, JSON.stringify(run));
  }

  /** Returns the persisted DispatchResult for a plan, or null if missing or corrupt. */
  getLastRun(planId: string): DispatchResult | null {
    const row = this.db
      .prepare("SELECT json FROM routing_plan_last_run WHERE plan_id = ?")
      .get(planId) as { json: string } | undefined;
    if (row === undefined) return null;
    try {
      return JSON.parse(row.json) as DispatchResult;
    } catch {
      return null;
    }
  }

  get(id: string): RoutedPlan | null {
    const row = this.db.prepare("SELECT body FROM routing_plan WHERE id = ?").get(id) as
      | { body: string }
      | undefined;
    return row === undefined ? null : (JSON.parse(row.body) as RoutedPlan);
  }

  setState(id: string, s: PlanState): void {
    const plan = this.load(id);
    this.write({ ...plan, state: s });
  }

  /** Marks a proposed plan approved. Any other state is refused. */
  approve(id: string, at: string): void {
    const plan = this.load(id);
    if (plan.state !== "proposed") {
      throw new Error(`plan ${id} is ${plan.state}; only a proposed plan can be approved`);
    }
    this.write({ ...plan, state: "approved" }, at);
  }

  /** Changes a step's provider and/or model. The reason becomes 'chosen by owner'. Proposed plans only. */
  editStep(id: string, stepId: string, change: { provider?: string; model?: string; reservedUnits?: Units }): RoutedPlan {
    const plan = this.loadEditable(id);
    const steps = plan.steps.map((s): RoutedStep => {
      if (s.id !== stepId) return s;
      return {
        ...s,
        provider: change.provider ?? s.provider,
        model: change.model ?? s.model,
        ...(change.reservedUnits !== undefined ? { reservedUnits: change.reservedUnits } : {}),
        reason: "chosen by owner",
      };
    });
    if (!steps.some((s) => s.id === stepId)) throw new Error(`plan ${id} has no step ${stepId}`);
    const next = { ...plan, steps };
    this.write(next);
    return next;
  }

  /** Replaces a plan's steps (and optionally its state), e.g. when re-routing for re-approval. */
  replaceSteps(id: string, steps: RoutedStep[], state?: PlanState): RoutedPlan {
    const plan = this.load(id);
    const next: RoutedPlan = { ...plan, steps, state: state ?? plan.state };
    this.write(next);
    return next;
  }

  /** Removes a step. Refused when another step depends on it. Proposed plans only. */
  removeStep(id: string, stepId: string): RoutedPlan {
    const plan = this.loadEditable(id);
    if (!plan.steps.some((s) => s.id === stepId)) throw new Error(`plan ${id} has no step ${stepId}`);
    const dependent = plan.steps.find((s) => s.dependsOn.includes(stepId));
    if (dependent !== undefined) {
      throw new Error(`step ${stepId} cannot be removed: step ${dependent.id} depends on it`);
    }
    const next = { ...plan, steps: plan.steps.filter((s) => s.id !== stepId) };
    this.write(next);
    return next;
  }

  private load(id: string): RoutedPlan {
    const plan = this.get(id);
    if (plan === null) throw new Error(`no plan ${id}`);
    return plan;
  }

  private loadEditable(id: string): RoutedPlan {
    const plan = this.load(id);
    if (plan.state !== "proposed") {
      throw new Error(`plan ${id} is ${plan.state}; only a proposed plan can be changed`);
    }
    return plan;
  }

  /** Writes the plan body and state. `approvedAt` is set only when given (approval). */
  private write(p: RoutedPlan, approvedAt?: string): void {
    if (approvedAt === undefined) {
      this.db.prepare("UPDATE routing_plan SET state = ?, body = ? WHERE id = ?")
        .run(p.state, JSON.stringify(p), p.id);
    } else {
      this.db.prepare("UPDATE routing_plan SET state = ?, body = ?, approved_at = ? WHERE id = ?")
        .run(p.state, JSON.stringify(p), approvedAt, p.id);
    }
  }
}
