import { FULL_ACCESS_PHRASE, newId, nowUnix, resolveRunDefaults } from "@faraday/protocol";
import type { AccessMode, JobRecord, RouteName, RunMode } from "@faraday/protocol";
import { ConfigStore } from "./config.ts";
import { Store } from "./store.ts";
import { MONITOR_PROMPT } from "./benchmark.ts";
import type { RunnerManager } from "./runners.ts";
import { fireReminder, type ReminderListener } from "./remember.ts";
import { bindCtx, parseSchedule, scheduleNext } from "./serviceTypes.ts";
import type { TurnHandle } from "./serviceTypes.ts";
import type { createSessionsApi } from "./sessions.ts";
import type { createOpsApi } from "./ops.ts";
import type { FaradayService } from "./service.ts";
import type { RunControlApi } from "./runControl.ts";

export interface SchedulerContext {
  readonly store: Store;
  readonly config: ConfigStore;
  readonly runners: RunnerManager;
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => unknown;
  /** Live read of the sessions namespace, which is built after this context. */
  readonly sessions: ReturnType<typeof createSessionsApi>;
  /** Live read of the ops namespace, which is built after this context. */
  readonly ops: ReturnType<typeof createOpsApi>;
  /** The timer handle, reassigned by startScheduler, so it is read and written through getter and setter. */
  schedulerTimer: NodeJS.Timeout | null;
  /** Set by close(), so it is read through getter and setter. */
  stopped: boolean;
  startTurn: RunControlApi["startTurn"];
  waitForRun: RunControlApi["waitForRun"];
  autonomyState: FaradayService["autonomyState"];
  reminderListeners: ReadonlySet<ReminderListener>;
}

export function createJob(ctx: SchedulerContext, input: {
  title: string;
  prompt: string;
  workspaceId?: string;
  schedule?: unknown;
  access?: AccessMode;
  confirmFull?: string;
  route?: RouteName;
  mode?: RunMode;
  kind?: "reminder";
}): JobRecord {
  const title = input.title.trim();
  const prompt = input.prompt.trim();
  if (!title || !prompt) throw new Error("A job needs a title and a prompt.");
  const defaults = resolveRunDefaults(ctx.config.config.harness, input);
  if (defaults.access === "full" && input.confirmFull !== FULL_ACCESS_PHRASE) {
    throw new Error(`Type exactly "${FULL_ACCESS_PHRASE}" to use Full access for a job.`);
  }
  const now = nowUnix();
  const schedule = parseSchedule(input.schedule, now);
  const job: JobRecord = {
    id: newId("job"),
    title,
    prompt,
    // A reminder runs nothing, so it belongs to no project and never keeps one from being removed.
    ...(input.kind === "reminder" ? { kind: input.kind, workspaceId: undefined } : { workspaceId: input.workspaceId || ctx.store.listWorkspaces()[0]?.id }),
    schedule,
    access: defaults.access,
    route: defaults.route,
    mode: defaults.mode,
    enabled: true,
    createdAt: now,
    nextRunAt: schedule.kind === "once" ? schedule.at : scheduleNext(schedule, now),
  };
  ctx.store.createJob(job);
  ctx.audit("job.create", `Created job "${title}"`, { data: { jobId: job.id } });
  return job;
}

export function updateJob(ctx: SchedulerContext, id: string, patch: Partial<JobRecord> & { schedule?: unknown }, confirmFull?: string): JobRecord {
  const current = ctx.store.getJob(id);
  if (!current) throw new Error("Job not found.");
  if (patch.access === "full" && confirmFull !== FULL_ACCESS_PHRASE) {
    throw new Error(`Type exactly "${FULL_ACCESS_PHRASE}" to use Full access for a job.`);
  }
  const now = nowUnix();
  const schedule = patch.schedule !== undefined ? parseSchedule(patch.schedule, now) : current.schedule;
  const updated = ctx.store.updateJob(id, {
    ...patch,
    schedule,
    nextRunAt: patch.schedule !== undefined ? scheduleNext(schedule, now) : current.nextRunAt,
  });
  if (!updated) throw new Error("Job not found.");
  ctx.audit("job.update", `Updated job "${updated.title}"`, { data: { jobId: id } });
  return updated;
}

