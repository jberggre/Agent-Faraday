// Model gateway: one streaming-shaped interface for local, hosted and demo models.
// The demo model is deterministic and is always labelled "Demo".

import { FastLocalAdapter, fastEngineFor, withOllama } from "./fastEngine.ts";
import { THINKING_MAX_TOKENS, normalizeModelName, thinkingFor } from "./thinking.ts";
import { assertMaySend, isLocalModel, noteOllamaModel } from "./reach.ts";
import { showCapabilities } from "./setup/models.ts";
import type { FarConfig, LocalModelTestResult, OllamaModelInfo, RouteExplanation, RouteName, Workspace } from "@faraday/protocol";
import { modelWindowFor } from "./context.ts";
import type { SecretStore } from "./secrets/secretStore.ts";
import { scrubSecrets } from "./secretScrub.ts";

async function readErrorSnippet(res: Response, maxBytes = 1024): Promise<string> {
  const fallback = `HTTP ${res.status}`;
  const body = res.body;
  if (!body) return fallback;
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (total < maxBytes) {
      const { done, value } = await reader.read();
      if (done || !value) break;
      const take = value.subarray(0, maxBytes - total);
      chunks.push(take);
      total += take.byteLength;
      if (take.byteLength < value.byteLength) break;
    }
  } catch {
    return fallback;
  } finally {
    await reader.cancel().catch(() => undefined);
  }
  const text = Buffer.concat(chunks).toString("utf8").trim();
  return text ? scrubSecrets(text) : fallback;
}

// Looks up a provider key. The adapter passes its secretId (may be undefined) and its env name.
export type KeyLookup = (secretId: string | undefined, envName: string) => string;

export const envKeyLookup: KeyLookup = (_secretId, envName) => process.env[envName] ?? "";

// Secret store first, then the environment variable.
export function storeThenEnv(store: SecretStore): KeyLookup {
  return (secretId, envName) => (secretId ? store.get(secretId) : null) ?? process.env[envName] ?? "";
}

// Providers whose last call came back 401. Keyed by provider id, so two providers on one
// base URL are tracked separately. In memory only: a restart allows one fresh try.
const needsSignInIds = new Set<string>();

export function providerNeedsSignIn(id: string): boolean {
  return needsSignInIds.has(id);
}

export function clearNeedsSignIn(id: string): void {
  needsSignInIds.delete(id);
}

export function markNeedsSignIn(id: string): void {
  needsSignInIds.add(id);
}

export interface ModelToolCall {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
  parseError?: string;
}

export interface ModelToolSpec {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

export interface ModelMessage {
  role: "system" | "user" | "assistant" | "tool";
  content: string;
  toolCalls?: ModelToolCall[];
  toolCallId?: string;
  toolName?: string;
  /** Pictures the owner attached. Only local adapters send them. */
  images?: Array<{ base64: string; mime: string }>;
  /** Stays when old messages are removed to make room. Not sent. */
  keep?: boolean;
}

export interface ModelRequest {
  messages: ModelMessage[];
  tools: ModelToolSpec[];
  workspace: Workspace;
  mode: string;
  privateMode: boolean;
  timeoutMs?: number;
  /** The most the model may write in this reply. Left out: as much as fits. */
  maxTokens?: number;
  /** False: answer without thinking first, whatever is set for the model. */
  think?: boolean;
  /** Told when a local call moves to the other engine, before that one starts. */
  onSwitch?: (text: string) => Promise<void>;
  /** Aborts the request in flight, for example when the owner stops the run. */
  signal?: AbortSignal;
}

export interface ModelResponse {
  text: string;
  toolCalls: ModelToolCall[];
  model: string;
  kind: "local" | "hosted" | "demo";
  tokensIn: number;
  tokensOut: number;
  costUsd: number;
  ttftMs?: number;
  // How long the model spent reading what was new in the request, and writing. Only Ollama reports it.
  readMs?: number;
  writeMs?: number;
  // True when the provider stopped because the output hit its token limit.
  truncated?: boolean;
  /** True when the model was asked to think first. */
  thought?: boolean;
}

export interface ModelAdapter {
  id: string;
  model: string;
  kind: "local" | "hosted" | "demo";
  /** Context window in tokens, when the adapter knows it (local models). */
  contextWindow?: number;
  /** The kinds of task (run modes) it thinks first for (local models). */
  thinkFor?: readonly string[];
  /** True when the next call does not have to load the model first (the faster local engine). */
  loaded?(): Promise<boolean>;
  /** True when the model can be shown pictures. Left out: it cannot. */
  seesImages?(): Promise<boolean>;
  available(): Promise<boolean>;
  chat(request: ModelRequest, onDelta?: (delta: string) => void): Promise<ModelResponse>;
}

export class ModelUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ModelUnavailableError";
  }
}

function lastUserMessage(messages: ModelMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i]?.role === "user") return messages[i]?.content ?? "";
  }
  return "";
}

function countToolResults(messages: ModelMessage[], toolName: string): number {
  return messages.filter((m) => m.role === "tool" && m.toolName === toolName).length;
}

function lastToolResult(messages: ModelMessage[], toolName: string): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m?.role === "tool" && m.toolName === toolName) return m.content;
  }
  return "";
}

/** Said instead of a canned Demo reply. The web page looks for the first sentence. */
export const NO_MODEL_MESSAGE = "No AI model is ready to answer. Start Ollama and choose a model under Settings, then Models.";

// Deterministic demo model: it uses the same tool contract and approval gate as
// a real model. It is useful for first-run learning, tests and offline demos.
export class DemoAdapter implements ModelAdapter {
  readonly id = "demo";
  readonly model = "faraday-demo";
  readonly kind = "demo" as const;

  async available(): Promise<boolean> {
    return true;
  }

