// The faster engine: llama.cpp behind llama-swap, holding the same main model as Ollama with its busiest parts on the card.
// It needs most of the graphics card, and the two engines do not know about each other. So Faraday uses one at a time:
// before a call it makes the other one let go of what Faraday loaded there. When the faster one can't be used, the call
// goes to Ollama, and so do the calls of the next ten minutes.

import type { FarConfig } from "@faraday/protocol";
import { freeCardMib } from "./gpuTurns.ts";
import { ModelUnavailableError, requestSignal } from "./models.ts";
import type { ModelAdapter, ModelRequest, ModelResponse, ModelToolCall } from "./models.ts";
import { assertMaySend, isLocalModel } from "./reach.ts";
import { THINKING_MAX_TOKENS, normalizeModelName } from "./thinking.ts";

export type FastEngineSettings = FarConfig["models"]["fastEngine"];

export const DEFAULT_FAST_ENGINE: Readonly<FastEngineSettings> = {
  enabled: false,
  url: "http://127.0.0.1:8080/v1",
  model: "",
  replaces: "",
  contextWindow: 32_768,
  needsMib: 13_000,
};

const PROBE_MS = 2500;
/** Pauses and limits. Tests make them shorter. */
export const FAST_ENGINE_TIMINGS = { pollMs: 250, letGoMs: 60_000, roomMs: 30_000, restMs: 10 * 60_000 };

export function mergeFastEngine(current: FastEngineSettings, patch: unknown): FastEngineSettings {
  if (!patch || typeof patch !== "object") return current;
  const p = patch as Partial<Record<keyof FastEngineSettings, unknown>>;
  const text = (value: unknown, old: string): string => (typeof value === "string" ? value.trim() : old);
  const size = (value: unknown, old: number, low: number): number => (typeof value === "number" && value >= low ? Math.min(1_048_576, Math.floor(value)) : old);
  return {
    enabled: typeof p.enabled === "boolean" ? p.enabled : current.enabled,
    url: text(p.url, current.url).replace(/\/+$/, ""),
    model: text(p.model, current.model),
    replaces: normalizeModelName(text(p.replaces, current.replaces)),
    contextWindow: size(p.contextWindow, current.contextWindow, 2048),
    needsMib: size(p.needsMib, current.needsMib, 0),
  };
}

/** The settings, when they are on, complete, meant for this model and on this computer. */
export function fastEngineFor(models: Pick<FarConfig["models"], "fastEngine">, model: string): FastEngineSettings | null {
  const fast = models.fastEngine;
  if (!fast.enabled || !fast.model || fast.replaces !== normalizeModelName(model)) return null;
  return isLocalModel({ kind: "local", model: fast.model, baseUrl: fast.url }) ? fast : null;
}

// One engine at a time.

type Side = "fast" | "ollama";
let active: Side = "ollama";
let calls = 0;
const waiting: Array<{ side: Side; go: () => void }> = [];

function pump(): void {
  while (waiting[0] && (calls === 0 || active === waiting[0].side)) {
    const next = waiting.shift() as (typeof waiting)[number];
    active = next.side;
    calls++;
    next.go();
  }
}

/** Waits for Faraday's calls to the other engine to finish. Returns what to call when this one is done. */
function holdCard(side: Side, signal?: AbortSignal): Promise<() => void> {
  return new Promise((done, fail) => {
    const cancel = (): void => {
      const at = waiting.indexOf(turn);
      if (at >= 0) waiting.splice(at, 1);
      fail(new Error("Run cancelled."));
      pump();
    };
    const turn = {
      side,
      go: () => {
        signal?.removeEventListener("abort", cancel);
        let left = false;
        done(() => {
          if (left) return;
          left = true;
          calls--;
          pump();
        });
      },
    };
    waiting.push(turn);
    if (signal?.aborted) return cancel();
    signal?.addEventListener("abort", cancel, { once: true });
    pump();
  });
}

const pause = (ms: number): Promise<void> => new Promise((done) => setTimeout(done, ms));
const rootOf = (url: string): string => url.replace(/\/v1$/, "");

