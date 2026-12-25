// Real dependencies for the plan service, built from the running FaradayService through accessors it
// already has. Steps run through the same paths as today: helper delegation (installed and proven
// helper, private-workspace refusal, privacy fence, checkpoints, audit) and the local model on this
// machine. The planner model is always the local Ollama model, never a hosted one, so task text
// does not leave the machine before the owner approves anything.
import { staysLocal } from "../../../packages/kernel/src/reachRun.ts";
import type { RoutedPlan } from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import { isLocalModel, mainLocalAdapter } from "@faraday/kernel";
import { askWithFallback } from "../../../packages/kernel/src/thinking.ts";
import type { FaradayService } from "@faraday/kernel";
import type { Workspace } from "@faraday/protocol";
// Relative imports: the planner is not in the package index, and the worktree's node_modules resolves @faraday/kernel outside it.
import { runAcpStep, toStepOutcome, type PermissionAnswer } from "../../../packages/kernel/src/acp/acpRunner.ts";
import { getVerifiedAcpCommand } from "../../../packages/kernel/src/acp/commands.ts";
import { createNodeAcpSpawner } from "../../../packages/kernel/src/acp/nodeSpawner.ts";
import { checkOutbound, policyOf } from "../../../packages/kernel/src/fenceFloor.ts";
import { getHelperAdapter } from "../../../packages/kernel/src/helperRegistry.ts";
import { AnthropicAdapter, OpenAiCompatibleAdapter, envKeyLookup, providerNeedsSignIn } from "../../../packages/kernel/src/models.ts";
import { waitForGpuTurn } from "../../../packages/kernel/src/gpuTurns.ts";
import { helperSandbox } from "../../../packages/kernel/src/orchestrator.ts";
import { probeSandbox } from "../../sys/src/index.ts";
import type { PlannerModel } from "../../../packages/kernel/src/planner/planTask.ts";
import type { StepRunners } from "../../../packages/kernel/src/planner/planService.ts";
import type { DispatchResult } from "../../../packages/kernel/src/planner/dispatchPlan.ts";

