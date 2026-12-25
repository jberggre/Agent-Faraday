// Subagents and helper delegation: the read-only subagent a run can start,
// the external helper runs, and the direct helper delegation the daemon and
// CLI call. Reached through service.subagents.

import { isLocalModel } from "./reach.ts";
import { join } from "node:path";
import { approvedOwnRules, projectRulesBlock } from "./projectRules.ts";
import { askWithFallback } from "./thinking.ts";
import type { AgentRole, RunMode, RunRecord, Workspace } from "@faraday/protocol";
import { clampText, newId, nowUnix } from "@faraday/protocol";
import { agentsForJob, defaultAgents } from "./config.ts";
import type { ConfigStore } from "./config.ts";
import { checkOutbound, policyOf } from "./fenceFloor.ts";
import { takeGpuTurn } from "./gpuTurns.ts";
import { createGuard, observeToolCall, LOOK_STOP_AT } from "./loopGuard.ts";
import { capToolResult, compileContext, modelWindowFor } from "./context.ts";
import type { ModelAdapter, ModelMessage } from "./models.ts";
import { detectHelpers } from "./passports.ts";
import type { PassportStore } from "./passports.ts";
import { getHelperAdapter, normalizeHelperTaskMode } from "./helperRegistry.ts";
import type { HelperTaskMode } from "./helperRegistry.ts";
import { shadowDelegation, shadowWiringFor } from "./ledger/shadow.ts";
import { runHelperTask } from "./orchestrator.ts";
import { bindCtx, READ_ONLY_TOOLS, stableJson } from "./serviceTypes.ts";
import { staysLocal } from "./reachRun.ts";
import type { Store } from "./store.ts";
import type { ToolDefinition, ToolResult } from "./tools.ts";
import type { createConnectionsApi } from "./connections.ts";
import type { createSessionsApi } from "./sessions.ts";
import type { createToolCallsApi } from "./toolCalls.ts";
import type { FaradayService } from "./service.ts";

export interface SubagentsContext {
  readonly store: Store;
  readonly config: ConfigStore;
  /** The data folder; the router shadow ledger lives under it when FARADAY_SHADOW_ROUTER=1. */
  readonly dataDir: string;
  readonly tools: Map<string, ToolDefinition>;
  readonly passports: PassportStore;
  /** Read live from the class: the set is cleared and filled while runs stop. */
  readonly cancelledRuns: Set<string>;
  /** Read live from the class: time spent waiting is left out of the run's time limit. */
  readonly ownerWaitMs: Map<string, number>;
  /** Live read of the connections namespace, which is built after this context. */
  readonly connections: ReturnType<typeof createConnectionsApi>;
  /** Live read of the sessions namespace, which is built after this context. */
  readonly sessions: ReturnType<typeof createSessionsApi>;
  /** Live read of the tool calls namespace, which is built after this context. */
  readonly toolCalls: ReturnType<typeof createToolCallsApi>;
  /** Stays on the class. Passed as closures so the event sequence and audit log are unchanged. */
  audit: FaradayService["audit"];
  emitEvent: FaradayService["emitEvent"];
}