  async chat(request: ModelRequest, _onDelta?: (delta: string) => void): Promise<ModelResponse> {
    const prompt = lastUserMessage(request.messages).toLowerCase();
    const hasRead = countToolResults(request.messages, "fs_read") > 0;
    const hasList = countToolResults(request.messages, "fs_list") > 0;
    const hasPatch = countToolResults(request.messages, "fs_patch") > 0;
    const hasWrite = countToolResults(request.messages, "fs_write") > 0;
    const hasCheck = countToolResults(request.messages, "run_check") > 0;
    const hasFetch = countToolResults(request.messages, "web_fetch") > 0;
    const lastUser = [...request.messages].reverse().find((message) => message.role === "user")?.content ?? "";
    const fetchUrl = lastUser.match(/https?:\/\/[^\s<>"')]+/i)?.[0];
    const mode = request.mode;
    const readOnly = mode === "plan" || mode === "review" || mode === "ask";
    const base = { model: this.model, kind: "demo" as const, tokensIn: 0, tokensOut: 0, costUsd: 0 };
    const demo = mode === "review" || prompt.includes("review");
    const hasSubagent = countToolResults(request.messages, "subagent") > 0;
    const hasDelegate = countToolResults(request.messages, "delegate") > 0;

    const call = (name: string, args: Record<string, unknown>): ModelResponse => ({
      ...base,
      text: "",
      toolCalls: [{ id: `demo_call_${Math.random().toString(36).slice(2, 10)}`, name, arguments: args }],
    });

    if (fetchUrl && request.tools.some((tool) => tool.name === "web_fetch")) {
      if (!hasFetch) return call("web_fetch", { url: fetchUrl });
      const fetchResult = lastToolResult(request.messages, "web_fetch");
      return {
        ...base,
        toolCalls: [],
        text: `Fetched page (untrusted web content):\n${clampDemoText(fetchResult, 2200)}`,
      };
    }

    if ((prompt.includes("delegate") || prompt.includes("orchestrat")) && request.tools.some((tool) => tool.name === "delegate")) {
      if (!hasDelegate) {
        const match = prompt.match(/delegate\s+(?:to\s+)?(claude|agy|copilot|opencode|hermes|qwen|codex|gemini)/i);
        const helperId = (match?.[1] ?? "claude").toLowerCase();
        return call("delegate", {
          helperId,
          prompt: "Review the workspace and report concrete findings with file paths and line numbers.",
          mode: prompt.includes("build") ? "build" : "review",
        });
      }
      return {
        ...base,
        toolCalls: [],
        text: `Helper report:\n${clampDemoText(lastToolResult(request.messages, "delegate"), 2400)}`,
      };
    }

    if (prompt.includes("subagent") && request.tools.some((tool) => tool.name === "subagent")) {
      if (!hasSubagent) {
        return call("subagent", { prompt: "List and explain the files in this project.", role: "explore" });
      }
      return {
        ...base,
        toolCalls: [],
        text: `Subagent report:\n${clampDemoText(lastToolResult(request.messages, "subagent"), 2400)}`,
      };
    }

    if (mode === "ask" || mode === "research") {
      if (!hasList && !hasRead) return call("fs_list", {});
      return { ...base, toolCalls: [], text: answerText(prompt, hasList, hasRead) };
    }

    if (demo) {
      if (!hasRead && !hasList) return call("fs_read", { path: "src/calc.mjs" });
      if (!hasList) return call("fs_list", {});
      return {
        ...base,
        toolCalls: [],
        text:
          "Review notes:\n- I read the project files in a read-only state.\n- No edits or commands were allowed in review mode.\n- Check the proposed diff before you apply it.",
      };
    }

    const deniedPatch = lastToolResult(request.messages, "fs_patch");
    if (deniedPatch.includes("NOT APPROVED") || deniedPatch.includes("DENIED")) {
      return {
        ...base,
        toolCalls: [],
        text: "The edit was not approved, so nothing was changed. Tell me if you want a different approach.",
      };
    }

    // Plan mode: read only, then present a plan.
    if (mode === "plan") {
      if (!hasRead && !hasList) return call("fs_read", { path: "src/calc.mjs" });
      return {
        ...base,
        toolCalls: [],
        text: planText(),
      };
    }

    if (prompt.includes("list") || prompt.includes("files") || prompt.includes("what is in") || prompt.includes("explain")) {
      if (!hasList) return call("fs_list", {});
      return { ...base, toolCalls: [], text: answerText(prompt, hasList, hasRead) };
    }

    // The default demo task: fix the failing test in a small JavaScript project.
    if (prompt.includes("fix") || prompt.includes("bug") || prompt.includes("test")) {
      if (readOnly) {
        return {
          ...base,
          toolCalls: [],
          text: "Plan mode is read-only. Switch to Build to edit the file and run the test.",
        };
      }
      if (!hasRead) return call("fs_read", { path: "src/calc.mjs" });
      const readResult = lastToolResult(request.messages, "fs_read");
      if (readResult.includes("not found") || readResult.includes("ENOENT")) {
        return {
          ...base,
          toolCalls: [],
          text: "I could not find src/calc.mjs. Use a project with src/calc.mjs or tell me which file to change.",
        };
      }
      if (!hasPatch) {
        return call("fs_patch", {
          path: "src/calc.mjs",
          oldString: "return a - b;",
          newString: "return a + b;",
        });
      }
      if (!hasCheck) return call("run_check", { command: "node --test", name: "tests" });
      const checkResult = lastToolResult(request.messages, "run_check");
      if (checkResult.includes("NOT APPROVED") || checkResult.includes("DENIED")) {
        return {
          ...base,
          toolCalls: [],
          text: "The edit was saved, but the check was not approved. The change is not verified.",
        };
      }
      const passed = checkResult.includes("exit 0");
      return {
        ...base,
        toolCalls: [],
        text: passed
          ? "Fixed src/calc.mjs. The add function now returns a + b, and the test check passed."
          : "I changed src/calc.mjs, but the check did not pass. Read the check output and fix the cause.",
      };
    }

    if (prompt.includes("write") && prompt.includes("file")) {
      if (readOnly) return { ...base, toolCalls: [], text: "Plan mode is read-only. Switch to Build to write a file." };
      if (!hasWrite) {
        return call("fs_write", { path: "notes.md", content: "# Notes\n\nCreated by Faraday's demo model.\n" });
      }
      return { ...base, toolCalls: [], text: "Wrote notes.md." };
    }

    return {
      ...base,
      toolCalls: [],
      text:
        "I am the built-in Demo model. I can list files, read a file, fix the sample test project (ask me to fix the failing test), and write notes.md. Connect a local or hosted model for open-ended work.",
    };
  }
}

function clampDemoText(text: string, max: number): string {
  if (text.length <= max) return text;
  return `${text.slice(0, max)}\n… (${text.length - max} more characters)`;
}

function answerText(prompt: string, hasList: boolean, hasRead: boolean): string {
  if (hasRead) return "I read src/calc.mjs and the project listing above. Ask me to fix the failing test in Build mode.";
  if (hasList) return "The project files are listed above. Ask me to read one, or ask me to fix the failing test in Build mode.";
  return `I received: "${prompt}". I am the built-in Demo model.`;
}

function planText(): string {
  return [
    "Plan (read-only):",
    "1. Read src/calc.mjs and the test file.",
    "2. Change the add function to use addition.",
    "3. Run node --test and show the result.",
    "4. Review the diff before applying anything.",
  ].join("\n");
}

interface OllamaRawToolCall {
  function?: { name?: string; arguments?: Record<string, unknown> | string };
}

interface OllamaChatData {
  message?: { content?: string; thinking?: string; tool_calls?: OllamaRawToolCall[] };
  prompt_eval_count?: number;
  eval_count?: number;
  /** Nanoseconds. */
  prompt_eval_duration?: number;
  eval_duration?: number;
  done_reason?: string;
  error?: string;
}

export interface OllamaAdapterOptions {
  /** The kinds of task (run modes) this model thinks first for. */
  thinkFor?: readonly string[];
  contextWindow?: number;
  timeoutMs?: number;
}

export async function listOllamaModels(baseUrl: string, timeoutMs = 2500): Promise<OllamaModelInfo[]> {
  const base = baseUrl.replace(/\/$/, "");
  let res: Response;
  try {
    res = await fetch(`${base}/api/tags`, { signal: AbortSignal.timeout(timeoutMs) });
  } catch (error) {
    throw new ModelUnavailableError(`Ollama endpoint did not answer at ${base}: ${error instanceof Error ? error.message : String(error)}`);
  }
  if (!res.ok) throw new ModelUnavailableError(`Ollama returned HTTP ${res.status} at ${base}/api/tags`);
  const data = (await res.json()) as {
    models?: Array<{
      name?: string;
      digest?: string;
      size?: number;
      capabilities?: string[];
      details?: { parameter_size?: string; quantization_level?: string; context_length?: number };
      remote_model?: string;
      remote_host?: string;
    }>;
  };
  for (const model of data.models ?? []) if (typeof model.name === "string") noteOllamaModel(model.name, Boolean(model.remote_model || model.remote_host));
  return (data.models ?? [])
    .filter((model) => typeof model.name === "string" && model.name.length > 0)
    .map((model) => {
      const capabilities = Array.isArray(model.capabilities) ? model.capabilities.filter((c): c is string => typeof c === "string") : [];
      return {
        name: model.name as string,
        digest: typeof model.digest === "string" ? model.digest : undefined,
        size: typeof model.size === "number" ? model.size : 0,
        parameterSize: model.details?.parameter_size,
        quantization: model.details?.quantization_level,
        contextLength: model.details?.context_length,
        capabilities,
        tools: capabilities.includes("tools"),
      };
    });
}

function parseOllamaToolCalls(rawCalls: OllamaRawToolCall[], prefix: string): ModelToolCall[] {
  return rawCalls.map((raw, index) => {
    let args: Record<string, unknown> = {};
    let parseError: string | undefined;
    const rawArgs = raw.function?.arguments;
    if (typeof rawArgs === "string") {
      try {
        const parsed = JSON.parse(rawArgs) as unknown;
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) args = parsed as Record<string, unknown>;
        else parseError = "arguments must be a JSON object";
      } catch {
        parseError = "arguments were not valid JSON";
      }
    } else if (rawArgs && typeof rawArgs === "object" && !Array.isArray(rawArgs)) {
      args = rawArgs as Record<string, unknown>;
    } else if (rawArgs !== undefined) {
      parseError = "arguments must be a JSON object";
    }
    return {
      id: `${prefix}_${index}_${Date.now()}`,
      name: raw.function?.name ?? "unknown",
      arguments: args,
      ...(parseError ? { parseError } : {}),
    };
  });
}

function ollamaMessages(request: ModelRequest): Array<Record<string, unknown>> {
  return request.messages.map((m) => {
    if (m.role === "assistant" && m.toolCalls && m.toolCalls.length > 0) {
      return {
        role: "assistant",
        content: m.content,
        tool_calls: m.toolCalls.map((call) => ({
          function: { name: call.name, arguments: call.arguments },
        })),
      };
    }
    if (m.role === "tool") {
      return { role: "tool", content: m.content, tool_name: m.toolName ?? "tool" };
    }
    return { role: m.role, content: m.content, ...(m.images?.length ? { images: m.images.map((image) => image.base64) } : {}) };
  });
}

function ollamaTimes(data: OllamaChatData): { readMs?: number; writeMs?: number } {
  const ms = (ns: number | undefined) => (typeof ns === "number" ? Math.round(ns / 1e6) : undefined);
  return { readMs: ms(data.prompt_eval_duration), writeMs: ms(data.eval_duration) };
}

const RETRY_DELAYS_MS = [1000, 3000];

function connectionRefused(error: unknown, depth = 0): boolean {
  if (!error || typeof error !== "object" || depth > 3) return false;
  const e = error as { code?: unknown; cause?: unknown; errors?: unknown[] };
  if (e.code === "ECONNREFUSED") return true;
  if (connectionRefused(e.cause, depth + 1)) return true;
  return Array.isArray(e.errors) && e.errors.some((inner) => connectionRefused(inner, depth + 1));
}

// Aborts when the timeout passes or the caller's signal fires, whichever comes first.
export function requestSignal(timeoutMs: number, signal?: AbortSignal): AbortSignal {
  const timeout = AbortSignal.timeout(timeoutMs);
  return signal ? AbortSignal.any([timeout, signal]) : timeout;
}

// Retries a refused connection and HTTP 502/503 after 1 s and 3 s. Only response headers are checked,
// so no streamed bytes exist yet when a retry happens. timeoutMs bounds all attempts together.
async function fetchWithRetry(url: string, init: RequestInit, timeoutMs: number, signal?: AbortSignal): Promise<Response> {
  const deadline = Date.now() + timeoutMs;
  for (let attempt = 0; ; attempt++) {
    const delay = RETRY_DELAYS_MS[attempt];
    const canRetry = delay !== undefined && Date.now() + delay < deadline;
    let res: Response;
    try {
      res = await fetch(url, { ...init, signal: requestSignal(Math.max(1, deadline - Date.now()), signal) });
    } catch (error) {
      if (!canRetry || !connectionRefused(error)) throw error;
      await new Promise((resolvePromise) => setTimeout(resolvePromise, delay));
      continue;
    }
    if (!canRetry || (res.status !== 502 && res.status !== 503)) return res;
    await res.body?.cancel().catch(() => undefined);
    await new Promise((resolvePromise) => setTimeout(resolvePromise, delay));
  }
}

export class OllamaAdapter implements ModelAdapter {
  readonly id = "ollama";
  readonly model: string;
  readonly kind = "local" as const;
  readonly baseUrl: string;
  readonly thinkFor: readonly string[];
  readonly contextWindow: number;
  readonly timeoutMs: number;

