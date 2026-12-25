// Durable bounded runners: missions (one objective, several turns) and loops
// (repeatable cycles with an exit condition). Both use the same store, STOP
// switch, budgets, check-ins and receipts.

import { scheduleNext } from "./serviceTypes.ts";
import type {
  AccessMode,
  AutonomyState,
  JobSchedule,
  RouteName,
  RunnerKind,
  RunnerRecord,
  RunMode,
  SessionRecord,
} from "@faraday/protocol";
import { FULL_ACCESS_PHRASE, newId, nowUnix, resolveRunDefaults } from "@faraday/protocol";
import type { ConfigStore } from "./config.ts";
import { isStepLimitError } from "./stepLimit.ts";
import type { Store } from "./store.ts";

export interface RunnerTurnHandle {
  runId: string;
  sessionId: string;
}

export interface RunnerTurnResult {
  runId: string;
  sessionId: string;
  status: string;
  text: string;
  error?: string;
}

export interface RunnerDeps {
  store: Store;
  config: ConfigStore;
  createSession: (workspaceId: string, title?: string) => SessionRecord;
  startTurn: (
    sessionId: string,
    input: { text: string; mode?: RunMode; access?: AccessMode; confirmFull?: string; route?: RouteName; skills?: string[] },
    options?: { autonomous?: boolean },
  ) => RunnerTurnHandle;
  waitForRun: (runId: string) => Promise<RunnerTurnResult>;
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => void;
  emit: (sessionId: string, runId: string | undefined, type: "runner.created" | "runner.updated" | "runner.turn" | "runner.checkin" | "runner.finished" | "runner.failed" | "runner.stopped", data: Record<string, unknown>) => void;
  autonomyState: () => AutonomyState;
}

export interface RunnerCreateInput {
  kind?: RunnerKind;
  title?: string;
  objective: string;
  workspaceId?: string;
  mode?: RunMode;
  access?: AccessMode;
  confirmFull?: string;
  route?: RouteName;
  skills?: string[];
  helperId?: string;
  maxTurns?: number;
  maxMinutes?: number;
  checkinSeconds?: number;
  maxIterations?: number;
  exitCondition?: string;
  schedule?: unknown;
  budgetTokens?: number;
  budgetUsd?: number;
}

function clampInt(value: unknown, low: number, high: number, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? Math.max(low, Math.min(high, Math.floor(value))) : fallback;
}

function parseRunnerSchedule(input: unknown, fallbackNow = nowUnix()): JobSchedule | undefined {
  if (typeof input !== "object" || input === null) return undefined;
  const raw = input as Record<string, unknown>;
  if (raw.kind === "once") {
    const at = typeof raw.at === "number" ? raw.at : fallbackNow + 3600;
    return { kind: "once", at };
  }
  if (raw.kind === "every") {
    return { kind: "every", minutes: clampInt(raw.minutes, 1, 10080, 60) };
  }
  if (raw.kind === "daily") return { kind: "daily", time: typeof raw.time === "string" ? raw.time : "09:00" };
  if (raw.kind === "hourly") return { kind: "hourly" };
  return undefined;
}

function nextRunFor(schedule: JobSchedule, from: number): number | undefined {
  if (schedule.kind === "once" || schedule.kind === "weekly") return scheduleNext(schedule, from);
  if (schedule.kind === "every") return from + Math.max(1, Math.floor(schedule.minutes)) * 60;
  if (schedule.kind === "hourly") {
    const d = new Date((from + 1) * 1000);
    d.setMinutes(0, 0, 0);
    d.setHours(d.getHours() + 1);
    return Math.floor(d.getTime() / 1000);
  }
  const match = /^(\d{1,2}):(\d{2})$/.exec(schedule.time);
  if (!match) return from + 24 * 3600;
  const d = new Date((from + 1) * 1000);
  const target = new Date(d.getFullYear(), d.getMonth(), d.getDate(), Math.min(23, Number(match[1])), Math.min(59, Number(match[2])), 0, 0);
  if (target.getTime() / 1000 <= from) target.setDate(target.getDate() + 1);
  return Math.floor(target.getTime() / 1000);
}

