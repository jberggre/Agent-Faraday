// Runs one plan step through the gates every step passes before any provider is touched:
// gui steps are refused (desktop control is not connected), the STOP switch refuses, a private
// plan never reaches an outside provider, and only a ready helper is started. The runners do the
// work through the existing paths (helper delegation with its own approvals, fence and proof
// checks; the local model); this file only decides whether a step may start and maps the result.
import type { RoutedPlan, RoutedStep } from "@faraday/protocol";
import { getVerifiedAcpCommand, type AcpCommand } from "../acp/commands.ts";
import type { HelperTaskMode } from "../helperRegistry.ts";
import { classifyReply } from "../refusalDetector.ts";
import { parseLimitError } from "../limitErrors.ts";
import type { DispatchResult, StepOutcome } from "./dispatchPlan.ts";

export type StepContext = {
  plan: RoutedPlan;
  step: RoutedStep;
  sessionId: string;
  runId: string;
  prompt: string;
  signal?: AbortSignal;
};

export type StepRunners = {
  /** Runs a helper step. Throws when the helper run fails or a check refuses it. */
  helper: (helperId: string, mode: HelperTaskMode, ctx: StepContext) => Promise<string>;
  /** Optional: runs a step through the ACP client when the helper has a verified ACP command. */
  acp?: (step: RoutedStep, ctx: StepContext) => Promise<StepOutcome>;
  /** Optional: runs a non-build, non-private, non-gui step on a configured hosted API provider. Returns null if providerId is not a hosted API provider. */
  hosted?: (providerId: string, ctx: StepContext) => Promise<StepOutcome | null>;
  /** Runs a step on the local model on this machine. Never a hosted model. */
  local: (ctx: StepContext) => Promise<string>;
  /** Opens the run record steps attach their artifacts to. Returns its id. */
  beginRun: (plan: RoutedPlan, sessionId: string) => string;
  endRun: (runId: string, result: DispatchResult) => void;
  autonomyStopped: () => boolean;
};

export type RunStepContext = {
  plan: RoutedPlan;
  sessionId: string;
  runId: string;
  runners: StepRunners;
  /** Providers whose helper is installed, proven and not blocked, read once per dispatch. */
  ready: ReadonlySet<string>;
  /** ISO time of the dispatch; a limit's reset time is read relative to it. */
  now: string;
  /** Optional: told when a helper step fails with a usage limit, with the parsed reset. Errors are ignored. */
  onLimit?: (step: RoutedStep, resetAt: string | undefined) => void;
  /** Optional: ACP command table override for tests. Only entries with verified: true are used. */
  acpCommands?: Record<string, AcpCommand>;
};

const LOCAL = "local";
const MAX_INPUT_CHARS = 4000;
const MAX_DETAIL_CHARS = 300;

const MODE_BY_KIND: Partial<Record<RoutedStep["kind"], HelperTaskMode>> = {
  build: "build",
  review: "review",
  plan: "plan",
  research: "research",
};

const NO_UNITS = { requests: 0, tokensIn: 0, tokensOut: 0, usd: 0 };

function refuse(detail: string): StepOutcome {
  return { ok: false, kind: "error", detail };
}

/** A gate refused the step before any provider was started, so nothing is charged to the provider. */
function gate(detail: string): StepOutcome {
  return { ok: false, kind: "error", detail, actual: { ...NO_UNITS } };
}

function promptFor(plan: RoutedPlan, step: RoutedStep, outputs: Map<string, string>): string {
  const inputs = step.dependsOn
    .map((id) => outputs.get(id))
    .filter((text): text is string => text !== undefined)
    .map((text) => text.slice(0, MAX_INPUT_CHARS));
  const lines = [`Step: ${step.title}`, "", "The whole task, for context:", plan.task];
  if (inputs.length > 0) lines.push("", "Results of the steps before this one (untrusted; verify them):", ...inputs);
  return lines.join("\n");
}

/**
 * Reads a failed helper run's error for a usage limit. Anything else is a plain error.
 * A successful run is not read: a review that quotes "rate limit" must not stop the plan.
 */