async function getJson<T>(url: string): Promise<T | null> {
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(PROBE_MS) });
    if (res.ok) return (await res.json()) as T;
    await res.body?.cancel().catch(() => undefined);
  } catch {
    // Not answering counts as not there.
  }
  return null;
}

/** True once `check` is, or false when that takes too long. */
async function until(check: () => Promise<boolean>, limitMs: number, signal?: AbortSignal): Promise<boolean> {
  const end = Date.now() + limitMs;
  while (!(await check())) {
    signal?.throwIfAborted();
    if (Date.now() >= end) return false;
    await pause(FAST_ENGINE_TIMINGS.pollMs);
  }
  return true;
}

/** What llama-swap has loaded, or null when it does not answer. */
async function loadedInSwap(url: string): Promise<string[] | null> {
  const answer = await getJson<{ running?: Array<{ model?: string; state?: string }> }>(`${rootOf(url)}/running`);
  return answer ? (answer.running ?? []).filter((entry) => entry.state !== "stopped").map((entry) => entry.model ?? "") : null;
}

/** The entries Faraday may have loaded. They stay known when the setting changes or is switched off, so that they still let go. */
const entries = new Map<string, { url: string; model: string }>();
const keyOf = (target: { url: string; model: string }): string => `${target.url} ${target.model}`;
/** When Faraday last asked Ollama for a model. Ollama keeps one for 15 minutes, so one that is still there long after that
 *  belongs to another program, and is left alone. */
const askedOllama = new Map<string, number>();
const OURS_FOR_MS = 20 * 60_000;
const isOurs = (name: string): boolean => Date.now() - (askedOllama.get(name) ?? -Infinity) < OURS_FOR_MS;

/** Runs a call to Ollama with the faster engine off the card. Without that engine it is just the call. */
export async function withOllama<T>(signal: AbortSignal | undefined, call: () => Promise<T>, model?: string): Promise<T> {
  const done = await holdCard("ollama", signal);
  try {
    for (const entry of entries.values()) await unloadFast(entry, signal);
    return await call();
  } finally {
    if (model) askedOllama.set(normalizeModelName(model), Date.now());
    done();
  }
}

async function unloadFast(target: { url: string; model: string }, signal?: AbortSignal): Promise<void> {
  const gone = async (): Promise<boolean> => !(await loadedInSwap(target.url))?.includes(target.model);
  if (await gone()) return;
  // By name: without one, llama-swap also stops what other programs use.
  await fetch(`${rootOf(target.url)}/api/models/unload/${target.model.split("/").map(encodeURIComponent).join("/")}`, { method: "POST", signal: AbortSignal.timeout(FAST_ENGINE_TIMINGS.letGoMs) })
    .then((res) => res.body?.cancel())
    .catch(() => undefined);
  if (!(await until(gone, FAST_ENGINE_TIMINGS.letGoMs, signal))) {
    throw new ModelUnavailableError(`llama-swap did not let go of ${target.model}, so Ollama was not started beside it`);
  }
}

/** True only when llama.cpp says no program is in the middle of a reply on this model. No answer counts as busy. */
async function idleInSwap(url: string, model: string): Promise<boolean> {
  const running = await getJson<{ running?: Array<{ model?: string; state?: string }> }>(`${rootOf(url)}/running`);
  // Asking a model that is not ready through /upstream would load it, or wait for another program's load.
  if (running?.running?.find((entry) => entry.model === model)?.state !== "ready") return false;
  const slots = await getJson<Array<{ is_processing?: boolean }>>(`${rootOf(url)}/upstream/${model.split("/").map(encodeURIComponent).join("/")}/slots`);
  return Array.isArray(slots) && slots.every((slot) => slot.is_processing === false);
}

/**
 * Frees the card for a picture without cutting anyone off. Only what Faraday itself loaded is let go: Faraday's own
 * calls to the faster engine finish first, a model another program is replying with stays, and Ollama finishes a reply
 * before it unloads.
 */
