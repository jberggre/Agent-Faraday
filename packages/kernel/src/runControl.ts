// Run control: approvals, turn start and stop, owner questions and revert.
// Reached through service.runControl. The shared waiter Maps stay on the
// class and are read through the context at the moment of use.

import { attachmentsFor, bindAttachments } from "./attachments.ts";
import { isPersonalChat } from "./reachRun.ts";
import { existsSync, rmSync, writeFileSync } from "node:fs";
import type { Action, Approval, ApprovalDecision, OwnerQuestion, PolicyVerdict, RunRecord, RunRequest } from "@faraday/protocol";
import { FULL_ACCESS_PHRASE, SHELL_TOOLS, newId, nowUnix, resolveRunDefaults } from "@faraday/protocol";
import type { ConfigStore } from "./config.ts";
import { approvalExpiry } from "./policy.ts";
import { DEFAULT_SESSION_TITLE, deriveSessionTitle } from "./sessionTitle.ts";
import { checkpointPath } from "./tools.ts";
import { refuseNonUtf8 } from "./utf8File.ts";
import type { Store } from "./store.ts";
import { BENCH_BUSY_MESSAGE } from "./setup/controller.ts";
import type { SetupController } from "./setup/controller.ts";
import { bindCtx, readMaybe } from "./serviceTypes.ts";
import type { QuestionWaiter, TurnHandle, TurnResult, Waiter } from "./serviceTypes.ts";
import type { FaradayService } from "./service.ts";
import type { RunLoopApi } from "./runLoop.ts";

export interface RunControlContext {
  readonly store: Store;
  readonly config: ConfigStore;
  /** Live read of the class field: it is assigned after the context literal is built. */
  readonly setup: SetupController;
  /** Read live from the class: the Maps are shared and filled while runs wait. */
  readonly approvalWaiters: Map<string, Waiter>;
  readonly ownerWaitMs: Map<string, number>;
  readonly runWaiters: Map<string, Array<(result: TurnResult) => void>>;
  readonly questionWaiters: Map<string, QuestionWaiter>;
  readonly cancelledRuns: Set<string>;
  readonly runCancellations: Map<string, { promise: Promise<never>; reject: (error: Error) => void; controller: AbortController }>;
  /** Stays on the class. Passed as closures so the event sequence and audit log are unchanged. */
  audit: FaradayService["audit"];
  emitEvent: FaradayService["emitEvent"];
  /** Live read of the run loop namespace, which is built after this context. */
  readonly runLoop: RunLoopApi;
}

export async function proposeApproval(
  ctx: RunControlContext,
  action: Action,
  verdict: PolicyVerdict,
  sessionId: string,
  runId: string,
  handler?: (action: Action, verdict: PolicyVerdict) => Promise<ApprovalDecision>,
): Promise<boolean> {
  return untimedOwnerWait(ctx, runId, () => awaitApproval(ctx, action, verdict, sessionId, runId, handler));
}

/** Time spent waiting on the owner is added back to the run's turn deadline. */
export async function untimedOwnerWait<T>(ctx: RunControlContext, runId: string, wait: () => Promise<T>): Promise<T> {
  const waitStarted = Date.now();
  try {
    return await wait();
  } finally {
    ctx.ownerWaitMs.set(runId, (ctx.ownerWaitMs.get(runId) ?? 0) + Date.now() - waitStarted);
  }
}

