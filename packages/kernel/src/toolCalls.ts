// Tool calls inside a run: the tool context a run hands its tools, the policy
// check and execution of each model tool call, and run artifacts. Reached
// through service.toolCalls. Subagents and helper delegation live in subagents.ts (service.subagents).

import { worthChecking } from "./checkable.ts";
import { argumentProblem } from "./argumentCheck.ts";
import { closestTool } from "./closestTool.ts";
import { ASK_FOR_PATH, freeName, observeMissingPath } from "./missingPath.ts";
import type { AccessMode, Action, ApprovalDecision, Artifact, Fact, PolicyVerdict, RunMode, Workspace } from "@faraday/protocol";
import { clampText, newId, nowUnix } from "@faraday/protocol";
import type { FaradayService } from "./service.ts";
import type { MemoryService } from "./memory.ts";
import type { ModelAdapter, ModelMessage } from "./models.ts";
import { evaluateAction, isReadOnlyMode } from "./policy.ts";
import { observeCheck, observeEdit, observeLook } from "./backAndForth.ts";
import type { RunGuard } from "./loopGuard.ts";
import type { Store } from "./store.ts";
import type { ToolContext, ToolDefinition, ToolResult } from "./tools.ts";
import { bindCtx } from "./serviceTypes.ts";
import type { ConfigStore } from "./config.ts";
import { sanitizeForDisplay } from "./displayText.ts";
import { makePictureForConfig, type PictureRecord } from "./pictureRender.ts";
import { isLocalModel, PERSONAL_MARK } from "./reach.ts";
import { KEEPS_AFTER_CHAT, kept, describeSchedule } from "./remember.ts";
import { NO_OTHER_WAY } from "./helperAsk.ts";
import { createReachState, isPersonalChat, judgeCall, judgeSending, staysLocal } from "./reachRun.ts";
import { holdRepeat } from "./runResume.ts";
import type { ResumePlan } from "./runResume.ts";

export interface ToolCallsContext {
  readonly store: Store;
  readonly config: ConfigStore;
  readonly memory: MemoryService;
  readonly tools: Map<string, ToolDefinition>;
  /** Read live from the class: the set is cleared and filled while runs stop. */
  readonly cancelledRuns: Set<string>;
  readonly ops: FaradayService["ops"];
  readonly runControl: FaradayService["runControl"];
  /** Stays on the class. Passed as closures so the event sequence and audit log are unchanged. */
  audit: FaradayService["audit"];
  emitEvent: FaradayService["emitEvent"];
  createDraft: FaradayService["createDraft"];
  createJob: FaradayService["scheduler"]["createJob"];
  webSearch: FaradayService["webSearch"];
  gitInfo: FaradayService["gitInfo"];
  browserCheck: FaradayService["browserCheck"];
  untimedOwnerWait: <T>(runId: string, wait: () => Promise<T>) => Promise<T>;
  proposeApproval: (action: Action, verdict: PolicyVerdict, sessionId: string, runId: string, handler?: (action: Action, verdict: PolicyVerdict) => Promise<ApprovalDecision>) => Promise<boolean>;
  askOwner: (sessionId: string, runId: string, question: string, options?: string[]) => Promise<string>;
  spawnBackgroundProcess: (workspace: Workspace, sessionId: string, runId: string, privateMode: boolean, command: string, network: boolean) => Promise<string>;
  manageBackgroundProcess: (sessionId: string, workspaceId: string, action: string, id: string | undefined, lines?: number) => Promise<string>;
  runSubagent: (workspace: Workspace, sessionId: string, runId: string, privateMode: boolean, adapter: ModelAdapter, prompt: string, roleInput: string) => Promise<string>;
  delegateToHelper: (helperId: string, prompt: string, workspace: Workspace, sessionId: string, runId: string, modeInput?: string) => Promise<string>;
}

const markPersonal = (text: string): string => `${PERSONAL_MARK}\n${text}`;

