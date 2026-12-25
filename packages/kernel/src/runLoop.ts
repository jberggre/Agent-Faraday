// Run loop: the model and tool steps of one run, from route resolution to the final turn record.
// Reached through service.runLoop. Every read of config, store and run state goes through the context
// at the moment of use, so settings changed while a run is in flight are seen by that run.

import { afterNudge, promisesStep } from "./narration.ts";
import { KEEPS_AFTER_CHAT, relatedFacts } from "./remember.ts";
import { readPictureSettings } from "./pictureComfy.ts";
import { falsePictureClaim, NO_PICTURE_LINE } from "./pictureClaims.ts";
import { BROWSER_TOOL_NAMES } from "./webBrowser/tools.ts";
import { readBrowserSettings } from "./webBrowser/settings.ts";
import { probeSandbox } from "@faraday/sys";
import type { Action, AgentRole, ApprovalDecision, KnowledgeDoc, PolicyVerdict, RunMode } from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import { checkOutbound, policyOf, redactModelMessages } from "./fenceFloor.ts";
import { takeGpuTurn } from "./gpuTurns.ts";
import { createGuard, observeToolCall } from "./loopGuard.ts";
import { createRepeatBreaker } from "./repeatBreaker.ts";
import { AFTER_DECISION, DECISION_AGAIN, DECISION_MAX_TOKENS, REPEAT_REASON, beginDecision, readDecision, repeatError, stuckError, stuckOn, stuckReason } from "./backAndForth.ts";
import type { RunGuard } from "./loopGuard.ts";
import { capToolResult, compileContext, estimateTokens, messagesTokens, modelWindowFor, stubOlderToolResults, trimToBudget } from "./context.ts";
import { ModelUnavailableError, NO_MODEL_MESSAGE, mainLocalAdapter } from "./models.ts";
import type { ModelAdapter, ModelGateway, ModelMessage, ModelResponse, ModelToolSpec } from "./models.ts";
import { agentsForJob, defaultAgents } from "./config.ts";
import type { ConfigStore } from "./config.ts";
import type { ToolDefinition } from "./tools.ts";
import type { McpManager } from "./mcpManager.ts";
import type { Store } from "./store.ts";
import { skillApplies } from "./skills.ts";
import type { createSkillsApi } from "./skills.ts";
import type { createToolCallsApi } from "./toolCalls.ts";
import type { createRunControlApi } from "./runControl.ts";
import type { FaradayService } from "./service.ts";
import { createPace, createReadLog, endCall, readResult, startCall, trimLimits, waitText } from "./runPace.ts";
import { BAD_CALL_NOTE, BAD_CALL_RETRIES, BAD_CALL_SHOWN, badCallFailure, isBadToolCall } from "./badToolCall.ts";
import { LOST_STEPS_MAX, lostStep, lostToThinking, ranOutOfTime } from "./thinking.ts";
import { NOTES_MAX_TOKENS, answerRepeat, applyNotes, askNotes, createGivenLog, createRunNotes, planNotes } from "./runNotes.ts";
import { READ_ONLY_TOOLS, bindCtx, stableJson } from "./serviceTypes.ts";
import type { TurnResult } from "./serviceTypes.ts";
import { planResume, stepsOf } from "./runResume.ts";
import { assertMaySend, isLocalModel } from "./reach.ts";
import { attachedContext, summarizedAway } from "./attachedContext.ts";
import { ownRulesForRun, projectRulesBlock, projectRulesForRun } from "./projectRules.ts";
import { join } from "node:path";
import { isPersonalChat, staysLocal } from "./reachRun.ts";
import { helperUnavailableNote } from "./helperAsk.ts";
import type { ResumePlan } from "./runResume.ts";
import { REPLY_MAX_TOKENS, WARN_STEPS, readReport, reportRequest, stepLimitError, stepsLeftNote, unfinishedReport } from "./stepLimit.ts";
import type { StepReport } from "./stepLimit.ts";

/** Room to carry out a decision and report. With fewer steps left, asking for one gains nothing. */
const DECIDE_STEPS = 4;
/** Time that must be left for Faraday to repeat the run's check before the report, and how much of its output is shown. */
const LAST_CHECK_MS = 90_000;
const LAST_CHECK_CHARS = 2000;

export interface RunLoopContext {
  readonly store: Store;
  readonly config: ConfigStore;
  readonly gateway: ModelGateway;
  readonly tools: Map<string, ToolDefinition>;
  readonly mcp: McpManager;
  /** Read live from the class: the set is cleared and filled while runs stop. */
  readonly cancelledRuns: Set<string>;
  /** Read live from the class: the map is filled while runs wait on the owner. */
  readonly ownerWaitMs: Map<string, number>;
  /** Read live from the class: entries are added and removed as runs start and stop. */
  readonly runCancellations: Map<string, { promise: Promise<never>; reject: (error: Error) => void; controller: AbortController }>;
  /** Set by close(), so it is read through getter and setter. */
  stopped: boolean;
  /** Live read of the skills namespace, which is built after this context. */
  readonly skills: ReturnType<typeof createSkillsApi>;
  /** Live read of the tool calls namespace, which is built after this context. */
  readonly toolCalls: ReturnType<typeof createToolCallsApi>;
  /** Live read of the run control namespace, which is built after this context. */
  readonly runControl: ReturnType<typeof createRunControlApi>;
  /** Stays on the class. Passed as a closure so the event sequence and audit log are unchanged. */
  audit: FaradayService["audit"];
  emitEvent: FaradayService["emitEvent"];
  /** Stays on the class. Passed as closures so the spend and knowledge reads are unchanged. */
  sumSpendSince: (sinceSeconds: number) => number;
  relevantKnowledge: (prompt: string) => KnowledgeDoc[];
}

// The window the run budgets against: the local model's own, or a generous 100k for hosted models.
export function contextWindowOf(ctx: RunLoopContext, adapter: ModelAdapter): number {
  return adapter.contextWindow ?? (adapter.kind === "local" ? ctx.config.config.models.localContextWindow : 100_000);
}