  constructor(baseUrl: string, model: string, options: OllamaAdapterOptions = {}) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.model = model;
    this.thinkFor = options.thinkFor ?? [];
    this.contextWindow = options.contextWindow ?? 32_768;
    this.timeoutMs = options.timeoutMs ?? 180_000;
  }

  async available(): Promise<boolean> {
    try {
      const models = await listOllamaModels(this.baseUrl, 1200);
      const wanted = normalizeModelName(this.model);
      return models.some((model) => normalizeModelName(model.name) === wanted);
    } catch {
      return false;
    }
  }

  async seesImages(): Promise<boolean> {
    return (await showCapabilities(this.baseUrl, this.model, 2500))?.includes("vision") === true;
  }

  private async post(body: Record<string, unknown>, timeoutMs: number, signal?: AbortSignal): Promise<Response> {
    const send = async (payload: Record<string, unknown>): Promise<Response> => {
      try {
        return await fetchWithRetry(
          `${this.baseUrl}/api/chat`,
          { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) },
          timeoutMs,
          signal,
        );
      } catch (error) {
        throw new ModelUnavailableError(`Ollama request failed: ${error instanceof Error ? error.message : String(error)}`);
      }
    };
    let res = await send(body);
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      // Some models do not accept the think flag. Retry once without it.
      if (res.status === 400 && "think" in body && /think/i.test(text)) {
        const retryBody = { ...body };
        delete retryBody.think;
        res = await send(retryBody);
        if (res.ok) return res;
        const retryText = await res.text().catch(() => "");
        throw new ModelUnavailableError(`Ollama returned HTTP ${res.status}: ${retryText.slice(0, 300)}`);
      }
      throw new ModelUnavailableError(`Ollama returned HTTP ${res.status}: ${text.slice(0, 300)}`);
    }
    return res;
  }

  async chat(request: ModelRequest, onDelta?: (delta: string) => void): Promise<ModelResponse> {
    assertMaySend(this, request.messages);
    return withOllama(request.signal, () => this.ask(request, onDelta), this.model);
  }

  private async ask(request: ModelRequest, onDelta?: (delta: string) => void): Promise<ModelResponse> {
    const messages = ollamaMessages(request);
    const think = request.think !== false && this.thinkFor.includes(request.mode);
    const maxTokens = think ? Math.min(THINKING_MAX_TOKENS, request.maxTokens ?? THINKING_MAX_TOKENS) : request.maxTokens;
    const baseBody: Record<string, unknown> = {
      model: this.model,
      messages,
      tools: request.tools.map((tool) => ({
        type: "function",
        function: { name: tool.name, description: tool.description, parameters: tool.parameters },
      })),
      think,
      options: { temperature: 0.1, num_ctx: this.contextWindow, ...(maxTokens ? { num_predict: maxTokens } : {}) },
    };
    const timeoutMs = request.timeoutMs ?? this.timeoutMs;
    const started = Date.now();

    if (!onDelta) {
      const res = await this.post({ ...baseBody, stream: false }, timeoutMs, request.signal);
      const data = (await res.json()) as OllamaChatData;
      if (data.error) throw new ModelUnavailableError(`Ollama error: ${data.error}`);
      return {
        text: data.message?.content ?? "",
        toolCalls: parseOllamaToolCalls(data.message?.tool_calls ?? [], "ollama_call"),
        model: this.model,
        kind: "local",
        tokensIn: data.prompt_eval_count ?? 0,
        tokensOut: data.eval_count ?? 0,
        costUsd: 0,
        ttftMs: Date.now() - started,
        ...ollamaTimes(data),
        truncated: data.done_reason === "length",
        ...(think ? { thought: true } : {}),
      };
    }

    const res = await this.post({ ...baseBody, stream: true }, timeoutMs, request.signal);
    const reader = res.body?.getReader();
    if (!reader) throw new ModelUnavailableError("Ollama returned an empty stream.");
    const decoder = new TextDecoder();
    let buffer = "";
    let text = "";
    let ttftMs: number | undefined;
    let tokensIn = 0;
    let tokensOut = 0;
    let doneReason: string | undefined;
    let times: ReturnType<typeof ollamaTimes> = {};
    const rawCalls: OllamaRawToolCall[] = [];

    const consumeLine = (line: string): void => {
      const trimmed = line.trim();
      if (!trimmed) return;
      let chunk: OllamaChatData;
      try {
        chunk = JSON.parse(trimmed) as OllamaChatData;
      } catch {
        return;
      }
      if (chunk.error) throw new ModelUnavailableError(`Ollama error: ${chunk.error}`);
      const content = chunk.message?.content ?? "";
      if (content) {
        if (ttftMs === undefined) ttftMs = Date.now() - started;
        text += content;
        onDelta(content);
      }
      if (chunk.message?.tool_calls?.length) rawCalls.push(...chunk.message.tool_calls);
      if (typeof chunk.prompt_eval_count === "number") tokensIn = chunk.prompt_eval_count;
      if (typeof chunk.eval_count === "number") tokensOut = chunk.eval_count;
      if (chunk.done_reason) doneReason = chunk.done_reason;
      if (chunk.eval_duration !== undefined || chunk.prompt_eval_duration !== undefined) times = ollamaTimes(chunk);
    };

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index = buffer.indexOf("\n");
      while (index >= 0) {
        consumeLine(buffer.slice(0, index));
        buffer = buffer.slice(index + 1);
        index = buffer.indexOf("\n");
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) consumeLine(buffer);

    return {
      text,
      toolCalls: parseOllamaToolCalls(rawCalls, "ollama_call"),
      model: this.model,
      kind: "local",
      tokensIn,
      tokensOut,
      costUsd: 0,
      ttftMs: ttftMs ?? Date.now() - started,
      ...times,
      truncated: doneReason === "length",
      ...(think ? { thought: true } : {}),
    };
  }
}