export async function runSubagent(
  ctx: SubagentsContext,
  workspace: Workspace,
  sessionId: string,
  runId: string,
  privateMode: boolean,
  adapter: ModelAdapter,
  prompt: string,
  roleInput: string,
): Promise<string> {
  const role = roleInput === "review" || roleInput === "plan" ? roleInput : "explore";
  const typedPrompt = prompt.trim().slice(0, 4000);
  if (!typedPrompt) throw new Error("A subagent needs a task prompt.");
  let cleanPrompt = typedPrompt;
  const agents = ctx.config.agents.length > 0 ? ctx.config.agents : defaultAgents();
  const job = role === "review" ? "review" : role === "plan" ? "plan" : "quick answer";
  const baseAgent = agentsForJob(agents, job)[0] ?? agents[0];
  const readOnlyTools = ["fs_list", "fs_read", "fs_read_range", "fs_outline", "fs_search", "memory_search"];
  const subAgent: AgentRole = {
    ...baseAgent,
    tools: readOnlyTools.filter((name) => ctx.tools.has(name)),
    skills: [],
    maxSteps: Math.max(2, Math.min(6, baseAgent.maxSteps || 6)),
  };
  const subMode: RunMode = role === "review" ? "review" : role === "plan" ? "plan" : "ask";

  if (!isLocalModel(adapter)) {
    if (workspace.private) throw new Error("Private workspaces cannot use outside helpers.");
    const fence = checkOutbound(policyOf(ctx.config.config.privacy), { text: typedPrompt, privateProject: workspace.private });
    if (fence.blocked) {
      const receiptId = newId("fence");
      ctx.store.addFenceReceipt(receiptId, `subagent:${adapter.model}`, fence.findings, fence.reason);
      ctx.audit("subagent.blocked", `Privacy checks blocked a subagent prompt: ${fence.reason}`, {
        sessionId,
        runId,
        data: { receiptId },
      });
      throw new Error(`Privacy checks blocked sending the subagent prompt to ${adapter.model}: ${fence.reason} Record ${receiptId}.`);
    }
    cleanPrompt = fence.text;
  }

  const toolSpecs = subAgent.tools
    .map((name) => ctx.tools.get(name))
    .filter((tool): tool is ToolDefinition => Boolean(tool))
    .map((tool) => ({ name: tool.name, description: tool.description, parameters: tool.parameters }));
  const allowedSubTools = new Set(toolSpecs.map((tool) => tool.name));
  const memories = ctx.store.listFacts(8).filter((fact) => isLocalModel(adapter) || (fact.privacy !== "private" && !checkOutbound(policyOf(ctx.config.config.privacy), { text: fact.text }).blocked));
  const ownRules = approvedOwnRules(workspace.path, join(ctx.config.dataDir, "project-rules.json"));
  const compiled = compileContext({
    projectNotes: ownRules ? projectRulesBlock(ownRules) : undefined,
    workspace,
    agent: subAgent,
    mode: subMode,
    tools: toolSpecs,
    memories,
    history: [],
    prompt: cleanPrompt,
    modelWindow: adapter.kind === "local" ? ctx.config.config.models.localContextWindow : modelWindowFor(adapter.model),
    compactionThreshold: ctx.config.config.harness.compactionThreshold,
  });
  const subCtx = ctx.toolCalls.toolContext(workspace, sessionId, runId, privateMode, () => adapter, false);
  const messages: ModelMessage[] = [...compiled.messages];
  const started = Date.now();
  let steps = 0;
  let finalText = "";
  let tokensIn = 0;
  let tokensOut = 0;
  let costUsd = 0;
  let cancelled = false;
  const guard = createGuard();

  for (let step = 0; step < subAgent.maxSteps; step++) {
    steps = step + 1;
    if (ctx.cancelledRuns.has(runId)) {
      cancelled = true;
      break;
    }
    await takeGpuTurn(ctx, { sessionId, runId, adapter });
    const response = await askWithFallback(adapter, {
      messages,
      tools: toolSpecs,
      workspace,
      mode: subMode,
      privateMode,
    });
    tokensIn += response.tokensIn;
    tokensOut += response.tokensOut;
    costUsd += response.costUsd;
    if (ctx.cancelledRuns.has(runId)) {
      cancelled = true;
      break;
    }
    if (response.toolCalls.length === 0) {
      finalText = response.text.trim();
      break;
    }
    const calls = response.toolCalls.filter((call) => allowedSubTools.has(call.name));
    if (calls.length === 0) {
      finalText = `The subagent asked for a tool it cannot use (${response.toolCalls.map((call) => call.name).join(", ")}). A subagent is read-only.`;
      break;
    }
    messages.push({ role: "assistant", content: response.text, toolCalls: calls });
    // Every call in the batch is observed before any runs, so a stop never runs part of the batch.
    const observations = calls.map((call) => observeToolCall(guard, { name: call.name, argsKey: stableJson(call.arguments) }, !READ_ONLY_TOOLS.has(call.name), "subagent"));
    if (observations.some((observed) => observed.stop)) {
      finalText = `The subagent stopped after ${LOOK_STOP_AT} looks at the code in a row without a report. Last looks: ${guard.recentLooks.join("; ")}`;
      break;
    }
    for (const [index, call] of calls.entries()) {
      if (ctx.cancelledRuns.has(runId)) {
        cancelled = true;
        break;
      }
      const tool = ctx.tools.get(call.name);
      let toolResult: ToolResult;
      try {
        toolResult = tool ? await tool.run(call.arguments, subCtx) : { ok: false, output: `TOOL NOT FOUND: ${call.name}.` };
      } catch (error) {
        toolResult = { ok: false, output: `Error: ${error instanceof Error ? error.message : String(error)}` };
      }
      const nudge = observations[index].nudge;
      let content = `${toolResult.ok ? toolResult.output : `TOOL FAILED: ${toolResult.output}`}${nudge ? `\n\n${nudge}` : ""}`;
      // The same check the main run makes. A subagent has no one to ask, so what it finds is left out.
      if (!isLocalModel(adapter)) {
        const fence = checkOutbound(policyOf(ctx.config.config.privacy), { text: content });
        content = fence.blocked ? `NOT SHOWN: privacy checks keep this result on this computer. ${fence.reason}` : fence.text;
      }
      messages.push({
        role: "tool",
        toolCallId: call.id,
        toolName: call.name,
        content: capToolResult(content),
      });
    }
    if (cancelled) break;
  }

  if (cancelled) {
    finalText = "The subagent was cancelled before it produced a final report.";
  }
  if (!finalText) {
    finalText = `The subagent reached its ${subAgent.maxSteps}-step limit before it produced a final report. Narrow the question and try again.`;
  }
  const durationMs = Date.now() - started;
  ctx.store.addMetric({
    id: newId("met"),
    at: nowUnix(),
    kind: "model_call",
    name: adapter.model,
    tokensIn,
    tokensOut,
    costUsd,
    durationMs,
    meta: { runId, sessionId, subagent: true, role, steps },
  });
  ctx.emitEvent(sessionId, runId, "note", {
    kind: "subagent",
    role,
    agent: subAgent.name,
    steps,
    prompt: cleanPrompt.slice(0, 300),
    text: finalText.slice(0, 2000),
    durationMs,
  });
  ctx.audit("subagent.run", `Read-only subagent (${role}) finished in ${steps} step(s) with ${adapter.model}`, {
    sessionId,
    runId,
    data: { role, steps, costUsd },
  });
  return finalText;
}