/** The workspace a session belongs to. Throws for an unknown session or workspace. */
export function workspaceOfSession(service: FaradayService, sessionId: string): Workspace {
  const session = service.store.getSession(sessionId);
  if (!session) throw new Error("Session not found.");
  const workspace = service.store.getWorkspace(session.workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  return workspace;
}

/** The configured "local" model, which the settings can point at another machine or a cloud model. */
function onThisComputer(service: FaradayService) {
  const adapter = mainLocalAdapter(service.config.config.models);
  if (!isLocalModel(adapter)) throw new Error(`Not sent: ${adapter.model} does not run on this computer. Pick a local model in Settings.`);
  return adapter;
}

/** The planner: one plain chat with the local model, no tools. */
export function realPlannerModel(service: FaradayService, sessionId: string): PlannerModel {
  return async (prompt) => {
    const workspace = workspaceOfSession(service, sessionId);
    const adapter = onThisComputer(service);
    await waitForGpuTurn({ configDir: service.config.configDir, adapter });
    const response = await askWithFallback(adapter, {
      messages: [{ role: "user", content: prompt }],
      tools: [],
      workspace,
      mode: "plan",
      privateMode: true,
    });
    return response.text;
  };
}

/** Helpers and configured hosted API providers that can take a plan step now. */
export function realReadyProviders(service: FaradayService): ReadonlySet<string> {
  const ready = new Set<string>();
  for (const helper of service.connections.listHelpers()) {
    const adapter = getHelperAdapter(helper.id);
    if (!adapter || adapter.kind === "web" || adapter.blockedReason) continue;
    if (helper.installed && helper.reviewProof.status === "proven") ready.add(helper.id);
  }
  const keyFor = service.gateway.deps.keyFor ?? envKeyLookup;
  for (const provider of service.config.config.models.providers) {
    if (providerNeedsSignIn(provider.id)) continue;
    if (keyFor(provider.secretId, provider.apiKeyEnv)) ready.add(provider.id);
  }
  return ready;
}

function runSummary(result: DispatchResult): string {
  return result.reason ? `${result.status}: ${result.reason}` : result.status;
}

function acpPermissionHandler(
  service: FaradayService,
  provider: string,
  sessionId: string,
  runId: string,
): (req: { tool: string; detail: string }) => Promise<PermissionAnswer> {
  return async (req) => {
    const action = {
      kind: "execute" as const,
      tool: `acp:${provider}:${req.tool}`.slice(0, 120),
      summary: `${provider} asks: ${req.tool}`.slice(0, 200),
      preview: { kind: "text" as const, body: req.detail },
      effects: {},
      dataClasses: ["workspace"],
      reversible: false,
      risk: "high" as const,
      ownerAct: false,
    };
    const verdict = {
      verdict: "ask" as const,
      code: "acp.permission",
      reason: `ACP helper ${provider} requested permission to run ${req.tool}.`,
    };
    try {
      const approved = await service.runControl.proposeApproval(action, verdict, sessionId, runId);
      return approved === true ? "allow_once" : "reject_once";
    } catch {
      return "reject_once";
    }
  };
}

export function realRunners(service: FaradayService): StepRunners {
  return {
    helper: (helperId, mode, ctx) =>
      service.subagents.delegateToHelper(helperId, ctx.prompt, workspaceOfSession(service, ctx.sessionId), ctx.sessionId, ctx.runId, mode, ctx.signal),
    hosted: async (providerId, ctx) => {
      const provider = service.config.config.models.providers.find((p) => p.id === providerId);
      if (!provider) return null;
      const workspace = workspaceOfSession(service, ctx.sessionId);
      // The chat is asked again here: it can have seen the owner's files since the plan was made.
      const seen = staysLocal(service.store, ctx.sessionId);
      if (ctx.plan.private || workspace.private || seen) {
        return {
          ok: false,
          kind: "error",
          detail: seen ? "this chat has seen your own files or was used on This computer only, so it uses no outside provider" : "a private plan never uses an outside provider",
          actual: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
        };
      }
      if (ctx.step.kind === "build") {
        return {
          ok: false,
          kind: "error",
          detail: `${providerId} cannot run build steps`,
          actual: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
        };
      }
      const fence = checkOutbound(policyOf(service.config.config.privacy), {
        text: ctx.prompt,
        privateProject: workspace.private,
      });
      if (fence.blocked) {
        return {
          ok: false,
          kind: "error",
          detail: `outbound blocked by Cloud Fence: ${fence.reason}`,
          actual: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
        };
      }
      const keyFor = service.gateway.deps.keyFor ?? envKeyLookup;
      const model = ctx.step.model && ctx.step.model !== "*" ? ctx.step.model : provider.model;
      const adapter = provider.kind === "anthropic"
        ? new AnthropicAdapter(provider.id, provider.baseUrl, model, provider.apiKeyEnv, provider.secretId, keyFor)
        : new OpenAiCompatibleAdapter(provider.id, provider.baseUrl, model, provider.apiKeyEnv, provider.secretId, keyFor);
      const response = await adapter.chat({
        messages: [{ role: "user", content: fence.text }],
        tools: [],
        workspace,
        mode: ctx.step.kind,
        privateMode: false,
        ...(ctx.signal !== undefined ? { signal: ctx.signal } : {}),
      });
      return {
        ok: true,
        kind: "done",
        artifact: response.text,
        actual: {
          requests: 1,
          tokensIn: response.tokensIn,
          tokensOut: response.tokensOut,
          usd: response.costUsd,
        },
      };
    },
    acp: async (step, ctx) => {
      const workspace = workspaceOfSession(service, ctx.sessionId);
      if (workspace.private) {
        return {
          ok: false,
          kind: "error",
          detail: "a private workspace never uses an outside provider",
          actual: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
        };
      }
      const fence = checkOutbound(policyOf(service.config.config.privacy), {
        text: ctx.prompt,
        privateProject: workspace.private,
      });
      if (fence.blocked) {
        return {
          ok: false,
          kind: "error",
          detail: `outbound blocked by Cloud Fence: ${fence.reason}`,
          actual: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
        };
      }
      // A helper spoken to over ACP works in the real folder and needs this computer's network, so it cannot be shut
      // in like the others, and is not run.
      return {
        ok: false,
        kind: "error",
        detail: `Faraday can't shut ${step.provider} in for planned steps yet, so it does not run it.`,
        actual: { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 },
      };
    },
    local: async (ctx) => {
      if (ctx.signal?.aborted) throw new Error("cancelled by owner");
      const role = ctx.step.kind === "review" ? "review" : ctx.step.kind === "plan" ? "plan" : "explore";
      const workspace = workspaceOfSession(service, ctx.sessionId);
      const text = await service.subagents.runSubagent(workspace, ctx.sessionId, ctx.runId, true, onThisComputer(service), ctx.prompt, role);
      if (ctx.signal?.aborted) throw new Error("cancelled by owner");
      return text;
    },
    beginRun: (plan: RoutedPlan, sessionId: string) => {
      const workspace = workspaceOfSession(service, sessionId);
      const runId = newId("run");
      service.store.createRun({
        id: runId,
        sessionId,
        workspaceId: workspace.id,
        status: "acting",
        mode: plan.steps.some((s) => s.kind === "build") ? "build" : "research",
        access: "ask",
        route: plan.private ? "private" : "auto",
        model: `plan:${plan.id}`,
        prompt: plan.task,
        startedAt: nowUnix(),
      });
      service.audit("plan.dispatch", `Approved plan started with ${plan.steps.length} step(s)`, { sessionId, runId, data: { planId: plan.id } });
      return runId;
    },
    endRun: (runId: string, result: DispatchResult) => {
      const ok = result.status === "ran";
      service.store.updateRun(runId, ok
        ? { status: "done", finishedAt: nowUnix() }
        : { status: "failed", error: runSummary(result), finishedAt: nowUnix() });
      service.audit("plan.finished", `Plan run ${runSummary(result)}`, { runId, data: { status: result.status } });
    },
    autonomyStopped: () => service.autonomyState().stopped,
  };
}