export async function probeOllamaModel(
  baseUrl: string,
  model: string,
  options: OllamaAdapterOptions = {},
): Promise<LocalModelTestResult> {
  const started = Date.now();
  const base = baseUrl.replace(/\/$/, "");
  let models: OllamaModelInfo[];
  try {
    models = await listOllamaModels(base, 2500);
  } catch (error) {
    return { ok: false, model, detail: error instanceof Error ? error.message : String(error), latencyMs: Date.now() - started };
  }
  const wanted = normalizeModelName(model);
  const info = models.find((entry) => normalizeModelName(entry.name) === wanted);
  if (!info) {
    return {
      ok: false,
      model,
      detail: `Model ${model} is not installed in Ollama at ${base}. Installed: ${models.map((m) => m.name).join(", ") || "none"}.`,
      latencyMs: Date.now() - started,
    };
  }
  if (!info.tools) {
    return {
      ok: false,
      model,
      detail: `Model ${model} is installed but does not report the tools capability.`,
      latencyMs: Date.now() - started,
    };
  }
  const body: Record<string, unknown> = {
    model,
    stream: false,
    think: false,
    messages: [
      {
        role: "user",
        content: "Call the lookup_count tool with value 7. Do not answer in text. Return only the tool call.",
      },
    ],
    tools: [
      {
        type: "function",
        function: {
          name: "lookup_count",
          description: "Return a count for a value.",
          parameters: {
            type: "object",
            properties: { value: { type: "number" } },
            required: ["value"],
          },
        },
      },
    ],
    options: { temperature: 0, num_ctx: 4096 },
  };
  const timeoutMs = options.timeoutMs ?? 60_000;
  let lastDetail = "Ollama did not return a tool call.";
  for (let attempt = 0; attempt < 2; attempt++) {
    let res: Response;
    try {
      res = await fetch(`${base}/api/chat`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(timeoutMs),
      });
    } catch (error) {
      return { ok: false, model, detail: `Ollama request failed: ${error instanceof Error ? error.message : String(error)}`, latencyMs: Date.now() - started };
    }
    if (!res.ok) {
      const text = await res.text().catch(() => "");
      if (res.status === 400 && "think" in body && /think/i.test(text)) {
        delete body.think;
        attempt--;
        continue;
      }
      return { ok: false, model, detail: `Ollama returned HTTP ${res.status}: ${text.slice(0, 200)}`, latencyMs: Date.now() - started };
    }
    const data = (await res.json()) as OllamaChatData;
    const calls = parseOllamaToolCalls(data.message?.tool_calls ?? [], "probe");
    const call = calls.find((entry) => entry.name === "lookup_count");
    const value = call?.arguments.value;
    if (call && (value === 7 || value === "7")) {
      return {
        ok: true,
        model,
        detail: `Tool call passed: lookup_count({ value: 7 }) in ${Date.now() - started} ms.`,
        latencyMs: Date.now() - started,
        toolCall: { name: call.name, arguments: call.arguments },
        tokensIn: data.prompt_eval_count ?? 0,
        tokensOut: data.eval_count ?? 0,
      };
    }
    lastDetail = call
      ? `Model called lookup_count with unexpected arguments: ${JSON.stringify(call.arguments)}.`
      : `Model answered without a tool call: ${(data.message?.content ?? "").slice(0, 160) || "(empty)"} .`;
  }
  return { ok: false, model, detail: lastDetail, latencyMs: Date.now() - started };
}