export function deleteJob(ctx: SchedulerContext, id: string): boolean {
  const ok = ctx.store.deleteJob(id);
  if (ok) ctx.audit("job.delete", `Deleted job ${id}`, {});
  return ok;
}

export function runJobNow(ctx: SchedulerContext, id: string): TurnHandle {
  const job = ctx.store.getJob(id);
  if (!job) throw new Error("Job not found.");
  if (job.kind === "reminder") throw new Error("This is a reminder. It has nothing to run.");
  if (job.prompt.trim() === MONITOR_PROMPT) return ctx.ops.startMonitorRun(job);
  const workspaceId = job.workspaceId || ctx.store.listWorkspaces()[0]?.id;
  if (!workspaceId) throw new Error("Add a workspace before running a job.");
  const session = ctx.sessions.createSession(workspaceId, `Job: ${job.title}`);
  const handle = ctx.startTurn(
    session.id,
    { text: job.prompt, mode: job.mode, access: job.access, route: job.route, confirmFull: job.access === "full" ? FULL_ACCESS_PHRASE : undefined },
    { autonomous: true },
  );
  ctx.store.updateJob(id, { lastRunAt: nowUnix(), lastStatus: "started", lastSessionId: session.id });
  ctx.audit("job.run", `Started job "${job.title}"`, { sessionId: session.id, runId: handle.runId });
  void ctx.waitForRun(handle.runId).then((result) => {
    const current = ctx.store.getJob(id);
    if (current && current.lastSessionId === session.id) {
      ctx.store.updateJob(id, { lastStatus: result.status });
    }
  });
  return handle;
}

export function startScheduler(ctx: SchedulerContext): void {
  if (ctx.schedulerTimer) return;
  ctx.schedulerTimer = setInterval(() => schedulerTick(ctx), 15_000);
  ctx.schedulerTimer.unref?.();
}

export function schedulerTick(ctx: SchedulerContext): void {
  if (ctx.stopped) return;
  const now = nowUnix();
  // Reminders start nothing, so the STOP switch does not hold them back.
  for (const job of ctx.store.dueJobs(now)) {
    if (job.kind === "reminder") fireReminder(ctx, job, scheduleNext(job.schedule, now));
  }
  if (ctx.autonomyState().stopped) return;
  ctx.runners.tick();
  for (const job of ctx.store.dueJobs(now)) {
    if (job.kind === "reminder") continue;
    try {
      const workspaceId = job.workspaceId || ctx.store.listWorkspaces()[0]?.id;
      if (!workspaceId) {
        ctx.store.updateJob(job.id, { lastStatus: "needs workspace", nextRunAt: scheduleNext(job.schedule, now) });
        continue;
      }
      runJobNow(ctx, job.id);
      const next = scheduleNext(job.schedule, now);
      const update: Partial<JobRecord> = { nextRunAt: next, enabled: job.schedule.kind === "once" ? false : job.enabled };
      ctx.store.updateJob(job.id, update);
    } catch (error) {
      ctx.store.updateJob(job.id, {
        lastStatus: `failed: ${error instanceof Error ? error.message : String(error)}`,
        nextRunAt: scheduleNext(job.schedule, now),
      });
    }
  }
}

/** The service.scheduler namespace: bound to the service context, so callers pass no ctx. */
export function createSchedulerApi(ctx: SchedulerContext) {
  return {
    createJob: bindCtx(ctx, createJob),
    updateJob: bindCtx(ctx, updateJob),
    deleteJob: bindCtx(ctx, deleteJob),
    runJobNow: bindCtx(ctx, runJobNow),
    startScheduler: bindCtx(ctx, startScheduler),
    schedulerTick: bindCtx(ctx, schedulerTick),
  };
}