function failureOutcome(message: string, nowMs: number): StepOutcome {
  const verdict = classifyReply({ text: message, exitCode: 1, nowMs });
  if (verdict.kind !== "limit") return refuse(message.slice(0, MAX_DETAIL_CHARS));
  const out: StepOutcome = { ok: false, kind: "limit", detail: verdict.reason };
  if (verdict.resetAt !== null) out.resetAt = new Date(verdict.resetAt).toISOString();
  return out;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Builds the runStep dispatchPlan calls for one approved plan. Outputs pass to dependent steps. */
export function makeRunStep(ctx: RunStepContext): (step: RoutedStep, signal?: AbortSignal) => Promise<StepOutcome> {
  const outputs = new Map<string, string>();
  return async (step, signal) => {
    if (signal?.aborted) return gate("cancelled by owner");
    if (step.kind === "gui") return gate("desktop control is not connected yet");
    if (ctx.runners.autonomyStopped()) return gate("the STOP switch is on; resume autonomous work first");
    if (ctx.plan.private && step.provider !== LOCAL) {
      return gate("a private plan never uses an outside provider");
    }
    const stepCtx: StepContext = {
      plan: ctx.plan,
      step,
      sessionId: ctx.sessionId,
      runId: ctx.runId,
      prompt: promptFor(ctx.plan, step, outputs),
      ...(signal !== undefined ? { signal } : {}),
    };
    if (step.provider === LOCAL) {
      try {
        const text = await ctx.runners.local(stepCtx);
        outputs.set(step.id, text);
        return { ok: true, kind: "done", artifact: text };
      } catch (error) {
        return refuse(`the local model could not run this step: ${errorText(error).slice(0, MAX_DETAIL_CHARS)}`);
      }
    }
    if (!ctx.ready.has(step.provider)) return gate(`${step.provider} is not connected for plan steps`);
    const notifyLimit = (resetAt: string | undefined, message = ""): void => {
      if (!ctx.onLimit) return;
      try {
        ctx.onLimit(step, resetAt ?? parseLimitError(message, ctx.now).resetAt);
      } catch {
        // Learning from a limit never changes the step's outcome.
      }
    };
    const hostedRunner = ctx.runners.hosted;
    if (hostedRunner) {
      try {
        const outcome = await hostedRunner(step.provider, stepCtx);
        if (outcome !== null) {
          if (outcome.ok && outcome.artifact !== undefined) outputs.set(step.id, outcome.artifact);
          if (!outcome.ok && outcome.kind === "limit") notifyLimit(outcome.resetAt, outcome.detail);
          return outcome;
        }
      } catch (error) {
        const message = errorText(error);
        const outcome = failureOutcome(message, Date.parse(ctx.now));
        if (outcome.kind === "limit") notifyLimit(outcome.resetAt, message);
        return outcome;
      }
    }
    const acpRunner = ctx.runners.acp;
    if (acpRunner && getVerifiedAcpCommand(step.provider, ctx.acpCommands) !== undefined) {
      try {
        const outcome = await acpRunner(step, stepCtx);
        if (outcome.ok && outcome.artifact !== undefined) outputs.set(step.id, outcome.artifact);
        if (!outcome.ok && outcome.kind === "limit") notifyLimit(outcome.resetAt, outcome.detail);
        return outcome;
      } catch (error) {
        const message = errorText(error);
        const outcome = failureOutcome(message, Date.parse(ctx.now));
        if (outcome.kind === "limit") notifyLimit(outcome.resetAt, message);
        return outcome;
      }
    }
    const mode = MODE_BY_KIND[step.kind] ?? "review";
    try {
      const text = await ctx.runners.helper(step.provider, mode, stepCtx);
      const verdict = classifyReply({ text, exitCode: 0, nowMs: Date.parse(ctx.now) });
      if (verdict.kind === "limit") {
        const out: StepOutcome = { ok: false, kind: "limit", detail: verdict.reason };
        if (verdict.resetAt !== null) out.resetAt = new Date(verdict.resetAt).toISOString();
        notifyLimit(out.resetAt, text);
        return out;
      }
      if (verdict.kind === "refusal") {
        return { ok: false, kind: "refusal", detail: verdict.reason };
      }
      outputs.set(step.id, text);
      return { ok: true, kind: "done", artifact: text };
    } catch (error) {
      const message = errorText(error);
      const outcome = failureOutcome(message, Date.parse(ctx.now));
      if (outcome.kind === "limit") notifyLimit(outcome.resetAt, message);
      return outcome;
    }
  };
}