export class RunnerManager {
  private readonly deps: RunnerDeps;
  private readonly active = new Set<string>();

  constructor(deps: RunnerDeps) {
    this.deps = deps;
  }

  list(): RunnerRecord[] {
    return this.deps.store.listRunners();
  }

  get(id: string): RunnerRecord | undefined {
    return this.deps.store.getRunner(id);
  }

  create(input: RunnerCreateInput): RunnerRecord {
    const objective = input.objective.trim();
    if (!objective) throw new Error("A mission or loop needs an objective.");
    const kind: RunnerKind = input.kind === "loop" ? "loop" : "mission";
    const workspaceId = input.workspaceId || this.deps.store.listWorkspaces()[0]?.id;
    if (!workspaceId) throw new Error("Add a workspace before creating a mission or loop.");
    const workspace = this.deps.store.getWorkspace(workspaceId);
    if (!workspace) throw new Error("Workspace not found.");
    const harness = this.deps.config.config.harness;
    const defaults = resolveRunDefaults(harness, input);
    const now = nowUnix();
    const schedule = parseRunnerSchedule(input.schedule, now);
    const title = (input.title?.trim() || objective.slice(0, 64)).slice(0, 120);
    if (defaults.access === "full" && input.confirmFull !== FULL_ACCESS_PHRASE) {
      throw new Error(`Type exactly "${FULL_ACCESS_PHRASE}" to use Full access for a mission or loop.`);
    }
    const runner: RunnerRecord = {
      id: newId(kind === "loop" ? "loop" : "mission"),
      kind,
      title,
      objective,
      workspaceId,
      mode: defaults.mode,
      access: defaults.access,
      route: defaults.route,
      skills: Array.isArray(input.skills) ? input.skills.filter((s) => typeof s === "string") : [],
      helperId: input.helperId,
      status: "idle",
      maxTurns: clampInt(input.maxTurns, 1, 100, kind === "loop" ? harness.loopMaxIterations : harness.missionMaxTurns),
      maxMinutes: clampInt(input.maxMinutes, 1, 1440, kind === "loop" ? harness.loopMaxMinutes : harness.missionMaxMinutes),
      checkinSeconds: clampInt(input.checkinSeconds, 10, 86_400, harness.checkinSeconds),
      maxIterations: clampInt(input.maxIterations, 1, 100, harness.loopMaxIterations),
      exitCondition: input.exitCondition?.trim() || undefined,
      schedule,
      nextRunAt: schedule ? nextRunFor(schedule, now) : undefined,
      budgetTokens: typeof input.budgetTokens === "number" && input.budgetTokens > 0 ? Math.floor(input.budgetTokens) : undefined,
      budgetUsd: typeof input.budgetUsd === "number" && input.budgetUsd > 0 ? input.budgetUsd : undefined,
      turns: 0,
      iterations: 0,
      progress: [],
      createdAt: now,
      updatedAt: now,
    };
    this.deps.store.createRunner(runner);
    this.deps.audit("runner.create", `Created ${kind} "${title}"`, { data: { runnerId: runner.id, kind } });
    return runner;
  }

  start(id: string): RunnerRecord {
    const runner = this.require(id);
    if (runner.status === "running") return runner;
    if (this.deps.autonomyState().stopped) throw new Error("STOP switch is on. Resume autonomous work before starting a mission or loop.");
    const now = nowUnix();
    const scheduledReset = Boolean(runner.schedule) && runner.status === "idle";
    const session = runner.sessionId ? this.deps.store.getSession(runner.sessionId) : undefined;
    const sessionId = session?.id ?? this.deps.createSession(runner.workspaceId, `${runner.kind === "loop" ? "Loop" : "Mission"}: ${runner.title}`).id;
    const updated = this.deps.store.updateRunner(id, {
      status: "running",
      sessionId,
      turns: scheduledReset ? 0 : runner.turns,
      iterations: scheduledReset ? 0 : runner.iterations,
      progress: scheduledReset ? [] : runner.progress,
      startedAt: scheduledReset ? now : runner.startedAt ?? now,
      finishedAt: undefined,
      stopReason: undefined,
      lastError: undefined,
      lastCheckinAt: scheduledReset ? undefined : runner.lastCheckinAt,
      nextCheckinAt: now + runner.checkinSeconds,
    }) ?? runner;
    this.deps.audit("runner.start", `Started ${runner.kind} "${runner.title}"`, { sessionId, data: { runnerId: id } });
    this.emit(updated, "runner.updated", { status: "running" });
    void this.runLoop(id);
    return updated;
  }