/** One hosted call as the usage ledger learns from it: ids, status, response headers and token counts. Never the request or key. */
export interface ProviderCallInfo {
  providerId: string;
  model: string;
  status: number;
  headers: Headers;
  responseId?: string;
  tokensIn?: number;
  tokensOut?: number;
  errorText?: string;
}

export type ProviderCallObserver = (info: ProviderCallInfo) => void;

// The one place hosted calls are reported. A 401 is not reported, and an observer that throws is ignored.
function reportProviderCall(observer: ProviderCallObserver | undefined, info: ProviderCallInfo): void {
  if (!observer || info.status === 401) return;
  try {
    observer(info);
  } catch {
    // Usage learning never breaks a model call.
  }
}

export class OpenAiCompatibleAdapter implements ModelAdapter {
  readonly id: string;
  readonly model: string;
  readonly kind = "hosted" as const;
  readonly baseUrl: string;
  readonly apiKeyEnv: string;
  readonly secretId: string | undefined;
  private readonly keyFor: KeyLookup;
  private readonly observer: ProviderCallObserver | undefined;

  constructor(id: string, baseUrl: string, model: string, apiKeyEnv: string, secretId?: string, keyFor: KeyLookup = envKeyLookup, observer?: ProviderCallObserver) {
    this.id = id;
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.model = model;
    this.apiKeyEnv = apiKeyEnv;
    this.secretId = secretId;
    this.keyFor = keyFor;
    this.observer = observer;
  }