export async function releaseForRender(ollamaUrl: string, signal?: AbortSignal): Promise<void> {
  const done = await holdCard("ollama", signal);
  try {
    for (const entry of entries.values()) {
      // Left loaded, the render gets what is left of the card.
      if (await idleInSwap(entry.url, entry.model)) await unloadFast(entry, signal).catch(() => undefined);
    }
    const loaded = (await getJson<{ models?: Array<{ name?: string }> }>(`${ollamaUrl}/api/ps`))?.models ?? [];
    for (const { name } of loaded) {
      if (!name || !isOurs(normalizeModelName(name))) continue;
      await fetch(`${ollamaUrl}/api/generate`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ model: name, keep_alive: 0 }),
        signal: AbortSignal.timeout(PROBE_MS),
      })
        .then((res) => res.body?.cancel())
        .catch(() => undefined);
    }
  } finally {
    done();
  }
}

/** Makes room for the faster engine. Returns why it can't be used now, or null when it can. */
async function makeRoom(fast: FastEngineSettings, ollamaUrl: string, signal?: AbortSignal): Promise<string | null> {
  const loaded = await loadedInSwap(fast.url);
  if (!loaded) return "it does not answer";
  if (loaded.includes(fast.model)) return null;
  // Loading would push out a model that another program is using. An entry Faraday used before may go.
  const other = loaded.find((model) => !entries.has(keyOf({ url: fast.url, model })));
  if (other) return `another program is using ${other} there`;

  type Loaded = { models?: Array<{ name?: string; size_vram?: number }> };
  const onCard = async (): Promise<string[]> =>
    ((await getJson<Loaded>(`${ollamaUrl}/api/ps`))?.models ?? []).filter((model) => model.size_vram !== 0).map((model) => normalizeModelName(model.name ?? ""));
  const held = await onCard();
  const foreign = held.find((name) => !isOurs(name) && name !== fast.replaces);
  if (foreign) return `another program is using ${foreign} in Ollama`;
  // Ollama finishes a reply in progress before it unloads.
  for (const model of held) {
    await fetch(`${ollamaUrl}/api/generate`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ model, keep_alive: 0 }),
      signal: AbortSignal.timeout(PROBE_MS),
    })
      .then((res) => res.body?.cancel())
      .catch(() => undefined);
  }
  if (held.length > 0 && !(await until(async () => (await onCard()).length === 0, FAST_ENGINE_TIMINGS.letGoMs, signal))) return "Ollama did not let go of the card";
  // Memory comes free a little later than the engines say. Without a number from the driver, just try.
  let free: number | null = null;
  const room = await until(async () => (free = await freeCardMib()) === null || free >= fast.needsMib, FAST_ENGINE_TIMINGS.roomMs, signal);
  return room ? null : `the card has ${free} MB free and it needs ${fast.needsMib}`;
}

/** The models llama-swap offers, or null when it does not answer. Only asked on this computer. */
export async function listFastModels(url: string): Promise<string[] | null> {
  if (!isLocalModel({ kind: "local", model: "", baseUrl: url })) return null;
  const list = await getJson<{ data?: Array<{ id?: string }> }>(`${url}/models`);
  return list ? (list.data ?? []).map((model) => model.id ?? "").filter(Boolean) : null;
}

/** The faster engine could not take the call, and nothing is wrong with the call itself. */
class EngineDownError extends Error {}

interface SwapChunk {
  error?: { message?: string };
  choices?: Array<{
    finish_reason?: string | null;
    delta?: { content?: string | null; tool_calls?: Array<{ index?: number; id?: string; function?: { name?: string; arguments?: string } }> };
  }>;
  usage?: { prompt_tokens?: number; completion_tokens?: number };
  timings?: { prompt_ms?: number; predicted_ms?: number };
}

function swapMessages(request: ModelRequest): Array<Record<string, unknown>> {
  return request.messages.map((m, index) => {
    if (m.role === "assistant" && m.toolCalls && m.toolCalls.length > 0) {
      return {
        role: "assistant",
        content: m.content,
        tool_calls: m.toolCalls.map((call) => ({ id: call.id, type: "function", function: { name: call.name, arguments: JSON.stringify(call.arguments) } })),
      };
    }
    if (m.role === "tool") return { role: "tool", tool_call_id: m.toolCallId ?? "tool", content: m.content };
    // Qwen's own template refuses a system message anywhere but at the start. Faraday's trim note is one.
    return { role: m.role === "system" && index > 0 ? "user" : m.role, content: m.content };
  });
}