export function toolContext(
  ctx: ToolCallsContext,
  workspace: Workspace,
  sessionId: string,
  runId: string,
  privateMode: boolean,
  getAdapter: () => ModelAdapter,
  allowSubagent = true,
): ToolContext {
  const reach = createReachState(ctx, workspace, sessionId, runId, () => isLocalModel(getAdapter()));
  // What a task set up here may do: never more than this run, and never Full access, because nobody watches it.
  const taskRun = () => {
    const run = ctx.store.getRun(runId);
    const personal = staysLocal(ctx.store, sessionId);
    return {
      access: run?.access === "full" ? ("auto" as const) : (run?.access ?? "ask"),
      mode: run?.mode ?? "ask",
      route: privateMode || personal ? ("private" as const) : (run?.route ?? "private"),
      personal,
    };
  };
  // What is remembered from a chat with a model on this computer stays with such models. The owner can share it later.
  const factStaysLocal = () => privateMode || isPersonalChat(ctx.store, sessionId) || isLocalModel(getAdapter());
  return {
    workspace,
    reach,
    outputs: new Map(),
    sessionId,
    runId,
    privateMode,
    searchMemo: new Map(),
    callbacks: {
      searchMemory: (query) => ctx.memory.searchText(query, isLocalModel(getAdapter())),
      factStaysLocal,
      addMemory: (text) => {
        const fact = ctx.memory.addFact({
          text,
          source: "chat",
          workspaceId: workspace.id,
          // Facts marked private are never given to a model that runs online.
          private: factStaysLocal(),
        });
        return `Remembered: ${fact.text}`;
      },
      describeTaskRun: () => {
        const run = taskRun();
        return `Runs alone in ${workspace.name}: ${run.mode} mode, ${run.access} access, ${run.route === "private" ? "models on this computer only" : `${run.route} route`}. It cannot approve anything.`;
      },
      addSchedule: (made) => {
        const title = clampText(made.text.replace(/\s+/g, " "), 60);
        const when = describeSchedule(made.schedule);
        if (made.kind === "reminder") {
          ctx.createJob({ kind: "reminder", title, prompt: made.text, schedule: made.schedule, access: "ask", mode: "ask", route: "private" });
          return `Reminder set, ${when}. The owner sees it in Faraday when it is due.`;
        }
        const run = taskRun();
        // The mark keeps a task written in a private-files chat away from online models.
        const prompt = run.personal ? markPersonal(made.text) : made.text;
        ctx.createJob({ title, prompt, workspaceId: workspace.id, schedule: made.schedule, access: run.access, mode: run.mode, route: run.route });
        return `Task set up, ${when}.`;
      },
      draftMail: (to, subject, body) => {
        const draft = ctx.createDraft({ to, subject, body });
        return draft.id;
      },
      delegate: async (helperId, prompt, mode) => ctx.delegateToHelper(helperId, prompt, workspace, sessionId, runId, mode),
      subagent: (prompt, role) => {
        if (!allowSubagent) return Promise.reject(new Error("Subagents cannot start another subagent."));
        return ctx.runSubagent(workspace, sessionId, runId, privateMode, getAdapter(), prompt, role);
      },
      spawnBackground: (command, network) => ctx.spawnBackgroundProcess(workspace, sessionId, runId, privateMode, command, Boolean(network)),
      manageProcess: async (action, id, lines) => ctx.manageBackgroundProcess(sessionId, workspace.id, action, id, lines),
      askOwner: (question, options) => ctx.untimedOwnerWait(runId, () => ctx.askOwner(sessionId, runId, question, options)),
      updatePlan: (goal, steps) => {
        ctx.emitEvent(sessionId, runId, "plan.updated", { goal, items: steps.map((s) => s.title), steps });
        ctx.audit("plan.updated", `Plan updated: ${goal}`, { sessionId, runId, data: { steps } });
        return `Plan updated with ${steps.length} step(s): ${steps.map((s) => `[${s.status}] ${s.title}`).join("; ")}`;
      },
      webSearch: (query, maxResults) => ctx.webSearch(query, maxResults),
      makePicture: (input) =>
        ctx.runControl.untimedOwnerWait(runId, () => makePictureForConfig(ctx.config.configDir, input, {
          onStart: (info) => ctx.emitEvent(sessionId, runId, "note", { kind: "picture-progress", id: info.id, prompt: info.prompt, at: nowUnix() }),
          signal: ctx.runControl.runCancellation(runId).controller.signal,
          privateChat: privateMode || isPersonalChat(ctx.store, sessionId),
          ollamaUrl: ctx.config.config.models.ollamaUrl,
        })),
      gitInfo: (action, path, staged) => ctx.gitInfo(workspace, action, path, staged),
      browserCheck: (url, fullPage) => ctx.browserCheck(workspace, url, fullPage),
      monitorReport: () => ctx.ops.monitorReport(),
    },
  };
}

function judgePlaceOf(toolCtx: ToolContext, call: { name: string; arguments: Record<string, unknown> }): ReturnType<typeof judgeCall> | Error {
  if (!toolCtx.reach) return null;
  try {
    return judgeCall(toolCtx.workspace.path, call.name, call.arguments, toolCtx.reach);
  } catch (error) {
    return error instanceof Error ? error : new Error(String(error));
  }
}