export function pickAgentForMode(ctx: RunLoopContext, mode: RunMode): AgentRole {
  const agents = ctx.config.agents.length > 0 ? ctx.config.agents : defaultAgents();
  const job = mode === "plan" ? "plan" : mode === "review" ? "review" : mode === "ask" ? "quick answer" : "build";
  return agentsForJob(agents, job)[0] ?? agents[0];
}

// The run's last model-call metric carries how often the build guards fired.
export function recordRunGuards(ctx: RunLoopContext, state: { runId: string; lastModelMetricId?: string; guard: RunGuard }): void {
  if (!state.lastModelMetricId) return;
  ctx.store.mergeMetricMeta(state.lastModelMetricId, {
    runId: state.runId,
    explorationNudges: state.guard.explorationNudges,
    verifyNudges: state.guard.verifyNudges,
    contextTrims: state.guard.contextTrims,
  });
}

export async function executeRun(ctx: RunLoopContext, runId: string, options: { autonomous?: boolean; model?: string; allowDemo?: boolean; approve?: (action: Action, verdict: PolicyVerdict) => Promise<ApprovalDecision> }, requestedSkills: string[] = []): Promise<TurnResult> {
  const run = ctx.store.getRun(runId);
  if (!run) throw new Error("Run not found.");
  const sessionId = run.sessionId;
  const workspace = ctx.store.getWorkspace(run.workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const state = {
    run,
    workspace,
    sessionId,
    runId,
    access: run.access,
    mode: run.mode,
    route: run.route,
    prompt: run.prompt,
    skills: requestedSkills,
    privateMode: run.route === "private" || workspace.private,
    autonomous: Boolean(options.autonomous),
    approvalHandler: options.approve,
    finalText: "",
    halted: false,
    /** Set by a tool whose failure is for the owner: the run ends with this line. */
    endWith: undefined as string | undefined,
    runSpend: 0,
    tokensIn: 0,
    tokensOut: 0,
    ttftMs: undefined as number | undefined,
    fenceApproved: false,
    stepCount: 0,
    guard: createGuard(),
    lastModelMetricId: undefined as string | undefined,
    resume: null as ResumePlan | null,
  };

  try {
    if (state.privateMode && state.route !== "private") state.route = "private";
    let resolved = await ctx.gateway.resolve(state.route, state.privateMode, options.model);
    // A chat with something private in its history stays on this computer, whatever route was picked.
    if (!isLocalModel(resolved.adapter) && staysLocal(ctx.store, sessionId)) {
      resolved = await ctx.gateway.resolve("private", true);
      if (!isLocalModel(resolved.adapter)) throw new Error(`This chat has seen your own files or was used on "This computer only", so it only uses models on this computer, and ${resolved.adapter.model} runs online. Pick a local model, or start a new chat.`);
    }
    if (ctx.gateway.isUnaskedDemo(resolved, options.allowDemo)) {
      const main = mainLocalAdapter(ctx.config.config.models);
      if (state.privateMode && !isLocalModel(main)) throw new Error(`Not sent: ${main.model} does not run on this computer, and this chat may only use a model that does. Pick one in Settings.`);
      throw new Error(NO_MODEL_MESSAGE);
    }
    let adapter: ModelAdapter = resolved.adapter;
    const explanation = resolved.explanation;
    ctx.store.updateRun(runId, { model: adapter.model });
    ctx.emitEvent(sessionId, runId, "note", {
      kind: "route",
      model: explanation.chosen,
      modelKind: explanation.kind,
      route: explanation.route,
      reason: explanation.reason,
      private: explanation.private,
    });

    const agent = pickAgentForMode(ctx, state.mode);
    const activeSkills = ctx.store.listSkills().filter((skill) => {
      if (skill.status !== "active" || skill.enabled === false) return false;
      const explicit = state.skills.includes(skill.name);
      if (!explicit && (!skill.autoLoad || !ctx.config.config.harness.skillAutoLoad)) return false;
      return skillApplies(skill, state.mode, agent.id, workspace.id);
    });
    // Library documents and remembered facts ride in the instructions, which the check on each request does not read.
    const mayGo = (text: string): boolean => isLocalModel(adapter) || !checkOutbound(policyOf(ctx.config.config.privacy), { text }).blocked;
    const found = ctx.relevantKnowledge(state.prompt);
    const knowledgeDocs = found.filter((doc) => mayGo(`${doc.title}\n${doc.body}`));
    if (knowledgeDocs.length < found.length) ctx.emitEvent(sessionId, runId, "note", { kind: "fence", text: `Privacy checks left ${found.length - knowledgeDocs.length} Library document(s) out, because ${adapter.model} runs online.` });
    // Running MCP tools join the list only when at least one server runs, so default runs are unchanged. Private sessions never get them.
    let mcpToolNames = state.privateMode ? [] : ctx.mcp.runningToolNames();
    // A model that runs online is offered public plugins only.
    if (!isLocalModel(adapter)) {
      const open = mcpToolNames.filter((name) => ctx.tools.get(name)?.plugin?.public === true);
      if (open.length < mcpToolNames.length) ctx.emitEvent(sessionId, runId, "note", { kind: "fallback", reason: "private-plugins", text: `Private plugins were left out, because ${adapter.model} runs online. A local model can use them.` });
      mcpToolNames = open;
    }
    // Picture making is offered once it is set up. Read once, so the list stays the same for the whole run.
    const pictureNames = (state.mode === "build" || state.mode === "ask") && readPictureSettings(ctx.config.configDir).enabled ? ["make_picture"] : [];
    // The browser's tools are offered only while the owner has it switched on, and never to a private session.
    const browserNames = !state.privateMode && readBrowserSettings(ctx.config.dataDir).enabled ? BROWSER_TOOL_NAMES : [];
    const requestedTools = [...agent.tools.filter((name) => ctx.tools.has(name)), ...mcpToolNames, ...browserNames, ...pictureNames];
    const allowedTools = new Set(requestedTools.filter((name) => !(state.privateMode && name === "delegate")));
    const toolSpecs = [...allowedTools]
      .map((name) => ctx.tools.get(name))
      .filter((tool): tool is ToolDefinition => Boolean(tool))
      .map((tool) => ({ name: tool.name, description: tool.description, parameters: tool.parameters }));

    const priorEvents = ctx.store.listEvents(sessionId).filter((ev) => ev.runId !== runId);
    const modelRoom = resolved.modelWindow ?? (adapter.kind === "local" ? ctx.config.config.models.localContextWindow : modelWindowFor(adapter.model));
    const attached = await attachedContext(ctx.config.dataDir, adapter, modelRoom, priorEvents, ctx.store.listEvents(sessionId).filter((ev) => ev.runId === runId));
    const history = attached.history;
    const memories = ctx.store.listFacts(2000).filter((fact) => isLocalModel(adapter) || (fact.privacy !== "private" && mayGo(fact.text)));
    // An earlier attempt at this work that stopped early: tell the model what is already done.
    state.resume = planResume(ctx.store, ctx.tools, run, { workspacePath: workspace.path, autonomous: state.autonomous, hosted: !isLocalModel(adapter) });
    // What an earlier attempt in a private chat got back now sits in this chat too.
    if (state.resume?.personal && !isPersonalChat(ctx.store, sessionId)) {
      ctx.emitEvent(sessionId, runId, "note", { kind: "personal", text: "This carries on from a chat that stays on this computer, so this one does too." });
    }
    if (state.resume) {
      const kept = state.resume.held.size;
      const repeat = kept === 0 ? "" : kept === 1 ? " It won't repeat 1 earlier step unless it needs to." : ` It won't repeat ${kept} earlier steps unless it needs to.`;
      ctx.emitEvent(sessionId, runId, "note", { kind: "resume", text: `Picking up where an earlier attempt stopped.${repeat}`, fromRunIds: state.resume.fromRunIds });
    }
    // The project's own AGENTS.md or CLAUDE.md: the owner says yes once per text (see projectRules.ts).
    const rulesInput = {
      workspacePath: workspace.path,
      decisionsPath: join(ctx.config.dataDir, "project-rules.json"),
      // A scheduled job has nobody to answer, so it does not stop to ask: an unapproved file is left out.
      ask: state.autonomous ? async () => "" : (question: string, options: string[]) => ctx.runControl.untimedOwnerWait(runId, () => ctx.runControl.askOwner(sessionId, runId, question, options)),
    };
    const projectNotes: string[] = [];
    for (const forRun of [projectRulesForRun, ownRulesForRun]) {
      const rules = await forRun(rulesInput);
      if (rules.note) ctx.emitEvent(sessionId, runId, "note", { kind: "project-rules", status: rules.status, text: rules.note });
      if (rules.status === "used" && rules.rules) projectNotes.push(projectRulesBlock(rules.rules));
    }
    const noHelper = state.privateMode || isPersonalChat(ctx.store, sessionId) ? helperUnavailableNote(state.prompt) : null;
    const compiled = compileContext({
      workspace,
      projectNotes: projectNotes.join("\n\n") || undefined,
      agent,
      mode: state.mode,
      tools: toolSpecs,
      memories: memories.slice(0, 8),
      skills: activeSkills,
      knowledge: knowledgeDocs,
      history,
      prompt: attached.around([state.prompt, relatedFacts(memories.slice(8), state.prompt), state.resume?.note, noHelper].filter(Boolean).join("\n\n")),
      images: attached.images,
      modelWindow: modelRoom,
      compactionThreshold: ctx.config.config.harness.compactionThreshold,
    });
    ctx.emitEvent(sessionId, runId, "note", {
      kind: "context",
      prefixHash: compiled.prefixHash,
      estimatedTokens: compiled.estimatedTokens,
      budgetTokens: compiled.budgetTokens,
      compacted: compiled.compacted,
      notes: compiled.notes,
      segments: compiled.segmentSizes,
      skills: activeSkills.map((skill) => skill.name),
      knowledge: knowledgeDocs.map((doc) => doc.title),
    });
    const fileLines = [...attached.report, ...summarizedAway(attached.history, compiled.messages)];
    if (fileLines.length > 0) ctx.emitEvent(sessionId, runId, "note", { kind: "attachments", text: fileLines.join("\n") });
    ctx.emitEvent(sessionId, runId, "plan.updated", {
      items:
        state.mode === "plan"
          ? ["Read the workspace", "Write a plan", "Wait for the owner before changing anything"]
          : state.mode === "review"
            ? ["Read the change", "Report concrete risks", "Make no edits"]
            : ["Understand the request", "Read before writing", "Make the smallest change", "Run a check and show the result"],
    });

    const messages: ModelMessage[] = [...compiled.messages];
    // The run's own prompt is the last message compiled; trimming never drops it.
    const promptIndex = messages.length - 1;
    const toolContext = ctx.toolCalls.toolContext(workspace, sessionId, runId, state.privateMode, () => adapter);
    ctx.store.updateRun(runId, { status: "acting" });
    let pendingDelta = "";
    let deltaTimer: NodeJS.Timeout | null = null;
    const flushDeltas = (): void => {
      if (deltaTimer) {
        clearTimeout(deltaTimer);
        deltaTimer = null;
      }
      if (!pendingDelta) return;
      const text = pendingDelta;
      pendingDelta = "";
      ctx.emitEvent(sessionId, runId, "assistant.delta", { text, model: adapter.model, kind: adapter.kind, step: state.stepCount });
    };
    const onDelta = (delta: string): void => {
      // Text that arrives after Stop belongs to a reply nobody will use.
      if (ctx.cancelledRuns.has(runId)) return;
      pendingDelta += delta;
      if (pendingDelta.length > 500) {
        flushDeltas();
        return;
      }
      if (!deltaTimer) deltaTimer = setTimeout(flushDeltas, 80);
    };

    const harness = ctx.config.config.harness;
    const stepLimit = Math.max(1, Math.min(60, harness.maxSteps));
    const deadline = Date.now() + harness.turnTimeoutMs;
    const remainingMs = (): number => deadline + (ctx.ownerWaitMs.get(runId) ?? 0) - Date.now();
    const timeoutMessage = `Turn timeout reached (${harness.turnTimeoutMs} ms). Finished steps are recorded. Send the same request again, or say continue, and Faraday picks up from there.`;
    let report: StepReport | null = null;
    const pace = createPace();
    let engine = "";
    const reads = createReadLog();
    const notes = createRunNotes();
    const given = createGivenLog();
    let bareReport = false;
    let truncatedInRow = 0;
    let nudged = false;
    // What the model had answered when it was nudged, and how far the run had got.
    type Held = { asked: "step" | "check"; text: string; events: number };
    let held = null as Held | null;
    const answerNow = (later: string): string => {
      if (!held) return later;
      const ran = ctx.store.listEvents(sessionId).slice(held.events).filter((event) => event.type === "tool.finished").map((event) => ({ name: String(event.data.name), ok: event.data.ok === true, output: String(event.data.output ?? event.data.reason ?? "") }));
      return afterNudge(held.asked, held.text, later, ran);
    };
    let lostSteps = 0;
    /** What the model has to decide on in its next reply. */
    let deciding: string[] | null = null;
    /** Why the run ends with a report before its steps are used up. */
    let early: { reason: string; error: string } | null = null;
    let mayThink = true;
    let repeat = { signature: "", count: 0 };
    const repeatBreaker = createRepeatBreaker();
    const guard = state.guard;
    /** One request to the model, with everything that goes with it: the graphics card, stopping, time, cost and metrics. */
    const callModel = async (outgoing: ModelMessage[], tools: ModelToolSpec[], estimate: number, forNotes = false, think = true, maxTokens?: number, badCalls = 0): Promise<ModelResponse> => {
      assertMaySend(adapter, outgoing);
      await takeGpuTurn(ctx, { sessionId, runId, adapter, signal: ctx.runControl.runCancellation(runId).controller.signal });
      const thinks = think && !forNotes && adapter.thinkFor?.includes(state.mode) === true;
      let wait = { tokens: 0 } as ReturnType<typeof startCall>;
      const startReading = (): void => {
        // Another engine has read nothing of this yet.
        if (engine !== adapter.model) pace.sent = [];
        engine = adapter.model;
        wait = startCall(pace, adapter.model, outgoing, JSON.stringify(tools));
        if (adapter.kind === "local") ctx.emitEvent(sessionId, runId, "note", { kind: "model", text: `${forNotes ? "Writing down what it learned, to make room. " : ""}${waitText(wait)}${thinks ? " It thinks before it answers, so nothing shows for a while." : ""}`, ...(forNotes ? { notes: true } : {}), ...wait });
      };
      startReading();
      const callStarted = Date.now();
      let response: ModelResponse;
      try {
        response = await Promise.race([
          adapter.chat(
            {
              // With privacy checks off, key values never leave in a hosted request. Local models see the full text.
              messages: !isLocalModel(adapter) && !ctx.config.config.privacy.checks ? redactModelMessages(outgoing) : outgoing,
              tools,
              workspace,
              mode: state.mode,
              privateMode: state.privateMode,
              timeoutMs: Math.max(1000, Math.min(
                adapter.kind === "hosted" ? ctx.config.config.models.hostedTimeoutMs : ctx.config.config.models.localTimeoutMs,
                remainingMs(),
              )),
              ...(forNotes ? { maxTokens: NOTES_MAX_TOKENS } : maxTokens ? { maxTokens } : {}),
              // Notes are short on purpose, and thinking would count toward their limit.
              ...(forNotes || !think ? { think: false } : {}),
              onSwitch: async (text) => {
                ctx.emitEvent(sessionId, runId, "note", { kind: "fallback", reason: "engine", text });
                await takeGpuTurn(ctx, { sessionId, runId, adapter, signal: ctx.runControl.runCancellation(runId).controller.signal });
                startReading();
              },
              signal: ctx.runControl.runCancellation(runId).controller.signal,
            },
            // Notes are for the model itself, not a reply to the owner.
            forNotes ? () => undefined : onDelta,
          ),
          ctx.runControl.runCancellation(runId).promise,
        ]);
      } catch (error) {
        flushDeltas();
        const detail = error instanceof Error ? error.message : String(error);
        // The model call is cut off when the run's own time is up. That is the time limit, not a broken model.
        if (!ctx.cancelledRuns.has(runId) && remainingMs() <= 50) throw new Error(timeoutMessage);
        // Thinking that outlasts the time for one reply is a lost step, and the same question is asked again without it.
        if (thinks && !ctx.cancelledRuns.has(runId) && ranOutOfTime(error)) return lostStep(adapter);
        if (!ctx.cancelledRuns.has(runId) && isBadToolCall(detail)) {
          if (badCalls >= BAD_CALL_RETRIES) throw new Error(badCallFailure(adapter.model));
          ctx.emitEvent(sessionId, runId, "note", { kind: "retry", text: BAD_CALL_SHOWN });
          // The note goes at the end of this one request only, so the engine has nothing to read again.
          const asked = badCalls === 0 ? [...outgoing, { role: "user" as const, content: BAD_CALL_NOTE }] : outgoing;
          return callModel(asked, tools, estimate, forNotes, think, maxTokens, badCalls + 1);
        }
        if (error instanceof ModelUnavailableError && adapter.id !== "demo") {
          throw new Error(`The model ${adapter.model} stopped working partway through: ${detail}. No other model was switched in. Check that the model is still installed and Ollama is running, then press Try again.`);
        }
        throw error;
      }
      flushDeltas();
      if (ctx.cancelledRuns.has(runId)) throw new Error("Run cancelled.");
      if (remainingMs() <= 0) throw new Error(timeoutMessage);
      const callDuration = Date.now() - callStarted;
      state.runSpend += response.costUsd;
      state.tokensIn += response.tokensIn;
      state.tokensOut += response.tokensOut;
      if (response.ttftMs !== undefined && state.ttftMs === undefined) state.ttftMs = response.ttftMs;
      const modelMetricId = newId("met");
      state.lastModelMetricId = modelMetricId;
      ctx.store.addMetric({
        id: modelMetricId,
        at: nowUnix(),
        kind: "model_call",
        name: response.model,
        tokensIn: response.tokensIn,
        tokensOut: response.tokensOut,
        costUsd: response.costUsd,
        durationMs: callDuration,
        meta: { runId, sessionId, route: state.route, ttftMs: response.ttftMs, newTokens: wait.tokens, readMs: response.readMs, writeMs: response.writeMs, ...(forNotes ? { notes: true } : {}), ...(response.thought ? { thinking: true } : {}) },
      });
      endCall(pace, adapter.model, response, estimate, wait.tokens);
      return response;
    };
    for (let step = 0; step < stepLimit && !state.halted; step++) {
      state.stepCount = step + 1;
      if (ctx.stopped) throw new Error("The daemon is shutting down.");
      if (ctx.cancelledRuns.has(runId)) throw new Error("Run cancelled.");
      if (remainingMs() <= 0) throw new Error(timeoutMessage);
      const sandbox = await probeSandbox();
      const policyCtx = {
        workspace,
        sessionId,
        runId,
        mode: state.mode,
        access: state.access,
        privateMode: state.privateMode,
        sandboxProven: sandbox.proven,
        autonomous: state.autonomous,
        grants: ctx.store.listGrants(),
      };

      // The last step is kept for a report. A single-step run has no room for one.
      const reporting = step > 0 && (step === stepLimit - 1 || early !== null);
      if (reporting && !bareReport) {
        // The last change may be the one that solved it. Without a step left to test it, Faraday repeats the run's own check.
        const last = guard.progress.check;
        let check: string | undefined;
        if (state.mode === "build" && guard.unverifiedEdit && last && remainingMs() > LAST_CHECK_MS) {
          const result = await ctx.toolCalls.handleToolCall({ id: newId("call"), name: last.name, arguments: last.arguments }, { policyCtx, policyArgs: { workspace, sessionId, runId, mode: state.mode, access: state.access, privateMode: state.privateMode, sandboxProven: sandbox.proven, autonomous: state.autonomous } }, toolContext, allowedTools, state);
          if (!guard.unverifiedEdit) check = capToolResult(result.content, LAST_CHECK_CHARS);
        }
        messages.push({ role: "user", content: reportRequest(stepLimit, { early: early?.reason, check }) });
      }
      assertMaySend(adapter, messages);
      // Cloud Fence: a model that is not on this computer, hosted or "local", carries content away from it.
      if (!isLocalModel(adapter)) {
        const outgoing = messages
          .filter((m) => m.role === "user" || m.role === "tool" || m.role === "assistant")
          .map((m) => m.content)
          .join("\n");
        const fence = checkOutbound(policyOf(ctx.config.config.privacy), { text: outgoing, privateProject: workspace.private });
        if (fence.blocked && !state.fenceApproved) {
          const receiptId = newId("fence");
          ctx.store.addFenceReceipt(receiptId, `model:${adapter.model}`, fence.findings, fence.reason);
          const action: Action = {
            kind: "network",
            tool: "cloud_fence",
            summary: `Send workspace content to hosted model ${adapter.model}`,
            preview: {
              kind: "text",
              body: `Destination: ${adapter.model}\nPrivacy checks: ${fence.reason}\nFindings:\n${fence.findings.map((f) => `- ${f.rule} (${f.kind}): ${f.sample}`).join("\n")}\n\nData would leave this machine.`,
            },
            effects: { hosts: [adapter.model] },
            dataClasses: fence.findings.map((f) => f.rule),
            reversible: false,
            risk: "high",
            ownerAct: false,
            args: { receiptId },
          };
          const policyVerdict: PolicyVerdict = {
            verdict: "ask",
            code: "cloud_fence",
            reason: fence.reason,
            alternative: "Use the Private route to keep the work local.",
          };
          const approved = state.autonomous
            ? false
            : await ctx.runControl.proposeApproval(action, policyVerdict, sessionId, runId, state.approvalHandler);
          if (!approved) {
            throw new Error(`Privacy checks blocked sending content to ${adapter.model}: ${fence.reason} (record ${receiptId})`);
          }
          state.fenceApproved = true;
          ctx.emitEvent(sessionId, runId, "note", { kind: "fence", text: `Owner approved sending data to ${adapter.model}. Receipt ${receiptId}.`, receiptId });
        }
      }
      if (adapter.kind === "hosted") {
        const monthStart = Math.floor(new Date(new Date().getFullYear(), new Date().getMonth(), 1).getTime() / 1000);
        const monthlySpend = ctx.sumSpendSince(monthStart);
        if (monthlySpend >= ctx.config.config.spend.monthlyCapUsd) {
          throw new Error(`Monthly hosted spend cap reached ($${monthlySpend.toFixed(2)} of $${ctx.config.config.spend.monthlyCapUsd.toFixed(2)}).`);
        }
        if (state.runSpend >= ctx.config.config.spend.perRunCapUsd) {
          throw new Error(`Per-run spend cap reached ($${state.runSpend.toFixed(2)} of $${ctx.config.config.spend.perRunCapUsd.toFixed(2)}).`);
        }
      }

      // Keep the request inside 75% of the window: shorten old tool outputs, then drop whole old steps.
      const window = contextWindowOf(ctx, adapter);
      // The tools stay on the last step too: they sit at the start of the request, so leaving them out means reading it all again.
      const tools = bareReport && adapter.kind !== "hosted" ? [] : toolSpecs;
      const specTokens = estimateTokens(JSON.stringify(tools));
      const limits = trimLimits(window, adapter.model, pace);
      // Before anything goes, a local model writes down what it learned from it.
      if (adapter.kind === "local" && !bareReport && specTokens + messagesTokens(messages) > limits.budget) {
        const plan = planNotes(messages, promptIndex, { window, target: limits.target, reserved: specTokens, keep: reads.keep });
        if (plan) {
          const written = await askNotes(notes, messages, plan, (list, withTools) => callModel(list, withTools ? tools : [], (withTools ? specTokens : 0) + messagesTokens(list), true));
          messages.splice(0, messages.length, ...applyNotes(notes, messages, plan, written, { window, lastCheck: guard.lastCheck }));
          guard.contextTrims++;
          ctx.emitEvent(sessionId, runId, "note", { kind: "trim", text: `Trimmed ${plan.drop.size} old messages to keep the context small, and kept notes on them.`, trimCount: plan.drop.size });
          ctx.emitEvent(sessionId, runId, "note", { kind: "notes", ...notes.blocks.at(-1), files: [...plan.files.keys()], written: written !== null });
        }
      }
      const trimmed = trimToBudget(messages, limits.budget, specTokens, { targetTokens: limits.target, keep: reads.keep, anchorIndex: promptIndex, lastCheck: guard.lastCheck });
      if (trimmed.stubbed > 0 || trimmed.noted) {
        messages.splice(0, messages.length, ...trimmed.messages);
        guard.contextTrims++;
        const trimCount = trimmed.stubbed + trimmed.droppedToolResults;
        ctx.emitEvent(sessionId, runId, "note", { kind: "trim", text: `Trimmed ${trimCount} old tool outputs to keep the context small.`, trimCount });
      }
      // What this request is estimated to hold. Ollama's own count can be low when it reuses a cached prefix.
      const requestEstimate = specTokens + messagesTokens(messages);

      if (deciding) {
        const problems = deciding;
        deciding = null;
        let reply = await callModel(messages, tools, requestEstimate, false, false, DECISION_MAX_TOKENS);
        let decision = readDecision(guard.progress, problems, reply);
        if (!decision) {
          messages.push({ role: "assistant", content: reply.text || "(a tool call)" }, { role: "user", content: DECISION_AGAIN });
          reply = await callModel(messages, tools, specTokens + messagesTokens(messages), false, false, DECISION_MAX_TOKENS);
          decision = readDecision(guard.progress, problems, reply);
        }
        messages.push({ role: "assistant", content: decision ?? "(no decision)", keep: true }, { role: "user", content: AFTER_DECISION, keep: true });
        continue;
      }

      let response = await callModel(messages, tools, requestEstimate, false, mayThink && lostSteps < LOST_STEPS_MAX, adapter.kind === "local" && truncatedInRow === 0 ? REPLY_MAX_TOKENS : undefined);
      mayThink = true;
      if (lostToThinking(response)) {
        lostSteps++;
        ctx.emitEvent(sessionId, runId, "note", { kind: "retry", text: `The model spent its whole turn thinking and gave no answer. Asking the same again without thinking${lostSteps >= LOST_STEPS_MAX ? ", also for the rest of this task" : ""}.` });
        response = await callModel(messages, tools, requestEstimate, false, false);
      }

      if (reporting) {
        report = readReport(response.text);
        // It called a tool instead of reporting. Ask once more with no tools to call.
        if (!report && response.toolCalls.length > 0 && !bareReport && adapter.kind !== "hosted") {
          bareReport = true;
          step--;
          continue;
        }
        break;
      }

      // A reply cut off at the output limit may hold half a tool call, so none of it runs and it is not a final answer.
      if (response.truncated) {
        // Thinking may have taken the room the answer needed.
        if (response.thought) mayThink = false;
        // Prompt and reply together near the window means the context filled up, not that the reply was too big.
        // Shorten everything but the last few messages and continue; this does not use up the cut-off limit.
        if (Math.max(response.tokensIn, requestEstimate) + response.tokensOut >= 0.9 * contextWindowOf(ctx, adapter)) {
          const squeezed = stubOlderToolResults(messages, 3, reads.keep);
          if (squeezed.stubbed > 0) {
            messages.splice(0, messages.length, ...squeezed.messages);
            guard.contextTrims++;
            ctx.emitEvent(sessionId, runId, "note", { kind: "trim", text: `Trimmed ${squeezed.stubbed} old tool outputs to keep the context small.`, trimCount: squeezed.stubbed });
            ctx.emitEvent(sessionId, runId, "note", { kind: "retry", text: "The context filled up before the model's reply finished. Shortened older outputs and asking it to continue." });
            messages.push({
              role: "user",
              content: "Your last reply ran out of context, so none of its tool calls ran. Older tool outputs were shortened. Continue with one tool call at a time, and keep your text short.",
            });
            continue;
          }
        }
        truncatedInRow++;
        if (truncatedInRow >= 2) {
          throw new Error("The model's reply was cut off twice in a row at its output limit. Ask for a smaller piece of work.");
        }
        ctx.emitEvent(sessionId, runId, "note", { kind: "retry", text: "The model's reply was cut off at its output limit. Asking it to continue in smaller pieces.", tokens: response.tokensOut });
        if (response.text) messages.push({ role: "assistant", content: response.text });
        messages.push({
          role: "user",
          content: "Your last reply was cut off at the output limit, so none of its tool calls ran. Continue in smaller pieces: one tool call at a time, and keep your text short. If you were writing a file, write a shorter one that covers what matters, and add to it in later calls if needed.",
        });
        continue;
      }
      truncatedInRow = 0;

      const malformed = response.toolCalls.filter((call) => call.parseError);
      if (malformed.length > 0) {
        ctx.emitEvent(sessionId, runId, "note", {
          kind: "retry",
          text: `The model returned malformed tool arguments (${malformed.map((call) => `${call.name}: ${call.parseError}`).join("; ")}). Asking it to retry with valid JSON.`,
        });
        messages.push({ role: "assistant", content: response.text, toolCalls: malformed });
        for (const call of malformed) {
          messages.push({
            role: "tool",
            toolCallId: call.id,
            toolName: call.name,
            content: `TOOL ERROR (malformed arguments): ${call.parseError}. Call the tool again with one valid JSON object for its arguments.`,
          });
        }
        continue;
      }

      if (response.toolCalls.length === 0) {
        // A reply that only describes a step, or is empty, gets one nudge per run before it counts as the final answer.
        const replyText = response.text.trim();
        // "I'll remind you" after the reminder was made is the answer, not a step left undone. Asking again would make it twice.
        const kept = ctx.store.listEvents(sessionId).some((event) => event.runId === runId && event.type === "tool.finished" && event.data.ok === true && KEEPS_AFTER_CHAT.has(String(event.data.name)));
        const narrated = !kept && state.mode === "build" && promisesStep(replyText);
        if (!nudged && (replyText === "" || narrated)) {
          nudged = true;
          held = { asked: held?.asked ?? "step", text: answerNow(replyText), events: ctx.store.listEvents(sessionId).length };
          if (replyText) messages.push({ role: "assistant", content: response.text });
          messages.push({
            role: "user",
            content: "You described a step but did not call a tool. Call the tool now, or if the work is finished give your final answer.",
          });
          continue;
        }
        // Build mode: edits that no check has run after them get one nudge before the answer is accepted.
        // With no step left before the report, asking would only lose this answer.
        const unchecked = state.mode === "build" && guard.unverifiedEdit && guard.verifyNudges === 0;
        if (unchecked && step < stepLimit - 2) {
          guard.verifyNudges++;
          held = { asked: "check", text: answerNow(replyText), events: ctx.store.listEvents(sessionId).length };
          if (replyText) messages.push({ role: "assistant", content: response.text });
          messages.push({ role: "user", content: "You changed files but did not run a check afterwards. If the project has tests or a build, run them now, or say in one sentence why you can't. If there is nothing to run, don't write about tests or about what you can't run. Finish with a short report for the person: what you made or changed, the file name, how to open or use it, and in one short sentence that it wasn't tested." });
          continue;
        }
        const answer = answerNow(replyText);
        state.finalText = answer || "(The model returned an empty reply.)";
        if (unchecked) state.finalText += "\n\nNot tested: this run had no step left to run a check.";
        // A reply that says a picture was made, in a turn where nothing ran, gets a note saying none was.
        const ran = ctx.store.listEvents(sessionId).some((event) => event.runId === runId && event.type === "tool.finished" && event.data.ok === true);
        if (!ran && allowedTools.has("make_picture") && falsePictureClaim(state.finalText, state.prompt, ctx.store.listArtifacts(sessionId).some((made) => (made.kind as string) === "picture"))) state.finalText += `\n\n${NO_PICTURE_LINE}`;
        ctx.emitEvent(sessionId, runId, "assistant.message", { text: state.finalText, model: response.model, kind: response.kind });
        messages.push({ role: "assistant", content: state.finalText });
        break;
      }

      // The same tool with the same arguments, three times in a row, gets a note; the fifth ends the run.
      response.toolCalls.forEach((call) => {
        const signature = `${call.name}\n${stableJson(call.arguments)}`;
        repeat = { signature, count: signature === repeat.signature ? repeat.count + 1 : 1 };
        if (repeat.count >= 5) early ??= { reason: REPEAT_REASON, error: repeatError(repeat.count, call.name) };
      });
      // None of these calls runs. What is left is the report.
      if (early) continue;

      // Build mode: looking without writing. Consecutive read-only calls count; any other tool resets the count.
      const explorationNotes: Array<string | null> = response.toolCalls.map(() => null);
      if (state.mode === "build") {
        let noted = false;
        response.toolCalls.forEach((call, index) => {
          const observed = observeToolCall(guard, { name: call.name, argsKey: stableJson(call.arguments) }, !READ_ONLY_TOOLS.has(call.name));
          if (observed.stop) {
            throw new Error(`Stopped after 30 looks at the code in a row without changing anything. The model never wrote the code. Last looks: ${guard.recentLooks.join("; ")}`);
          }
          if (observed.nudge) {
            explorationNotes[index] = observed.nudge;
            noted = true;
          }
        });
        if (noted) guard.explorationNudges++;
      }

      messages.push({ role: "assistant", content: response.text, toolCalls: response.toolCalls });
      const canRunInParallel = response.toolCalls.every((call) => {
        const def = ctx.tools.get(call.name);
        return Boolean(def && allowedTools.has(call.name) && def.sideEffect === "none");
      });
      const results: ModelMessage[] = [];
      if (canRunInParallel) {
        const batch = await Promise.all(
          response.toolCalls.map((call) =>
            ctx.toolCalls.handleToolCall(call, { policyCtx, policyArgs: { workspace, sessionId, runId, mode: state.mode, access: state.access, privateMode: state.privateMode, sandboxProven: sandbox.proven, autonomous: state.autonomous } }, toolContext, allowedTools, state),
          ),
        );
        results.push(...batch);
      } else {
        for (const call of response.toolCalls) {
          const result = await ctx.toolCalls.handleToolCall(call, { policyCtx, policyArgs: { workspace, sessionId, runId, mode: state.mode, access: state.access, privateMode: state.privateMode, sandboxProven: sandbox.proven, autonomous: state.autonomous } }, toolContext, allowedTools, state);
          results.push(result);
        }
      }
      // File reads get their own limit, before any note is added below them.
      const together = response.toolCalls.filter((call) => call.name === "fs_read" || call.name === "fs_read_range").length;
      const isRead = results.map((result, index) => {
        const call = response.toolCalls[index];
        const shown = readResult(reads, call, result.content, { prompt: state.prompt, root: workspace.path, window, together });
        const text = adapter.kind === "local" && shown !== null ? answerRepeat(given, notes, messages, call, shown) ?? shown : shown;
        if (text !== null) result.content = text;
        return text !== null;
      });
      // The breaker sees each call once its result is known; from the third identical call in a row it adds its message.
      response.toolCalls.forEach((call, index) => {
        const result = results[index];
        if (!result) return;
        const verdict = repeatBreaker.observe({ name: call.name, args: stableJson(call.arguments), result: result.content.slice(0, 300) });
        if (verdict.action === "switch_tool" && !guard.missingPath.quiet.has(call)) result.content += `\n\n${verdict.message}`;
      });
      explorationNotes.forEach((note, index) => {
        if (!note || !results[index]) return;
        results[index].content += `\n\n${note}`;
      });
      if (step === stepLimit - 1 - WARN_STEPS && results.length > 0) results[results.length - 1].content += `\n\n${stepsLeftNote()}`;
      // The model sees each result capped; the stored event keeps the full output.
      messages.push(...results.map((result, index) => ({ ...result, content: isRead[index] ? result.content : capToolResult(result.content) })));
      if (state.endWith) {
        state.finalText = state.endWith;
        state.halted = true;
        ctx.emitEvent(sessionId, runId, "assistant.message", { text: state.finalText, model: adapter.model, kind: adapter.kind });
        break;
      }

      // The same failures again and again, or a change made, undone and made again: decide in writing, once, or stop here.
      const stuck = state.mode === "build" ? stuckOn(guard.progress) : null;
      if (stuck?.again) {
        early = { reason: stuckReason(stuck), error: stuckError(stuck) };
        ctx.emitEvent(sessionId, runId, "note", { kind: "stuck", text: `Still going back and forth over the same problem, so this run ends with a report: ${stuck.problems.join("; ")}` });
      } else if (stuck && step < stepLimit - 1 - DECIDE_STEPS) {
        const decision = beginDecision(guard.progress, stuck);
        deciding = decision.problems;
        messages.push({ role: "user", content: decision.request });
        ctx.emitEvent(sessionId, runId, "note", { kind: "stuck", text: `${decision.looking ? "Looking the same failures up without changing anything." : "Going back and forth over the same problem."} Asking the model to decide from the task's own words what is wrong: ${decision.problems.join("; ")}` });
      }
    }

    if (ctx.cancelledRuns.has(runId)) throw new Error("Run cancelled.");
    if (!state.halted && state.finalText === "") {
      const unchecked = state.mode === "build" && guard.unverifiedEdit;
      const failing = early !== null && guard.progress.latest.names.length > 0;
      const finished = report?.finished === true && !unchecked && !failing;
      const steps = stepsOf(ctx.store.listEvents(sessionId).filter((ev) => ev.runId === runId), ctx.tools, workspace.path);
      state.finalText = finished && report ? report.text : unfinishedReport(stepLimit, report, [...steps.values()], unchecked, early?.reason);
      ctx.emitEvent(sessionId, runId, "assistant.message", { text: state.finalText, model: adapter.model, kind: adapter.kind });
      if (!finished) throw new Error(early?.error ?? stepLimitError(stepLimit));
    }

    if (state.mode === "plan" && state.finalText) {
      ctx.toolCalls.addArtifact(sessionId, runId, "plan", "Plan", state.finalText);
    }

    for (const skill of activeSkills) ctx.skills.markSkillUsed(skill.name);
    ctx.store.updateRun(runId, { status: "done", finishedAt: nowUnix() });
    ctx.store.updateSession(sessionId, { lastMessage: state.finalText.slice(0, 160), bumpTurn: true });
    ctx.emitEvent(sessionId, runId, "turn.finished", {
      status: "done",
      text: state.finalText,
      model: adapter.model,
      steps: state.stepCount,
      costUsd: state.runSpend,
      tokensIn: state.tokensIn,
      tokensOut: state.tokensOut,
      ttftMs: state.ttftMs,
    });
    ctx.emitEvent(sessionId, runId, "receipt.issued", {
      runId,
      summary: `${state.mode} run finished with ${adapter.model}`,
      steps: state.stepCount,
      costUsd: state.runSpend,
    });
    ctx.audit("run.finished", `${state.mode} run done with ${adapter.model} in ${state.stepCount} step(s)`, {
      sessionId,
      runId,
      data: { costUsd: state.runSpend, route: state.route },
    });
    recordRunGuards(ctx, state);
    ctx.cancelledRuns.delete(runId);
    ctx.runCancellations.delete(runId);
    ctx.ownerWaitMs.delete(runId);
    const result: TurnResult = { runId, sessionId, status: "done", text: state.finalText };
    ctx.runControl.resolveRunWaiters(result);
    return result;
  } catch (error) {
    recordRunGuards(ctx, state);
    const cancelled = ctx.cancelledRuns.delete(runId);
    ctx.runCancellations.delete(runId);
    ctx.ownerWaitMs.delete(runId);
    const message = error instanceof Error ? error.message : String(error);
    for (const question of ctx.store.listQuestions(60).filter((q) => q.runId === runId && q.status === "pending")) {
      ctx.store.cancelQuestion(question.id);
      ctx.emitEvent(sessionId, runId, "question.answered", { questionId: question.id, answer: "(run failed)", status: "cancelled" });
    }
    ctx.store.updateRun(runId, { status: cancelled ? "cancelled" : "failed", error: message, finishedAt: nowUnix() });
    ctx.emitEvent(sessionId, runId, "turn.failed", { error: message, cancelled });
    ctx.audit("run.failed", message, { sessionId, runId, data: { cancelled } });
    const result: TurnResult = { runId, sessionId, status: "failed", text: state.finalText, error: message };
    ctx.runControl.resolveRunWaiters(result);
    return result;
  }
}

export function createRunLoopApi(ctx: RunLoopContext) {
  return {
    contextWindowOf: bindCtx(ctx, contextWindowOf),
    pickAgentForMode: bindCtx(ctx, pickAgentForMode),
    recordRunGuards: bindCtx(ctx, recordRunGuards),
    executeRun: bindCtx(ctx, executeRun),
  };
}

export type RunLoopApi = ReturnType<typeof createRunLoopApi>;