  pause(id: string): RunnerRecord {
    const runner = this.require(id);
    if (runner.status !== "running") return runner;
    const updated = this.deps.store.updateRunner(id, { status: "paused", stopReason: "paused by owner" }) ?? runner;
    this.deps.audit("runner.pause", `Paused ${runner.kind} "${runner.title}"`, { sessionId: runner.sessionId, data: { runnerId: id } });
    this.emit(updated, "runner.updated", { status: "paused" });
    return updated;
  }

  resume(id: string): RunnerRecord {
    const runner = this.require(id);
    if (runner.status === "running") return runner;
    if (runner.status === "done" || runner.status === "failed" || runner.status === "stopped") {
      throw new Error("This runner has finished. Create a new one or start it again after resetting its counters.");
    }
    return this.start(id);
  }

  stop(id: string): RunnerRecord {
    const runner = this.require(id);
    const updated = this.deps.store.updateRunner(id, {
      status: "stopped",
      stopReason: "stopped by owner",
      finishedAt: nowUnix(),
    }) ?? runner;
    this.deps.audit("runner.stop", `Stopped ${runner.kind} "${runner.title}"`, { sessionId: runner.sessionId, data: { runnerId: id } });
    this.emit(updated, "runner.stopped", { reason: "stopped by owner" });
    return updated;
  }

  steer(id: string, note: string): RunnerRecord {
    const runner = this.require(id);
    const clean = note.trim();
    if (!clean) throw new Error("Type a steering note first.");
    const progress = [...runner.progress, `Owner: ${clean.slice(0, 1000)}`].slice(-40);
    const updated = this.deps.store.updateRunner(id, { progress }) ?? runner;
    this.deps.audit("runner.steer", `Owner steered ${runner.kind} "${runner.title}"`, { sessionId: runner.sessionId, data: { runnerId: id } });
    this.emit(updated, "runner.updated", { steering: clean.slice(0, 300) });
    return updated;
  }

  remove(id: string): boolean {
    const runner = this.deps.store.getRunner(id);
    if (!runner) return false;
    if (runner.status === "running") this.stop(id);
    const ok = this.deps.store.deleteRunner(id);
    if (ok) this.deps.audit("runner.delete", `Deleted ${runner.kind} "${runner.title}"`, { data: { runnerId: id } });
    return ok;
  }

  tick(): void {
    if (this.deps.autonomyState().stopped) return;
    const now = nowUnix();
    for (const runner of this.deps.store.listRunners()) {
      if (!runner.schedule || runner.status === "running" || runner.status === "paused" || runner.status === "stopped" || runner.status === "failed") continue;
      if (runner.nextRunAt !== undefined && runner.nextRunAt > now) continue;
      try {
        this.start(runner.id);
      } catch (error) {
        this.deps.store.updateRunner(runner.id, {
          lastError: error instanceof Error ? error.message : String(error),
          nextRunAt: nextRunFor(runner.schedule, now),
        });
      }
    }
  }

  private require(id: string): RunnerRecord {
    const runner = this.deps.store.getRunner(id);
    if (!runner) throw new Error("Mission or loop not found.");
    return runner;
  }

  private emit(runner: RunnerRecord, type: Parameters<RunnerDeps["emit"]>[2], data: Record<string, unknown>): void {
    if (!runner.sessionId) return;
    this.deps.emit(runner.sessionId, runner.lastRunId, type, { runnerId: runner.id, kind: runner.kind, title: runner.title, ...data });
  }