  private apiKey(): string {
    return this.keyFor(this.secretId, this.apiKeyEnv);
  }

  async available(): Promise<boolean> {
    if (needsSignInIds.has(this.id)) return false;
    return this.apiKey().length > 0;
  }

  async chat(request: ModelRequest, _onDelta?: (delta: string) => void): Promise<ModelResponse> {
    assertMaySend(this, request.messages);
    if (needsSignInIds.has(this.id)) throw new ModelUnavailableError(`${this.id} needs sign-in`);
    const key = this.apiKey();
    if (!key) throw new ModelUnavailableError(`${this.apiKeyEnv} is not set`);
    const messages = request.messages.map((m) => {
      if (m.role === "assistant" && m.toolCalls && m.toolCalls.length > 0) {
        return {
          role: "assistant",
          content: m.content || null,
          tool_calls: m.toolCalls.map((call) => ({
            id: call.id,
            type: "function",
            function: { name: call.name, arguments: JSON.stringify(call.arguments) },
          })),
        };
      }
      if (m.role === "tool") {
        return { role: "tool", tool_call_id: m.toolCallId ?? m.toolName ?? "tool", content: m.content };
      }
      return { role: m.role, content: m.content };
    });
    let res: Response;
    try {
      res = await fetchWithRetry(
        `${this.baseUrl}/chat/completions`,
        {
          method: "POST",
          headers: { "content-type": "application/json", authorization: `Bearer ${key}` },
          body: JSON.stringify({
            model: this.model,
            messages,
            tools: request.tools.map((tool) => ({
              type: "function",
              function: { name: tool.name, description: tool.description, parameters: tool.parameters },
            })),
            temperature: 0.1,
            ...(request.maxTokens ? { max_tokens: request.maxTokens } : {}),
          }),
        },
        request.timeoutMs ?? 120_000,
        request.signal,
      );
    } catch (error) {
      throw new ModelUnavailableError(`Hosted request failed: ${error instanceof Error ? error.message : String(error)}`);
    }
    if (res.status === 401) {
      await res.body?.cancel().catch(() => undefined);
      needsSignInIds.add(this.id);
      throw new ModelUnavailableError(`${this.id} needs sign-in (HTTP 401)`);
    }
    if (!res.ok) {
      const errorText = await readErrorSnippet(res);
      reportProviderCall(this.observer, { providerId: this.id, model: this.model, status: res.status, headers: res.headers, errorText });
      throw new ModelUnavailableError(`Hosted provider returned HTTP ${res.status}`);
    }
    const data = (await res.json()) as {
      id?: string;
      choices?: Array<{ finish_reason?: string | null; message?: { content?: string | null; tool_calls?: Array<{ id?: string; function?: { name?: string; arguments?: string } }> } }>;
      usage?: { prompt_tokens?: number; completion_tokens?: number };
    };
    const message = data.choices?.[0]?.message;
    const truncated = data.choices?.[0]?.finish_reason === "length";
    const toolCalls: ModelToolCall[] = (message?.tool_calls ?? []).map((raw, index) => {
      let args: Record<string, unknown> = {};
      try {
        args = JSON.parse(raw.function?.arguments ?? "{}") as Record<string, unknown>;
      } catch {
        args = {};
      }
      return { id: raw.id ?? `hosted_call_${index}`, name: raw.function?.name ?? "unknown", arguments: args };
    });
    const tokensIn = data.usage?.prompt_tokens ?? 0;
    const tokensOut = data.usage?.completion_tokens ?? 0;
    reportProviderCall(this.observer, { providerId: this.id, model: this.model, status: res.status, headers: res.headers, responseId: data.id, tokensIn, tokensOut });
    return {
      text: message?.content ?? "",
      toolCalls,
      model: this.model,
      kind: "hosted",
      tokensIn,
      tokensOut,
      costUsd: Math.round(((tokensIn * 2.5 + tokensOut * 10) / 1_000_000) * 10_000) / 10_000,
      truncated,
    };
  }
}

interface AnthropicBlock {
  type: string;
  text?: string;
  id?: string;
  name?: string;
  input?: Record<string, unknown>;
  tool_use_id?: string;
  content?: string;
}

function anthropicMessages(messages: ModelMessage[]): Array<{ role: "user" | "assistant"; content: string | AnthropicBlock[] }> {
  const out: Array<{ role: "user" | "assistant"; content: string | AnthropicBlock[] }> = [];
  for (const message of messages) {
    if (message.role === "system") continue;
    if (message.role === "assistant") {
      if (message.toolCalls && message.toolCalls.length > 0) {
        const blocks: AnthropicBlock[] = [];
        if (message.content) blocks.push({ type: "text", text: message.content });
        for (const call of message.toolCalls) {
          blocks.push({ type: "tool_use", id: call.id, name: call.name, input: call.arguments });
        }
        out.push({ role: "assistant", content: blocks });
      } else {
        out.push({ role: "assistant", content: message.content });
      }
      continue;
    }
    if (message.role === "tool") {
      const block: AnthropicBlock = {
        type: "tool_result",
        tool_use_id: message.toolCallId ?? message.toolName ?? "tool",
        content: message.content,
      };
      const last = out[out.length - 1];
      if (last && last.role === "user" && Array.isArray(last.content) && last.content.every((item) => item.type === "tool_result")) {
        last.content.push(block);
      } else {
        out.push({ role: "user", content: [block] });
      }
      continue;
    }
    const last = out[out.length - 1];
    if (last && last.role === "user" && Array.isArray(last.content)) {
      last.content.push({ type: "text", text: message.content });
    } else if (last && last.role === "user" && typeof last.content === "string") {
      last.content = `${last.content}\n\n${message.content}`;
    } else {
      out.push({ role: "user", content: message.content });
    }
  }
  return out;
}

