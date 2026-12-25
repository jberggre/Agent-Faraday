// Thinking first: some local models can reason silently before they answer. It can make an answer much better, it always
// makes it slower, and some models never get to the answer. So it is off, and picked per model and per kind of task.
// Changing it halfway a run is cheap only for models that put the switch at the end of the request.

import type { FarConfig, RunMode } from "@faraday/protocol";
import { RUN_MODES, isRunMode } from "@faraday/protocol";
import type { ModelAdapter, ModelRequest, ModelResponse } from "./models.ts";

/** The most a thinking step may write, its answer included. It leaves room beside a request at 75% of a 32K window. */
export const THINKING_MAX_TOKENS = 8192;

/** After this many steps lost to thinking, the rest of a run goes without. */
export const LOST_STEPS_MAX = 2;

type Choices = FarConfig["models"]["localThinking"];

export function normalizeModelName(name: string): string {
  return name.endsWith(":latest") ? name.slice(0, -7) : name;
}

/** Puts `patch` over `current`, model by model. A model with no kinds of task left goes from the list. */
export function mergeThinking(current: Choices, patch: unknown): Choices {
  const next = new Map(Object.entries(current));
  if (patch && typeof patch === "object" && !Array.isArray(patch)) {
    for (const [name, kinds] of Object.entries(patch)) {
      const model = normalizeModelName(name.trim());
      if (!model || !Array.isArray(kinds)) continue;
      const picked = RUN_MODES.filter((mode) => kinds.includes(mode));
      if (picked.length > 0) next.set(model, picked);
      else next.delete(model);
    }
  }
  return Object.fromEntries(next);
}

/** The kinds of task this model thinks first for. */
export function thinkingFor(models: Pick<FarConfig["models"], "localThinking">, model: string): RunMode[] {
  const name = normalizeModelName(model);
  return Object.hasOwn(models.localThinking, name) ? models.localThinking[name].filter(isRunMode) : [];
}

/** True when the whole token limit went to thinking, so there is no answer and no tool call. */
export function lostToThinking(response: ModelResponse): boolean {
  return response.thought === true && response.truncated === true && response.text.trim() === "" && response.toolCalls.length === 0;
}

export const ranOutOfTime = (error: unknown): boolean => /aborted due to timeout/i.test(error instanceof Error ? error.message : String(error));

/** What a thinking step that ran out of time counts as. */
export function lostStep(adapter: ModelAdapter): ModelResponse {
  return { text: "", toolCalls: [], model: adapter.model, kind: adapter.kind, tokensIn: 0, tokensOut: 0, costUsd: 0, truncated: true, thought: true };
}

/** One question outside the run loop. When thinking used up the limit, it is asked again without. */
export async function askWithFallback(adapter: ModelAdapter, request: ModelRequest): Promise<ModelResponse> {
  const first = await adapter.chat(request).catch((error: unknown) => {
    if (adapter.thinkFor?.includes(request.mode) && request.think !== false && ranOutOfTime(error)) return lostStep(adapter);
    throw error;
  });
  if (!lostToThinking(first)) return first;
  const second = await adapter.chat({ ...request, think: false });
  return { ...second, tokensIn: first.tokensIn + second.tokensIn, tokensOut: first.tokensOut + second.tokensOut };
}