  private usage(sessionId: string | undefined): { tokens: number; costUsd: number } {
    if (!sessionId) return { tokens: 0, costUsd: 0 };
    const metrics = this.deps.store.listMetrics(500).filter((m) => m.meta?.sessionId === sessionId);
    return {
      tokens: metrics.reduce((sum, m) => sum + m.tokensIn + m.tokensOut, 0),
      costUsd: metrics.reduce((sum, m) => sum + m.costUsd, 0),
    };
  }

  private finish(runner: RunnerRecord, status: "done" | "failed" | "stopped", reason: string, error?: string): void {
    const now = nowUnix();
    const scheduled = Boolean(runner.schedule) && (status === "done" || status === "failed");
    const updated = this.deps.store.updateRunner(runner.id, {
      status: scheduled ? "idle" : status,
      stopReason: reason,
      lastError: error,
      finishedAt: now,
      nextRunAt: scheduled ? nextRunFor(runner.schedule as JobSchedule, now) : runner.nextRunAt,
    }) ?? runner;
    this.deps.audit(
      status === "done" ? "runner.finished" : status === "failed" ? "runner.failed" : "runner.stopped",
      `${runner.kind === "loop" ? "Loop" : "Mission"} "${runner.title}" ${status}: ${reason}`,
      { sessionId: runner.sessionId, runId: runner.lastRunId, data: { runnerId: runner.id, turns: updated.turns, iterations: updated.iterations } },
    );
    this.emit(updated, status === "done" ? "runner.finished" : status === "failed" ? "runner.failed" : "runner.stopped", { reason, error });
  }

  private promptFor(runner: RunnerRecord): string {
    const recent = runner.progress.slice(-6).join("\n") || "(no progress yet)";
    const common = [
      `Objective: ${runner.objective}`,
      `Workspace: ${this.deps.store.getWorkspace(runner.workspaceId)?.name ?? runner.workspaceId}`,
      ...(runner.helperId ? [`Preferred helper: ${runner.helperId}. Use the delegate tool when a bounded helper task fits.`] : []),
      `Recent progress:\n${recent}`,
      "Rules: make the smallest useful step. Do not commit, push, deploy, send, spend, publish or perform any owner act. Stop and explain if you need the owner.",
    ];
    if (runner.kind === "loop") {
      return [
        `Loop iteration ${runner.iterations + 1} of ${runner.maxIterations}.`,
        ...common,
        runner.exitCondition ? `Exit condition: ${runner.exitCondition}` : "Exit condition: the objective is complete or no further safe step is useful.",
        'If the exit condition is met, reply with a line that starts with "EXIT: " and give the reason. Otherwise report what changed and what is next.',
      ].join("\n\n");
    }
    return [
      `Mission turn ${runner.turns + 1} of ${runner.maxTurns}.`,
      ...common,
      'If the mission is complete, reply with a line that starts with "MISSION COMPLETE: " and give the reason. Otherwise report what changed and what is next.',
    ].join("\n\n");
  }