export class AnthropicAdapter implements ModelAdapter {
  readonly id: string;
  readonly model: string;
  readonly kind = "hosted" as const;
  readonly baseUrl: string;
  readonly apiKeyEnv: string;
  readonly secretId: string | undefined;
  private readonly keyFor: KeyLookup;
  private readonly observer: ProviderCallObserver | undefined;

  constructor(id: string, baseUrl: string, model: string, apiKeyEnv: string, secretId?: string, keyFor: KeyLookup = envKeyLookup, observer?: ProviderCallObserver) {
    this.id = id;
    this.baseUrl = baseUrl.replace(/\/$/, "");
    this.model = model;
    this.apiKeyEnv = apiKeyEnv;
    this.secretId = secretId;
    this.keyFor = keyFor;
    this.observer = observer;
  }

  private apiKey(): string {
    return this.keyFor(this.secretId, this.apiKeyEnv);
  }

  async available(): Promise<boolean> {
    if (needsSignInIds.has(this.id)) return false;
    return this.apiKey().length > 0;
  }

  async chat(request: ModelRequest, _onDelta?: (delta: string) => void): Promise<ModelResponse> {
    assertMaySend(this, request.messages);
    if (needsSignInIds.has(this.id)) throw new ModelUnavailableError(`${this.id} needs sign-in`);
    const key = this.apiKey();
    if (!key) throw new ModelUnavailableError(`${this.apiKeyEnv} is not set`);
    const system = request.messages.filter((m) => m.role === "system").map((m) => m.content).join("\n\n");
    const messages = anthropicMessages(request.messages);
    const body: Record<string, unknown> = {
      model: this.model,
      max_tokens: 8192,
      system,
      messages,
    };
    if (request.tools.length > 0) {
      body.tools = request.tools.map((tool) => ({
        name: tool.name,
        description: tool.description,
        input_schema: tool.parameters,
      }));
    }
    let res: Response;
    try {
      res = await fetch(`${this.baseUrl}/messages`, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-api-key": key,
          "anthropic-version": "2023-06-01",
        },
        body: JSON.stringify(body),
        signal: requestSignal(request.timeoutMs ?? 120_000, request.signal),
      });
    } catch (error) {
      throw new ModelUnavailableError(`Anthropic request failed: ${error instanceof Error ? error.message : String(error)}`);
    }
    if (res.status === 401) {
      await res.body?.cancel().catch(() => undefined);
      needsSignInIds.add(this.id);
      throw new ModelUnavailableError(`${this.id} needs sign-in (HTTP 401)`);
    }
    if (!res.ok) {
      const errorText = await readErrorSnippet(res);
      reportProviderCall(this.observer, { providerId: this.id, model: this.model, status: res.status, headers: res.headers, errorText });
      throw new ModelUnavailableError(`Anthropic returned HTTP ${res.status}`);
    }
    const data = (await res.json()) as {
      id?: string;
      content?: AnthropicBlock[];
      stop_reason?: string | null;
      usage?: { input_tokens?: number; output_tokens?: number };
    };
    const blocks = data.content ?? [];
    const text = blocks.filter((b) => b.type === "text").map((b) => b.text ?? "").join("");
    const toolCalls: ModelToolCall[] = blocks
      .filter((b) => b.type === "tool_use")
      .map((b, index) => ({
        id: b.id ?? `anthropic_call_${index}_${Date.now()}`,
        name: b.name ?? "unknown",
        arguments: b.input && typeof b.input === "object" ? b.input : {},
      }));
    const tokensIn = data.usage?.input_tokens ?? 0;
    const tokensOut = data.usage?.output_tokens ?? 0;
    reportProviderCall(this.observer, { providerId: this.id, model: this.model, status: res.status, headers: res.headers, responseId: data.id, tokensIn, tokensOut });
    return {
      text,
      toolCalls,
      model: this.model,
      kind: "hosted",
      tokensIn,
      tokensOut,
      costUsd: Math.round(((tokensIn * 3 + tokensOut * 15) / 1_000_000) * 10_000) / 10_000,
      truncated: data.stop_reason === "max_tokens",
    };
  }
}

export interface GatewayDeps {
  config: FarConfig;
  onMetric?: (response: ModelResponse, durationMs: number) => void;
  /** Key lookup for hosted providers. Defaults to the environment only. */
  keyFor?: KeyLookup;
  /** Optional usage observer for hosted calls. Unset by default; the daemon sets it only under a ledger flag. */
  onProviderCall?: ProviderCallObserver;
}

export interface ResolvedModel {
  adapter: ModelAdapter;
  explanation: RouteExplanation;
  modelWindow?: number;
}

/** The owner's main local model: on the faster engine when that is set up for it, otherwise in Ollama. */
export function mainLocalAdapter(models: FarConfig["models"]): OllamaAdapter | FastLocalAdapter {
  const ollama = new OllamaAdapter(models.ollamaUrl, models.localModel, {
    thinkFor: thinkingFor(models, models.localModel),
    contextWindow: models.localContextWindow,
    timeoutMs: models.localTimeoutMs,
  });
  const fast = fastEngineFor(models, models.localModel);
  // The faster engine hands calls back to Ollama, so it is only used when Ollama is on this computer too.
  return fast && isLocalModel(ollama) ? new FastLocalAdapter(fast, ollama, models.localTimeoutMs) : ollama;
}

/** Context size for a local model asked for by name. */
const NAMED_WINDOW = 32_768;

export class ModelGateway {
  readonly deps: GatewayDeps;
  private localProbe: { at: number; available: boolean } | null = null;

  constructor(deps: GatewayDeps) {
    this.deps = deps;
  }

  demo(): DemoAdapter {
    return new DemoAdapter();
  }

  private localAdapter(): OllamaAdapter | FastLocalAdapter {
    return mainLocalAdapter(this.deps.config.models);
  }