/** The chat's tools without those a setting or the mode would turn away, so a hint never names one of them. */
function usableHere(ctx: ToolCallsContext, allowed: Set<string>, run: { mode: RunMode; privateMode: boolean; sandboxProven: boolean }): string[] {
  return [...allowed].filter((name) => {
    const effect = ctx.tools.get(name)?.sideEffect;
    if (!effect) return false;
    if (name === "web_search" && ctx.config.config.search.provider === "none") return false;
    if (isReadOnlyMode(run.mode) && (effect === "workspace" || effect === "process")) return false;
    if (run.privateMode && effect === "network") return false;
    return !(effect === "process" && !run.sandboxProven && !name.startsWith("mcp__"));
  });
}

export async function handleToolCall(
  ctx: ToolCallsContext,
  call: { id: string; name: string; arguments: Record<string, unknown> },
  context: {
    policyCtx: Parameters<typeof evaluateAction>[1];
    policyArgs: { workspace: Workspace; sessionId: string; runId: string; mode: RunMode; access: AccessMode; privateMode: boolean; sandboxProven: boolean; autonomous: boolean };
  },
  toolCtx: ToolContext,
  allowedTools: Set<string>,
  state: { sessionId: string; runId: string; approvalHandler?: (action: Action, verdict: PolicyVerdict) => Promise<ApprovalDecision>; autonomous: boolean; halted: boolean; endWith?: string; guard: RunGuard; resume?: ResumePlan | null },
): Promise<ModelMessage> {
  const { sessionId, runId } = state;
  // A stop between two tool calls of one reply must not let the later calls run.
  if (ctx.cancelledRuns.has(runId)) throw new Error("Run cancelled.");
  const failMessage = (text: string): ModelMessage => ({
    role: "tool",
    toolCallId: call.id,
    toolName: call.name,
    // A helper that was asked for and not allowed: say so before the model goes looking for another way in.
    content: call.name === "delegate" && /^(TOOL NOT|TOOL ERROR|TOOL FAILED|DENIED|NOT )/.test(text) ? `${text}\n\n${NO_OTHER_WAY}` : text,
  });
  if (!allowedTools.has(call.name)) {
    ctx.emitEvent(sessionId, runId, "tool.finished", { toolCallId: call.id, name: call.name, ok: false, denied: true, reason: "This tool is not allowed for the current role, mode or privacy level." });
    if (ctx.tools.has(call.name)) return failMessage(`TOOL NOT AVAILABLE: ${call.name} is not allowed here.`);
    const close = closestTool(call.name, usableHere(ctx, allowedTools, context.policyArgs));
    const next = close ? `The closest one you can use here is ${close}. Nothing was run.` : "Use only the tools you were given. Nothing was run.";
    return failMessage(`TOOL NOT AVAILABLE: there is no tool called ${call.name.slice(0, 80)}. ${next}`);
  }
  const tool = ctx.tools.get(call.name);
  if (!tool) return failMessage(`TOOL NOT FOUND: ${call.name}.`);
  // The file name Faraday chose for a write that keeps coming without one. Never in a job nobody watches.
  let chosen: string | null = null;
  const nameless = observeMissingPath(state.guard.missingPath, call);
  if (nameless !== null) {
    const { mode, autonomous } = context.policyArgs;
    const mayChoose = state.guard.missingPath.streak > 2 && !state.guard.missingPath.declined && !autonomous && !isReadOnlyMode(mode);
    chosen = mayChoose ? freeName(toolCtx.workspace.path, nameless) : null;
    if (!chosen) return failMessage(ASK_FOR_PATH);
    call = { ...call, arguments: { ...call.arguments, path: chosen } };
  }
  const problem = argumentProblem(call.name, tool.parameters, call.arguments);
  if (problem) return failMessage(`TOOL ERROR (bad arguments): ${problem}`);
  // Checked before there is a card, an event or a log line that could hold the text.
  const refused = KEEPS_AFTER_CHAT.has(call.name) ? ctx.memory.refusal(kept(call.arguments.text)) : null;
  if (refused) {
    ctx.emitEvent(sessionId, runId, "tool.finished", { toolCallId: call.id, name: call.name, ok: false, denied: true, code: "not_kept", reason: refused, durationMs: 0 });
    ctx.audit("tool.denied", `${call.name}: ${refused}`, { sessionId, runId, data: { code: "not_kept" } });
    return failMessage(`NOT SAVED: ${refused} Tell the owner it was not saved, without repeating it.`);
  }
  let action: Action;
  try {
    action = tool.action(call.arguments, toolCtx);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    return failMessage(`TOOL ERROR (bad arguments): ${message}`);
  }
  // What the owner reads to decide, before any wording a later step adds: a tool's arguments can come from the
  // model, which can be steered by text in a file or a web page, so this text is never trusted to lay itself out.
  action.summary = sanitizeForDisplay(action.summary);
  action.preview = { ...action.preview, body: sanitizeForDisplay(action.preview.body) };
  const place = judgePlaceOf(toolCtx, call);
  if (place instanceof Error) return failMessage(`TOOL ERROR (bad arguments): ${place.message}`);
  const outside = place?.verdict ?? (toolCtx.reach && isPersonalChat(ctx.store, sessionId) ? judgeSending(action) : null);
  if (outside?.verdict === "ask") {
    action.effects = { ...action.effects, onlyOnce: true };
    if (place) action.summary = `${action.summary} (outside this project: ${place.where})`;
  }
  if (chosen) {
    const note = `The model gave no file name, so Faraday chose ${chosen}.`;
    action.effects = { ...action.effects, onlyOnce: true };
    action.summary = `${action.summary}. ${note}`;
    action.preview = { ...action.preview, body: `${note}\n${action.preview.body ?? ""}` };
  }
  ctx.emitEvent(sessionId, runId, "tool.requested", {
    toolCallId: call.id,
    name: call.name,
    arguments: call.arguments,
    action,
  });
  const held = holdRepeat(state.resume, call.name, call.arguments, toolCtx.workspace.path);
  if (held) {
    ctx.emitEvent(sessionId, runId, "tool.finished", { toolCallId: call.id, name: call.name, ok: false, denied: true, code: "already_done", reason: held, durationMs: 0 });
    return failMessage(held);
  }
  const currentCtx = { ...context.policyArgs, grants: ctx.store.listGrants(), outside };
  let verdict = evaluateAction(action, currentCtx);
  // Access settings and grants cover names the model picked. One that Faraday picked is always asked about.
  if (chosen && verdict.verdict === "allow") verdict = { verdict: "ask", code: "chosen_name", reason: "Faraday chose this file name because the model sent none." };
  let allowed = verdict.verdict === "allow";
  if (verdict.verdict === "deny") {
    ctx.emitEvent(sessionId, runId, "tool.finished", {
      toolCallId: call.id,
      name: call.name,
      ok: false,
      denied: true,
      code: verdict.code,
      reason: verdict.reason,
      alternative: verdict.alternative,
      durationMs: 0,
    });
    ctx.audit("tool.denied", `${call.name}: ${verdict.reason}`, { sessionId, runId, data: { code: verdict.code } });
    return failMessage(`DENIED (${verdict.code}): ${verdict.reason}${verdict.alternative ? ` ${verdict.alternative}` : ""}`);
  }
  if (verdict.verdict === "ask") {
    const approved = await ctx.proposeApproval(action, verdict, sessionId, runId, state.approvalHandler);
    if (!approved) {
      // cancelRun records the stop before it denies the waiting approval, so a stop shows up here as a cancel, not an owner denial.
      const cancelled = ctx.cancelledRuns.has(runId);
      if (chosen) state.guard.missingPath.declined = true;
      const reason = cancelled ? "The run was cancelled before this action was approved." : "The owner did not approve this action.";
      ctx.emitEvent(sessionId, runId, "tool.finished", {
        toolCallId: call.id,
        name: call.name,
        ok: false,
        denied: true,
        code: "not_approved",
        reason,
        durationMs: 0,
      });
      const notApproved = cancelled ? "The run was cancelled before this action was approved" : "The owner did not approve this action";
      return failMessage(`NOT APPROVED: ${notApproved} (${action.tool}). Do not retry the same action; explain what you need or choose another way.`);
    }
    allowed = true;
    place?.approve();
    tool.approved?.(call.arguments, toolCtx);
  }
  if (!allowed) return failMessage(`NOT ALLOWED: ${action.tool}.`);

  const started = Date.now();
  // Said before the plugin runs, so that the chat stays here even if the run stops halfway.
  if (tool.plugin && !tool.plugin.public && !isPersonalChat(ctx.store, sessionId)) {
    ctx.emitEvent(sessionId, runId, "note", { kind: "personal", text: `Faraday used the plugin ${tool.plugin.label}. From here on this chat stays with the models on your computer.` });
  }
  ctx.emitEvent(sessionId, runId, "tool.started", { toolCallId: call.id, name: call.name, arguments: call.arguments, ...(tool.plugin?.public ? { publicPlugin: true } : {}) });
  let result: ToolResult;
  try {
    result = await tool.run(call.arguments, chosen ? { ...toolCtx, createOnly: true } : toolCtx);
    if (chosen && result.ok) {
      state.guard.missingPath.streak = 0;
      result.output = `You sent no path, so Faraday named the file ${chosen}. Use that path from now on.\n${result.output}`;
    }
  } catch (error) {
    result = { ok: false, output: `Error: ${error instanceof Error ? error.message : String(error)}` };
  }
  const durationMs = Date.now() - started;
  // A successful change to the workspace makes earlier search results stale.
  if (result.ok && (call.name === "fs_write" || call.name === "fs_patch" || call.name === "fs_edit_lines" || call.name === "run_command")) toolCtx.searchMemo?.clear();
  // fs_edit_lines runs its own check and reports it as the third output line; a pass needs no re-check.
  const editCheckPassed = call.name === "fs_edit_lines" && result.output.split("\n")[2] === "Check passed.";
  if (result.ok && (call.name === "fs_write" || call.name === "fs_patch" || (call.name === "fs_edit_lines" && !editCheckPassed)) && worthChecking(toolCtx.workspace.path, String(chosen ?? call.arguments.path ?? ""))) state.guard.unverifiedEdit = true;
  if (call.name === "run_check" || call.name === "run_command") {
    state.guard.unverifiedEdit = false;
    state.guard.lastCheck = result.output.slice(0, 300);
  }
  if (result.checkpoint) {
    observeEdit(state.guard.progress, result.checkpoint.path, result.checkpoint.before ?? "", result.checkpoint.after ?? "");
    ctx.store.addCheckpoint({
      id: newId("ckpt"),
      runId,
      sessionId,
      workspaceId: toolCtx.workspace.id,
      path: result.checkpoint.path,
      existed: result.checkpoint.existed,
      before: result.checkpoint.before,
      after: result.checkpoint.after,
      createdAt: nowUnix(),
    });
  }
  if (result.final) state.endWith = result.final;
  if (result.artifact) {
    addArtifact(ctx, sessionId, runId, result.artifact.kind, result.artifact.title, result.artifact.body);
  }
  if (result.check) {
    const check = {
      id: newId("chk"),
      runId,
      sessionId,
      name: result.check.name,
      command: result.check.command,
      passed: result.check.passed,
      output: clampText(result.output, 8000),
      durationMs: result.check.durationMs,
      createdAt: nowUnix(),
    };
    ctx.store.addCheck(check);
    ctx.emitEvent(sessionId, runId, "check.finished", { ...check });
  }
  ctx.store.addMetric({
    id: newId("met"),
    at: nowUnix(),
    kind: "tool_call",
    name: call.name,
    tokensIn: 0,
    tokensOut: 0,
    costUsd: 0,
    durationMs,
    meta: { runId, sessionId, ok: result.ok },
  });
  if (action.kind !== "read") {
    ctx.audit("tool.ran", `${call.name} ${result.ok ? "succeeded" : "failed"}`, { sessionId, runId, data: { durationMs } });
  }
  ctx.emitEvent(sessionId, runId, "tool.finished", {
    toolCallId: call.id,
    name: call.name,
    ok: result.ok,
    output: clampText(result.output, 12_000),
    durationMs,
  });
  const showsTests = call.name === "run_check" || call.name === "run_command" || call.name === "fs_edit_lines";
  const advice = showsTests ? observeCheck(state.guard.progress, call, result.output) : null;
  if (advice) ctx.emitEvent(sessionId, runId, "note", { kind: "advice", text: advice });
  if (result.ok) observeLook(state.guard.progress, call);
  return failMessage(`${result.ok ? "" : "TOOL FAILED: "}${result.output}${advice ? `\n\n${advice}` : ""}`);
}

export function addArtifact(ctx: ToolCallsContext, sessionId: string, runId: string | undefined, kind: Artifact["kind"], title: string, body: string): Artifact {
  const artifact: Artifact = {
    id: newId("art"),
    sessionId,
    runId,
    kind,
    title,
    body,
    createdAt: nowUnix(),
  };
  ctx.store.addArtifact(artifact);
  ctx.emitEvent(sessionId, runId, "artifact.created", { artifact });
  return artifact;
}

export function createToolCallsApi(ctx: ToolCallsContext) {
  return {
    handleToolCall: bindCtx(ctx, handleToolCall),
    addArtifact: bindCtx(ctx, addArtifact),
    toolContext: bindCtx(ctx, toolContext),
  };
}