/** The lines that changed with a little around them. Lines the two share at the start and end are left out. */
function helperDiff(path: string, before: string | null, after: string): string {
  const oldLines = before === null ? [] : before.split("\n");
  const newLines = after.split("\n");
  const shared = Math.min(oldLines.length, newLines.length);
  let start = 0;
  while (start < shared && oldLines[start] === newLines[start]) start++;
  let end = 0;
  while (end < shared - start && oldLines[oldLines.length - 1 - end] === newLines[newLines.length - 1 - end]) end++;
  const around = (lines: string[]) => lines.map((line) => `  ${line}`);
  const cut = (lines: string[], sign: string) => [...lines.slice(0, 200).map((line) => `${sign} ${line}`), ...(lines.length > 200 ? [`  (${lines.length - 200} more lines)`] : [])];
  return [
    `--- a/${path}`,
    `+++ b/${path}`,
    `@@ from line ${start + 1} @@`,
    ...around(oldLines.slice(Math.max(0, start - 3), start)),
    ...cut(oldLines.slice(start, oldLines.length - end), "-"),
    ...cut(newLines.slice(start, newLines.length - end), "+"),
    ...around(oldLines.slice(oldLines.length - end, oldLines.length - end + 3)),
  ].join("\n");
}

export async function delegateToHelper(
  ctx: SubagentsContext,
  helperId: string,
  prompt: string,
  workspace: Workspace,
  sessionId: string,
  runId: string,
  modeInput?: string,
  signal?: AbortSignal,
  timeoutMs?: number,
): Promise<string> {
  // Every way to a helper comes through here: the model's tool, a plan step, the owner's hand-off.
  if (staysLocal(ctx.store, sessionId)) throw new Error('This chat has seen your own files or was used on "This computer only", so it is not handed to an outside helper.');
  const helpers = detectHelpers(ctx.passports, true);
  const ready = new Set<string>(
    helpers.filter((h) => h.installed && h.reviewProof.status === "proven").map((h) => h.id),
  );
  for (const provider of ctx.config.config.models.providers) {
    if (!provider.apiKeyEnv || provider.secretId || process.env[provider.apiKeyEnv]) {
      ready.add(provider.id);
    }
  }
  shadowDelegation(shadowWiringFor(ctx.dataDir, ctx.audit), {
    mode: modeInput,
    helperId,
    now: new Date().toISOString(),
    private: workspace.private,
    ready,
    sessionId,
    runId,
  });
  const helper = helpers.find((h) => h.id === helperId);
  if (!helper) throw new Error(`Unknown helper: ${helperId}`);
  if (!helper.installed) throw new Error(`${helper.name} is not installed.`);
  const adapter = getHelperAdapter(helperId);
  if (!adapter) throw new Error(`Unknown helper adapter: ${helperId}`);
  if (adapter.blockedReason) throw new Error(`${helper.name} is blocked: ${adapter.blockedReason}`);
  if (workspace.private) throw new Error("Private workspaces cannot use outside helpers.");
  const fence = checkOutbound(policyOf(ctx.config.config.privacy), { text: prompt, privateProject: workspace.private });
  if (fence.blocked) {
    const receiptId = newId("fence");
    ctx.store.addFenceReceipt(receiptId, `helper:${helperId}`, fence.findings, fence.reason);
    ctx.audit("helper.blocked", `Privacy checks blocked delegation to ${helper.name}: ${fence.reason}`, { sessionId, runId, data: { helperId, receiptId } });
    throw new Error(`Privacy checks blocked this delegation: ${fence.reason} Record ${receiptId}.`);
  }
  if (helper.reviewProof.status !== "proven") {
    throw new Error(
      `Helper ${helper.name} is not proved for an external run on this machine (${helper.reviewProof.status}). Prove its review state first with: faraday fleet prove ${helper.id}`,
    );
  }
  const mode: HelperTaskMode = normalizeHelperTaskMode(modeInput);
  const result = await runHelperTask(adapter, {
    prompt: fence.text,
    mode,
    workspacePath: workspace.path,
    policy: policyOf(ctx.config.config.privacy),
    dataDir: ctx.config.dataDir,
    ...(signal !== undefined ? { signal } : {}),
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
  });
  for (const change of result.appliedChanges) {
    ctx.store.addCheckpoint({
      id: newId("ckpt"),
      runId,
      sessionId,
      workspaceId: workspace.id,
      path: change.path,
      existed: change.existed,
      before: change.before,
      after: change.after,
      createdAt: nowUnix(),
    });
  }
  if (result.appliedChanges.length > 0) {
    const diff = result.appliedChanges
      .map((change) => {
        return helperDiff(change.path, change.before, change.after ?? "");
      })
      .join("\n\n");
    ctx.toolCalls.addArtifact(sessionId, runId, "diff", `${helper.name} changes`, clampText(diff, 20_000));
  }
  const confinement = result.sandboxed
    ? "Isolation: bubblewrap — the copy is the only place writes can go; temporary files are kept apart."
    : "Isolation: none (not isolated) — the sandbox is unavailable or not yet checked; the helper ran with your user's file access.";
  const report = [
    `Helper: ${helper.name} (${helper.id})`,
    `Mode: ${mode}`,
    `Exit: ${result.exitCode ?? "null"}${result.timedOut ? " (timed out)" : ""} · ${result.durationMs} ms`,
    confinement,
    `Guard: disposable copy${result.guard === "flags" ? " + helper tool flags" : ""}`,
    result.changedFiles.length > 0 ? `Changed files: ${result.changedFiles.join(", ")}` : "Changed files: none",
    result.appliedChanges.length > 0 ? `Applied with checkpoints: ${result.appliedChanges.map((c) => c.path).join(", ")}` : "",
    result.skipped.length > 0 ? `Skipped: ${result.skipped.join("; ")}` : "",
    "",
    result.output,
  ]
    .filter(Boolean)
    .join("\n");
  ctx.toolCalls.addArtifact(sessionId, runId, "report", `${helper.name} ${mode} ${result.ok ? "report" : "failure"}`, clampText(report, 20_000));
  ctx.store.addMetric({
    id: newId("met"),
    at: nowUnix(),
    kind: "tool_call",
    name: `helper:${helper.id}`,
    tokensIn: 0,
    tokensOut: 0,
    costUsd: 0,
    durationMs: result.durationMs,
    meta: {
      runId,
      sessionId,
      helperId: helper.id,
      mode,
      ok: result.ok,
      sandboxed: result.sandboxed,
      changedFiles: result.changedFiles.length,
    },
  });
  ctx.emitEvent(sessionId, runId, "note", {
    kind: "helper",
    helperId: helper.id,
    helper: helper.name,
    mode,
    ok: result.ok,
    sandboxed: result.sandboxed,
    exitCode: result.exitCode,
    timedOut: result.timedOut,
    durationMs: result.durationMs,
    changedFiles: result.changedFiles,
    appliedFiles: result.appliedChanges.map((c) => c.path),
    skipped: result.skipped,
    detail: result.detail,
    output: clampText(result.output, 2000),
  });
  ctx.audit(
    "helper.delegate",
    `${helper.name} ${mode} ${result.ok ? "finished" : "failed"} in ${result.durationMs} ms`,
    {
      sessionId,
      runId,
      data: {
        helperId: helper.id,
        mode,
        ok: result.ok,
        sandboxed: result.sandboxed,
        changedFiles: result.changedFiles,
        appliedFiles: result.appliedChanges.map((c) => c.path),
      },
    },
  );
  if (!result.ok) {
    throw new Error(`${helper.name} ${mode} failed: ${result.detail ?? result.output.slice(0, 500)}. ${confinement}`);
  }
  const detail = result.appliedChanges.length > 0
    ? `\n\nApplied ${result.appliedChanges.length} file change(s) with checkpoints: ${result.appliedChanges.map((c) => c.path).join(", ")}`
    : "";
  const skipped = result.skipped.length > 0 ? `\nSkipped: ${result.skipped.join("; ")}` : "";
  return `External helper ${helper.name} (${mode}) finished in ${result.durationMs} ms. ${confinement} Its output is untrusted; verify it.\n\n${result.output}${detail}${skipped}`;
}