export async function awaitApproval(
  ctx: RunControlContext,
  action: Action,
  verdict: PolicyVerdict,
  sessionId: string,
  runId: string,
  handler?: (action: Action, verdict: PolicyVerdict) => Promise<ApprovalDecision>,
): Promise<boolean> {
  const approval: Approval = {
    id: newId("apr"),
    sessionId,
    runId,
    action,
    status: "pending",
    createdAt: nowUnix(),
    expiresAt: approvalExpiry(nowUnix()),
  };
  ctx.store.createApproval(approval);
  ctx.emitEvent(sessionId, runId, "approval.requested", {
    approvalId: approval.id,
    action,
    code: verdict.code,
    reason: verdict.reason,
    alternative: verdict.alternative,
    expiresAt: approval.expiresAt,
  });
  ctx.audit("approval.requested", `${action.summary} — ${verdict.reason}`, { sessionId, runId, data: { approvalId: approval.id } });

  if (handler) {
    let decision: ApprovalDecision = "deny";
    try {
      decision = await handler(action, verdict);
    } catch {
      decision = "deny";
    }
    const ok = decideApproval(ctx, approval.id, decision);
    return ok;
  }

  return new Promise<boolean>((resolvePromise) => {
    const expiresInMs = Math.max(1000, approval.expiresAt * 1000 - Date.now());
    const timer = setTimeout(() => {
      if (ctx.approvalWaiters.has(approval.id)) {
        ctx.approvalWaiters.delete(approval.id);
        ctx.store.decideApproval(approval.id, "expired");
        ctx.emitEvent(sessionId, runId, "approval.decided", { approvalId: approval.id, decision: "expired" });
        resolvePromise(false);
      }
    }, expiresInMs);
    ctx.approvalWaiters.set(approval.id, { resolve: resolvePromise, timer });
  });
}

export function decideApproval(ctx: RunControlContext, approvalId: string, decision: ApprovalDecision): boolean {
  const approval = ctx.store.getApproval(approvalId);
  if (!approval) throw new Error("Approval not found.");
  if (approval.status !== "pending") {
    return approval.status === "approved";
  }
  const approved = decision !== "deny";
  const status = approved ? "approved" : "denied";
  ctx.store.decideApproval(approvalId, status, decision);
  if (approved && (decision === "session" || decision === "project") && approval.sessionId && !approval.action.effects.onlyOnce) {
    const session = ctx.store.getSession(approval.sessionId);
    const workspaceId = session?.workspaceId;
    if (workspaceId) {
      // A shell command is free text, so a yes for "the project" is kept for this chat only.
      const scope = decision === "session" || SHELL_TOOLS.has(approval.action.tool) ? "session" : "project";
      ctx.store.addGrant({
        id: newId("grant"),
        kind: approval.action.kind,
        tool: approval.action.tool,
        scope,
        sessionId: scope === "session" ? approval.sessionId : undefined,
        workspaceId: scope === "project" ? workspaceId : undefined,
        createdAt: nowUnix(),
        expiresAt: nowUnix() + (scope === "session" ? 24 * 3600 : 7 * 24 * 3600),
      });
    }
  }
  if (approval.sessionId) {
    ctx.emitEvent(approval.sessionId, approval.runId, "approval.decided", {
      approvalId,
      decision,
      status,
      tool: approval.action.tool,
    });
  }
  ctx.audit(
    "approval.decided",
    `${decision === "deny" ? "Denied" : `Approved (${decision})`}: ${approval.action.summary}`,
    { sessionId: approval.sessionId, runId: approval.runId, data: { approvalId, decision } },
  );
  const waiter = ctx.approvalWaiters.get(approvalId);
  if (waiter) {
    clearTimeout(waiter.timer);
    ctx.approvalWaiters.delete(approvalId);
    waiter.resolve(approved);
  }
  return approved;
}

export function revokeGrant(ctx: RunControlContext, id: string): void {
  ctx.store.revokeGrant(id);
  ctx.audit("grant.revoke", `Revoked grant ${id}`, {});
}