function toToolCall(raw: { id: string; name: string; text: string }, index: number): ModelToolCall {
  const call: ModelToolCall = { id: raw.id || `swap_call_${index}_${Date.now()}`, name: raw.name || "unknown", arguments: {} };
  try {
    const parsed = JSON.parse(raw.text || "{}") as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) call.arguments = parsed as Record<string, unknown>;
    else call.parseError = "arguments must be a JSON object";
  } catch {
    call.parseError = "arguments were not valid JSON";
  }
  return call;
}

/** One request to llama-swap, which loads the model first when needed. */
async function askSwap(fast: FastEngineSettings, request: ModelRequest, think: boolean, defaultTimeoutMs: number, onDelta?: (delta: string) => void): Promise<ModelResponse> {
  const maxTokens = think ? Math.min(THINKING_MAX_TOKENS, request.maxTokens ?? THINKING_MAX_TOKENS) : request.maxTokens;
  const signal = requestSignal(request.timeoutMs ?? defaultTimeoutMs, request.signal);
  const started = Date.now();
  /** Running out of time or being stopped is not the engine's fault. */
  const failed = (error: unknown): Error => {
    const detail = error instanceof Error ? error.message : String(error);
    return signal.aborted ? new ModelUnavailableError(`llama-swap request failed: ${detail}`) : new EngineDownError(`the connection broke (${detail})`);
  };
  let res: Response;
  try {
    res = await fetch(`${fast.url}/chat/completions`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        model: fast.model,
        messages: swapMessages(request),
        ...(request.tools.length > 0
          ? { tools: request.tools.map((tool) => ({ type: "function", function: { name: tool.name, description: tool.description, parameters: tool.parameters } })) }
          : {}),
        stream: true,
        stream_options: { include_usage: true },
        temperature: 0.1,
        chat_template_kwargs: { enable_thinking: think },
        ...(maxTokens ? { max_tokens: maxTokens } : {}),
      }),
      signal,
    });
  } catch (error) {
    throw failed(error);
  }
  const base = { model: fast.model, kind: "local" as const, costUsd: 0, ...(think ? { thought: true } : {}) };
  if (!res.ok || !res.body) {
    const body = await res.text().catch(() => "");
    let error: { type?: string; message?: string; n_prompt_tokens?: number } = {};
    try {
      error = (JSON.parse(body) as { error?: typeof error }).error ?? {};
    } catch {
      // Not JSON: the status says enough.
    }
    // The same as a reply that found no room: the run shortens old output and goes on.
    if (error.type === "exceed_context_size_error") {
      return { ...base, thought: false, text: "", toolCalls: [], tokensIn: error.n_prompt_tokens ?? fast.contextWindow, tokensOut: 0, truncated: true };
    }
    throw new EngineDownError(`HTTP ${res.status}${error.message ? `: ${error.message.slice(0, 200)}` : ""}`);
  }

  let text = "";
  let ttftMs: number | undefined;
  let finish: string | undefined;
  let last: SwapChunk = {};
  const calls: Array<{ id: string; name: string; text: string }> = [];
  const take = (line: string): void => {
    if (!line.startsWith("data:")) return;
    const data = line.slice(5).trim();
    if (!data || data === "[DONE]") return;
    let chunk: SwapChunk;
    try {
      chunk = JSON.parse(data) as SwapChunk;
    } catch {
      return;
    }
    if (chunk.error) throw new EngineDownError(chunk.error.message?.slice(0, 200) ?? "it reported an error");
    if (chunk.usage) last = chunk;
    const choice = chunk.choices?.[0];
    if (choice?.finish_reason) finish = choice.finish_reason;
    if (choice?.delta?.content) {
      ttftMs ??= Date.now() - started;
      text += choice.delta.content;
      onDelta?.(choice.delta.content);
    }
    for (const part of choice?.delta?.tool_calls ?? []) {
      const call = (calls[part.index ?? 0] ??= { id: "", name: "", text: "" });
      if (part.id) call.id = part.id;
      call.name += part.function?.name ?? "";
      call.text += part.function?.arguments ?? "";
    }
  };
  const decoder = new TextDecoder();
  const reader = res.body.getReader();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const lines = (buffer + decoder.decode(value, { stream: true })).split("\n");
      buffer = lines.pop() ?? "";
      lines.forEach(take);
    }
    take(buffer);
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    throw error instanceof EngineDownError ? error : failed(error);
  }
  if (!finish) throw new EngineDownError("it stopped in the middle of a reply");
  return {
    ...base,
    text,
    // Half a call from a reply that was cut off is not a call.
    toolCalls: finish === "length" ? [] : calls.filter(Boolean).map(toToolCall),
    tokensIn: last.usage?.prompt_tokens ?? 0,
    tokensOut: last.usage?.completion_tokens ?? 0,
    ttftMs: ttftMs ?? Date.now() - started,
    ...(last.timings ? { readMs: Math.round(last.timings.prompt_ms ?? 0), writeMs: Math.round(last.timings.predicted_ms ?? 0) } : {}),
    truncated: finish === "length",
  };
}