  private async runLoop(id: string): Promise<void> {
    if (this.active.has(id)) return;
    this.active.add(id);
    try {
      while (true) {
        const runner = this.deps.store.getRunner(id);
        if (!runner || runner.status !== "running") return;
        if (this.deps.autonomyState().stopped) {
          const paused = this.deps.store.updateRunner(id, { status: "paused", stopReason: "STOP switch is on" }) ?? runner;
          this.emit(paused, "runner.updated", { status: "paused", reason: "STOP switch is on" });
          return;
        }
        const now = nowUnix();
        const elapsed = now - (runner.startedAt ?? now);
        if (elapsed >= runner.maxMinutes * 60) {
          this.finish(runner, "done", `max minutes reached (${runner.maxMinutes})`);
          return;
        }
        if (runner.kind === "mission" && runner.turns >= runner.maxTurns) {
          this.finish(runner, "done", `max turns reached (${runner.maxTurns})`);
          return;
        }
        if (runner.kind === "loop" && runner.iterations >= runner.maxIterations) {
          this.finish(runner, "done", `max iterations reached (${runner.maxIterations})`);
          return;
        }
        const usage = this.usage(runner.sessionId);
        if (runner.budgetTokens !== undefined && usage.tokens >= runner.budgetTokens) {
          this.finish(runner, "done", `token budget reached (${usage.tokens}/${runner.budgetTokens})`);
          return;
        }
        if (runner.budgetUsd !== undefined && usage.costUsd >= runner.budgetUsd) {
          this.finish(runner, "done", `cost budget reached ($${usage.costUsd.toFixed(2)}/$${runner.budgetUsd.toFixed(2)})`);
          return;
        }
        const sessionId = runner.sessionId;
        if (!sessionId) {
          this.finish(runner, "failed", "no session", "Runner has no session.");
          return;
        }
        let handle: RunnerTurnHandle;
        try {
          handle = this.deps.startTurn(
            sessionId,
            {
              text: this.promptFor(runner),
              mode: runner.mode,
              access: runner.access,
              route: runner.route,
              confirmFull: runner.access === "full" ? FULL_ACCESS_PHRASE : undefined,
              skills: runner.skills,
            },
            { autonomous: true },
          );
        } catch (error) {
          this.finish(runner, "failed", "could not start turn", error instanceof Error ? error.message : String(error));
          return;
        }
        const current = this.deps.store.updateRunner(id, { lastRunId: handle.runId }) ?? runner;
        this.emit(current, "runner.turn", { runId: handle.runId, turn: current.turns + 1, iteration: current.iterations + 1 });
        const result = await this.deps.waitForRun(handle.runId);
        const latest = this.deps.store.getRunner(id) ?? current;
        if (latest.status !== "running") return;
        // Out of steps is not a failure here: the next turn goes on from the report.
        if (result.status !== "done" && !isStepLimitError(result.error)) {
          this.finish(latest, "failed", `turn ${result.status}`, result.error ?? `Turn ${result.status}.`);
          return;
        }
        const text = result.text.trim();
        const progress = [...latest.progress, text.slice(0, 600) || "(no text)"].slice(-40);
        const nextTurns = latest.turns + 1;
        const nextIterations = latest.kind === "loop" ? latest.iterations + 1 : latest.iterations;
        const updated = this.deps.store.updateRunner(id, { turns: nextTurns, iterations: nextIterations, progress }) ?? latest;
        this.deps.audit("runner.turn", `${latest.kind === "loop" ? "Loop" : "Mission"} "${latest.title}" turn ${nextTurns} finished`, {
          sessionId,
          runId: handle.runId,
          data: { runnerId: id, turns: nextTurns, iterations: nextIterations },
        });
        const exit = /^\s*(?:EXIT|MISSION COMPLETE)\s*:\s*(.+)$/im.exec(text);
        if (exit) {
          this.finish(updated, "done", exit[0].trim().slice(0, 200));
          return;
        }
        if (updated.kind === "loop" && updated.iterations >= updated.maxIterations) {
          this.finish(updated, "done", `max iterations reached (${updated.maxIterations})`);
          return;
        }
        if (updated.kind === "mission" && updated.turns >= updated.maxTurns) {
          this.finish(updated, "done", `max turns reached (${updated.maxTurns})`);
          return;
        }
        const after = nowUnix();
        const lastCheckin = updated.lastCheckinAt ?? updated.startedAt ?? after;
        if (after - lastCheckin >= updated.checkinSeconds) {
          const checked = this.deps.store.updateRunner(id, { lastCheckinAt: after, nextCheckinAt: after + updated.checkinSeconds }) ?? updated;
          if (this.deps.config.config.harness.notifications) {
            this.emit(checked, "runner.checkin", {
              turns: checked.turns,
              iterations: checked.iterations,
              progress: checked.progress.slice(-1)[0] ?? "",
            });
          }
          this.deps.audit("runner.checkin", `${checked.kind === "loop" ? "Loop" : "Mission"} "${checked.title}" check-in`, {
            sessionId,
            data: { runnerId: id, turns: checked.turns, iterations: checked.iterations },
          });
        }
      }
    } finally {
      this.active.delete(id);
    }
  }
}