  private namedAdapter(model: string): OllamaAdapter {
    const models = this.deps.config.models;
    // The set window was chosen for the set model. Another one gets the size it was tested with.
    return new OllamaAdapter(models.ollamaUrl, model, { thinkFor: thinkingFor(models, model), contextWindow: NAMED_WINDOW, timeoutMs: models.localTimeoutMs });
  }

  private async localAvailable(): Promise<boolean> {
    const now = Date.now();
    if (this.localProbe && now - this.localProbe.at < 10_000) return this.localProbe.available;
    const ok = await this.localAdapter().available();
    this.localProbe = { at: now, available: ok };
    return ok;
  }

  invalidateLocalProbe(): void {
    this.localProbe = null;
  }

  private hostedAdapters(): ModelAdapter[] {
    const observer = this.deps.onProviderCall;
    return this.deps.config.models.providers.map((provider) =>
      provider.kind === "anthropic"
        ? new AnthropicAdapter(provider.id, provider.baseUrl, provider.model, provider.apiKeyEnv, provider.secretId, this.deps.keyFor ?? envKeyLookup, observer)
        : new OpenAiCompatibleAdapter(provider.id, provider.baseUrl, provider.model, provider.apiKeyEnv, provider.secretId, this.deps.keyFor ?? envKeyLookup, observer),
    );
  }

  /** `prefer` names a local model to use on the private route, whatever the owner's main model is. Without it installed, the main one is used. */
  /** True when only the built-in Demo model could answer and nobody asked for it. */
  isUnaskedDemo(resolved: ResolvedModel, allowDemo = false): boolean {
    return resolved.explanation.kind === "demo" && !allowDemo && process.env.FARADAY_FORCE_DEMO !== "1";
  }

  async resolve(route: RouteName, privateMode: boolean, prefer?: string): Promise<ResolvedModel> {
    const demo = this.demo();
    if (process.env.FARADAY_FORCE_DEMO === "1") {
      return {
        adapter: demo,
        explanation: {
          route,
          chosen: demo.model,
          kind: "demo",
          reason: "FARADAY_FORCE_DEMO=1 is set, so the offline Demo model is used for this turn.",
          private: true,
        },
      };
    }
    if (prefer && (privateMode || route === "private")) {
      const named = this.namedAdapter(prefer);
      if (isLocalModel(named) && (await named.available())) {
        return {
          adapter: named,
          modelWindow: named.contextWindow,
          explanation: { route: "private", chosen: named.model, kind: "local", reason: `Faraday's helper always uses ${named.model}, on this computer.`, private: true },
        };
      }
    }
    const localOk = await this.localAvailable();
    const local = this.localAdapter();
    const localWindow = local.contextWindow ?? this.deps.config.models.localContextWindow;
    const hosted = this.hostedAdapters();
    const hostedAvailable: ModelAdapter[] = [];
    for (const candidate of hosted) {
      if (await candidate.available()) hostedAvailable.push(candidate);
    }

    // The settings can point the "local" model at another machine or at an Ollama cloud model.
    const staysHere = isLocalModel(local);

    if (privateMode || route === "private") {
      if (localOk && staysHere) {
        return {
          adapter: local,
          modelWindow: localWindow,
          explanation: { route: "private", chosen: local.model, kind: "local", reason: "Private uses only a loopback model.", private: true },
        };
      }
      return {
        adapter: demo,
        modelWindow: 32_768,
        explanation: { route: "private", chosen: demo.model, kind: "demo", reason: "No loopback model answered, so the offline Demo model is used. Nothing leaves this machine.", private: true },
      };
    }

    if (route === "deep") {
      const pick = hostedAvailable[0];
      if (pick) {
        return {
          adapter: pick,
          modelWindow: modelWindowFor(pick.model),
          explanation: { route, chosen: pick.model, kind: "hosted", reason: "Deep think prefers a hosted model you configured. Cloud Fence checks the prompt first.", private: false },
        };
      }
      if (localOk) {
        return {
          adapter: local,
          modelWindow: localWindow,
          explanation: { route, chosen: local.model, kind: "local", reason: "No hosted provider key is configured, so the local model is used.", private: staysHere },
        };
      }
      return {
        adapter: demo,
        modelWindow: 32_768,
        explanation: { route, chosen: demo.model, kind: "demo", reason: "No hosted key or local model is available, so the built-in Demo model is used.", private: true },
      };
    }

    if (route === "fast") {
      if (localOk) {
        return {
          adapter: local,
          modelWindow: localWindow,
          explanation: { route, chosen: local.model, kind: "local", reason: staysHere ? "Fast uses the local model on this machine." : "Fast uses your Ollama model, which runs on another machine. Privacy checks apply.", private: staysHere },
        };
      }
      return {
        adapter: demo,
        modelWindow: 32_768,
        explanation: { route, chosen: demo.model, kind: "demo", reason: "No local model answered, so the offline Demo model is used.", private: true },
      };
    }

    // Auto: local first, hosted only when no local model is present.
    if (localOk) {
      return {
        adapter: local,
        modelWindow: localWindow,
        explanation: { route, chosen: local.model, kind: "local", reason: staysHere ? "Auto found a local model and keeps the work on this machine." : "Auto uses your Ollama model, which runs on another machine. Privacy checks apply.", private: staysHere },
      };
    }
    const hostedPick = hostedAvailable[0];
    if (hostedPick) {
      return {
        adapter: hostedPick,
        modelWindow: modelWindowFor(hostedPick.model),
        explanation: { route, chosen: hostedPick.model, kind: "hosted", reason: "No local model answered. Auto uses your configured hosted provider after Cloud Fence.", private: false },
      };
    }
    return {
      adapter: demo,
      modelWindow: 32_768,
      explanation: { route, chosen: demo.model, kind: "demo", reason: "No local model or hosted key is configured, so the built-in Demo model is used.", private: true },
    };
  }

  async routes(privateMode = false): Promise<RouteExplanation[]> {
    const out: RouteExplanation[] = [];
    for (const route of ["auto", "deep", "fast", "private"] as const) {
      out.push((await this.resolve(route, privateMode)).explanation);
    }
    return out;
  }
}