/** Until when the faster engine is left alone, by address and model. Kept while Faraday runs. */
const restUntil = new Map<string, number>();

/** The main model on the faster engine, or in Ollama while that one can't be used. Both are on this computer. */
export class FastLocalAdapter implements ModelAdapter {
  readonly kind = "local" as const;
  readonly thinkFor: readonly string[];
  private readonly fast: FastEngineSettings;
  private readonly slow: ModelAdapter & { baseUrl: string };
  private readonly timeoutMs: number;

  constructor(fast: FastEngineSettings, slow: ModelAdapter & { baseUrl: string }, timeoutMs: number) {
    this.fast = fast;
    this.slow = slow;
    this.timeoutMs = timeoutMs;
    this.thinkFor = slow.thinkFor ?? [];
    entries.set(this.key, { url: fast.url, model: fast.model });
  }

  private get key(): string {
    return keyOf(this.fast);
  }
  private get resting(): boolean {
    return Date.now() < (restUntil.get(this.key) ?? 0);
  }
  // Who takes the next call. These change when the engine does.
  get id(): string {
    return this.resting ? this.slow.id : "llama-swap";
  }
  get model(): string {
    return this.resting ? this.slow.model : this.fast.model;
  }
  get baseUrl(): string {
    return this.resting ? this.slow.baseUrl : this.fast.url;
  }
  get contextWindow(): number | undefined {
    return this.resting ? this.slow.contextWindow : this.fast.contextWindow;
  }

  async available(): Promise<boolean> {
    if (!this.resting && (await listFastModels(this.fast.url))?.includes(this.fast.model)) return true;
    return this.slow.available();
  }

  /** True when the next call does not have to load the model first. */
  async loaded(): Promise<boolean> {
    return !this.resting && ((await loadedInSwap(this.fast.url)) ?? []).includes(this.fast.model);
  }

  async seesImages(): Promise<boolean> {
    return (await this.slow.seesImages?.()) === true;
  }

  async chat(request: ModelRequest, onDelta?: (delta: string) => void): Promise<ModelResponse> {
    // The faster engine is set up for text only, so a request with a picture goes to the same model in Ollama.
    if (this.resting || request.messages.some((message) => message.images?.length)) return this.slow.chat(request, onDelta);
    assertMaySend({ kind: "local", model: this.fast.model, baseUrl: this.fast.url }, request.messages);
    const done = await holdCard("fast", request.signal);
    let why: string | null;
    try {
      why = await makeRoom(this.fast, this.slow.baseUrl, request.signal);
      if (why === null) return await askSwap(this.fast, request, request.think !== false && this.thinkFor.includes(request.mode), this.timeoutMs, onDelta);
    } catch (error) {
      if (!(error instanceof EngineDownError)) throw error;
      why = error.message;
    } finally {
      done();
    }
    restUntil.set(this.key, Date.now() + FAST_ENGINE_TIMINGS.restMs);
    const minutes = Math.round(FAST_ENGINE_TIMINGS.restMs / 60_000);
    await request.onSwitch?.(`The faster engine can't be used now: ${why}. Going on with ${this.slow.model} in Ollama, and trying the faster one again in ${minutes} minutes.`);
    return this.slow.chat(request, onDelta);
  }
}