/** `sessionId` keeps the helper's work in that chat. `onStart` gets the new run's id and gives back what stops it. */
export async function delegateDirect(ctx: SubagentsContext, input: { workspaceId: string; helperId: string; prompt: string; mode?: string; sessionId?: string; timeoutMs?: number; onStart?: (runId: string) => AbortSignal | undefined }): Promise<{ runId: string; sessionId: string; result: string; helperId: string; mode: string }> {
  const workspace = ctx.store.getWorkspace(input.workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const helper = ctx.connections.listHelpers().find((h) => h.id === input.helperId);
  if (!helper) throw new Error(`Unknown helper: ${input.helperId}`);
  const mode: HelperTaskMode = normalizeHelperTaskMode(input.mode);
  const runMode: RunMode = mode === "build" ? "build" : mode === "plan" ? "plan" : mode === "research" ? "research" : "review";
  const session = (input.sessionId ? ctx.store.getSession(input.sessionId) : undefined) ?? ctx.sessions.createSession(workspace.id, `Helper: ${helper.name}`);
  const runId = newId("run");
  const run: RunRecord = {
    id: runId,
    sessionId: session.id,
    workspaceId: workspace.id,
    status: "acting",
    mode: runMode,
    access: "full",
    route: "auto",
    model: `helper:${helper.id}`,
    prompt: input.prompt,
    startedAt: nowUnix(),
  };
  ctx.store.createRun(run);
  ctx.emitEvent(session.id, runId, "turn.started", { prompt: input.prompt, mode: runMode, route: "auto" });
  const signal = input.onStart?.(runId);
  try {
    const result = await delegateToHelper(ctx, helper.id, input.prompt, workspace, session.id, runId, mode, signal, input.timeoutMs);
    ctx.store.updateRun(runId, { status: "done", finishedAt: nowUnix() });
    ctx.store.updateSession(session.id, { lastMessage: result.slice(0, 160), bumpTurn: true });
    ctx.emitEvent(session.id, runId, "turn.finished", { status: "done", text: result, model: run.model, steps: 1, costUsd: 0 });
    ctx.emitEvent(session.id, runId, "receipt.issued", { runId, summary: `${mode} helper run finished with ${helper.name}`, steps: 1, costUsd: 0 });
    return { runId, sessionId: session.id, result, helperId: helper.id, mode };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    ctx.store.updateRun(runId, { status: signal?.aborted ? "cancelled" : "failed", error: message, finishedAt: nowUnix() });
    ctx.emitEvent(session.id, runId, "turn.failed", { error: message, cancelled: signal?.aborted === true });
    ctx.audit("run.failed", message, { sessionId: session.id, runId });
    throw error;
  }
}

/** The service.subagents namespace: bound to the service context, so callers pass no ctx. */
export function createSubagentsApi(ctx: SubagentsContext) {
  return {
    runSubagent: bindCtx(ctx, runSubagent),
    delegateToHelper: bindCtx(ctx, delegateToHelper),
    delegateDirect: bindCtx(ctx, delegateDirect),
  };
}