export function startTurn(ctx: RunControlContext, sessionId: string, input: RunRequest, options: { autonomous?: boolean; model?: string; approve?: (action: Action, verdict: PolicyVerdict) => Promise<ApprovalDecision> } = {}): TurnHandle {
  // A model benchmark owns the local model. Its throwaway service has its own idle SetupController, so it is not blocked.
  if (ctx.setup.benchRunning()) throw new Error(BENCH_BUSY_MESSAGE);
  const session = ctx.store.getSession(sessionId);
  if (!session) throw new Error("Session not found.");
  const workspace = ctx.store.getWorkspace(session.workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const text = (input.text ?? "").trim();
  if (!text) throw new Error("Type a request first.");
  const { mode, access, route } = resolveRunDefaults(ctx.config.config.harness, input);
  if (access === "full" && input.confirmFull !== FULL_ACCESS_PHRASE) {
    throw new Error(`Type exactly "${FULL_ACCESS_PHRASE}" to use Full access.`);
  }
  const run: RunRecord = {
    id: newId("run"),
    sessionId,
    workspaceId: workspace.id,
    status: "planning",
    mode,
    access,
    route,
    model: "resolving",
    prompt: text,
    startedAt: nowUnix(),
  };
  // Checked before anything is stored, so a file that is gone leaves no run behind.
  const attached = input.attachments?.length ? attachmentsFor(ctx.config.dataDir, input.attachments, sessionId) : [];
  ctx.store.createRun(run);
  if (session.title === DEFAULT_SESSION_TITLE && session.lastMessage === undefined) {
    const title = deriveSessionTitle(text);
    ctx.store.updateSession(sessionId, { title });
    ctx.emitEvent(sessionId, run.id, "session.titled", { title, source: "auto" });
  }
  const refs = bindAttachments(ctx.config.dataDir, attached, sessionId);
  ctx.emitEvent(sessionId, run.id, "turn.started", { prompt: text, mode, access, route, ...(refs.length ? { attachments: refs } : {}) });
  // The same rule as for files Faraday reads itself: from here on this chat stays with the models on this computer.
  if (refs.length && !isPersonalChat(ctx.store, sessionId)) ctx.emitEvent(sessionId, run.id, "note", { kind: "personal", text: "You attached a file. From here on this chat stays with the models on your computer." });
  ctx.audit("turn.started", `Started a ${mode} turn in ${workspace.name}`, { sessionId, runId: run.id, data: { access, route } });
  const skills = Array.isArray(input.skills) ? input.skills.filter((name): name is string => typeof name === "string") : [];
  void ctx.runLoop.executeRun(run.id, { ...options, allowDemo: input.allowDemo === true }, skills).catch((error) => {
    finishRunWithError(ctx, run.id, sessionId, error instanceof Error ? error.message : String(error));
  });
  return { runId: run.id, sessionId };
}

export function cancelRun(ctx: RunControlContext, runId: string): void {
  // Only a run still in progress can be stopped. Recording a stop for a finished or unknown run would never be cleared.
  const run = ctx.store.getRun(runId);
  if (!run || ["done", "failed", "cancelled"].includes(run.status)) return;
  ctx.cancelledRuns.add(runId);
  runCancellation(ctx, runId).promise.catch(() => undefined);
  ctx.runCancellations.get(runId)?.reject(new Error("Run cancelled."));
  ctx.runCancellations.get(runId)?.controller.abort();
  denyRunOwnerRequests(ctx, runId);
}

/** A stopped run's pending approvals are denied and its questions cancelled, so answering late cannot run a tool. */
export function denyRunOwnerRequests(ctx: RunControlContext, runId: string): void {
  for (const approval of ctx.store.listApprovals("pending", 500)) {
    if (approval.runId === runId) decideApproval(ctx, approval.id, "deny");
  }
  for (const question of ctx.store.listQuestions(500)) {
    if (question.runId !== runId || question.status !== "pending") continue;
    const waiter = ctx.questionWaiters.get(question.id);
    if (waiter) {
      clearTimeout(waiter.timer);
      ctx.questionWaiters.delete(question.id);
    }
    ctx.store.cancelQuestion(question.id);
    ctx.emitEvent(question.sessionId, runId, "question.answered", { questionId: question.id, answer: "(run stopped)", status: "cancelled" });
    waiter?.resolve("The owner stopped this run before answering. Do not continue this action.");
  }
}

export function runCancellation(ctx: RunControlContext, runId: string): { promise: Promise<never>; reject: (error: Error) => void; controller: AbortController } {
  let entry = ctx.runCancellations.get(runId);
  if (!entry) {
    let reject: (error: Error) => void = () => undefined;
    const promise = new Promise<never>((_resolve, rejectPromise) => {
      reject = rejectPromise;
    });
    entry = { promise, reject, controller: new AbortController() };
    ctx.runCancellations.set(runId, entry);
    if (ctx.cancelledRuns.has(runId)) reject(new Error("Run cancelled."));
  }
  return entry;
}

export function waitForRun(ctx: RunControlContext, runId: string): Promise<TurnResult> {
  const existing = ctx.store.getRun(runId);
  if (existing && ["done", "failed", "cancelled"].includes(existing.status)) {
    return Promise.resolve({
      runId,
      sessionId: existing.sessionId,
      status: existing.status,
      text: "",
      error: existing.error,
    });
  }
  return new Promise((resolvePromise) => {
    const list = ctx.runWaiters.get(runId) ?? [];
    list.push(resolvePromise);
    ctx.runWaiters.set(runId, list);
  });
}

export function resolveRunWaiters(ctx: RunControlContext, result: TurnResult): void {
  const waiters = ctx.runWaiters.get(result.runId) ?? [];
  ctx.runWaiters.delete(result.runId);
  for (const waiter of waiters) waiter(result);
}

export function finishRunWithError(ctx: RunControlContext, runId: string, sessionId: string, message: string): void {
  const run = ctx.store.getRun(runId);
  if (!run) return;
  ctx.store.updateRun(runId, { status: "failed", error: message, finishedAt: nowUnix() });
  ctx.emitEvent(sessionId, runId, "turn.failed", { error: message });
  ctx.audit("run.failed", message, { sessionId, runId });
  resolveRunWaiters(ctx, { runId, sessionId, status: "failed", text: "", error: message });
}

export function askOwner(ctx: RunControlContext, sessionId: string, runId: string, question: string, options?: string[]): Promise<string> {
  const clean = question.trim();
  if (!clean) return Promise.reject(new Error("ask_owner needs a question."));
  const record: OwnerQuestion = {
    id: newId("q"),
    sessionId,
    runId,
    question: clean.slice(0, 2000),
    options,
    status: "pending",
    createdAt: nowUnix(),
  };
  ctx.store.createQuestion(record);
  ctx.emitEvent(sessionId, runId, "question.asked", { question: record });
  ctx.audit("question.asked", `Asked the owner: ${clean.slice(0, 120)}`, { sessionId, runId, data: { questionId: record.id } });
  const timeoutMs = Math.max(5_000, Number(process.env.FARADAY_QUESTION_TIMEOUT_MS ?? 900_000) || 900_000);
  return new Promise<string>((resolvePromise) => {
    const timer = setTimeout(() => {
      if (!ctx.questionWaiters.has(record.id)) return;
      ctx.questionWaiters.delete(record.id);
      ctx.store.cancelQuestion(record.id);
      ctx.emitEvent(sessionId, runId, "question.answered", { questionId: record.id, answer: "(timed out)", status: "cancelled" });
      resolvePromise("The owner did not answer before the question timed out. Continue with your best judgement or stop and explain what you need.");
    }, timeoutMs);
    ctx.questionWaiters.set(record.id, { resolve: resolvePromise, timer });
  });
}

export function answerQuestion(ctx: RunControlContext, id: string, answer: string): OwnerQuestion {
  const existing = ctx.store.getQuestion(id);
  if (!existing) throw new Error("Question not found.");
  if (existing.status !== "pending") throw new Error(`This question is already ${existing.status}.`);
  const clean = answer.trim();
  if (!clean) throw new Error("Type an answer first.");
  const updated = ctx.store.answerQuestion(id, clean);
  ctx.emitEvent(existing.sessionId, existing.runId, "question.answered", { questionId: id, answer: clean, status: "answered" });
  ctx.audit("question.answered", `Owner answered question ${id}`, { sessionId: existing.sessionId, runId: existing.runId, data: { questionId: id } });
  const waiter = ctx.questionWaiters.get(id);
  if (waiter) {
    clearTimeout(waiter.timer);
    ctx.questionWaiters.delete(id);
    waiter.resolve(clean);
  }
  return updated ?? existing;
}

export function revertRun(ctx: RunControlContext, runId: string, options: { force?: boolean } = {}): { runId: string; restored: number; skipped: string[] } {
  const run = ctx.store.getRun(runId);
  if (!run) throw new Error("Run not found.");
  const workspace = ctx.store.getWorkspace(run.workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const checkpoints = ctx.store.listRunCheckpoints(runId);
  if (checkpoints.length === 0) throw new Error("This run made no file changes to revert.");
  // Newest first. A file changed several times in the run is compared with its last change only.
  const seen = new Set<string>();
  const conflict = checkpoints.find((checkpoint) => {
    if (seen.has(checkpoint.path)) return false;
    seen.add(checkpoint.path);
    const full = checkpointPath(workspace.path, checkpoint.path);
    const current = readMaybe(full);
    if (current === null) return checkpoint.existed;
    return checkpoint.existed ? current !== checkpoint.after : current !== checkpoint.after;
  });
  if (conflict && !options.force) {
    throw new Error(
      `Revert stopped: ${conflict.path} changed after the run. Revert again with force to overwrite it, or restore the file yourself.`,
    );
  }
  let restored = 0;
  const skipped: string[] = [];
  for (const checkpoint of checkpoints) {
    const full = checkpointPath(workspace.path, checkpoint.path);
    try {
      refuseNonUtf8(full, checkpoint.path);
      if (checkpoint.existed && checkpoint.before !== null) {
        writeFileSync(full, checkpoint.before, "utf8");
        restored++;
      } else {
        if (existsSync(full)) rmSync(full, { force: true });
        restored++;
      }
      ctx.store.markCheckpointReverted(checkpoint.id);
    } catch (error) {
      skipped.push(`${checkpoint.path}: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
  ctx.emitEvent(run.sessionId, runId, "note", { kind: "revert", text: `Reverted ${restored} file change(s) from this run.`, skipped });
  ctx.audit("run.reverted", `Reverted ${restored} file change(s) from run`, { sessionId: run.sessionId, runId, data: { restored, skipped } });
  return { runId, restored, skipped };
}

export function createRunControlApi(ctx: RunControlContext) {
  return {
    proposeApproval: bindCtx(ctx, proposeApproval),
    untimedOwnerWait: <T>(runId: string, wait: () => Promise<T>): Promise<T> => untimedOwnerWait(ctx, runId, wait),
    awaitApproval: bindCtx(ctx, awaitApproval),
    decideApproval: bindCtx(ctx, decideApproval),
    revokeGrant: bindCtx(ctx, revokeGrant),
    startTurn: bindCtx(ctx, startTurn),
    cancelRun: bindCtx(ctx, cancelRun),
    denyRunOwnerRequests: bindCtx(ctx, denyRunOwnerRequests),
    runCancellation: bindCtx(ctx, runCancellation),
    waitForRun: bindCtx(ctx, waitForRun),
    resolveRunWaiters: bindCtx(ctx, resolveRunWaiters),
    finishRunWithError: bindCtx(ctx, finishRunWithError),
    askOwner: bindCtx(ctx, askOwner),
    answerQuestion: bindCtx(ctx, answerQuestion),
    revertRun: bindCtx(ctx, revertRun),
  };
}

export type RunControlApi = ReturnType<typeof createRunControlApi>;
