// ACP step runner: one agent subprocess per step, JSON-RPC 2.0 over newline-delimited stdio.
// The process is started through an injected spawner, so this module never imports child_process.
// Permissions: every agent request goes to askPermission. The agent's kind hint never approves
// anything; only an answer of exactly "allow_once" approves, anything else rejects.
// The client advertises no file-system and no terminal capability.
import type { RoutedStep } from "@faraday/protocol";
import {
  classifyMessage,
  createLineParser,
  encodeMessage,
  makeError,
  makeNotification,
  makeRequest,
  makeResult,
  type JsonRpcId,
  type JsonRpcMessage,
} from "../jsonRpc.ts";
import { ACP_COMMANDS } from "./commands.ts";
import { scrubSecrets } from "../secretScrub.ts";

import type { StepOutcome } from "../planner/dispatchPlan.ts";

// The one StepOutcome is dispatchPlan's; it is re-exported here for ACP callers.
export type { StepOutcome };

export type AcpReason =
  | "stopped"
  | "timeout"
  | "needs-sign-in"
  | "crashed"
  | "protocol"
  | "agent-error"
  | "spawn-failed"
  | "no-command";

/** The outcome of one ACP step: the shared StepOutcome plus the text the agent streamed. */
export type AcpOutcome = StepOutcome & { text: string; reason?: AcpReason };

/** Maps an ACP outcome into the shared StepOutcome: streamed text becomes the artifact, the reason becomes detail. */
export function toStepOutcome(o: AcpOutcome): StepOutcome {
  const out: StepOutcome = { ok: o.ok, kind: o.kind };
  if (o.resetAt !== undefined) out.resetAt = o.resetAt;
  if (o.reason !== undefined) out.detail = o.reason;
  const artifact = o.artifact ?? (o.text !== "" ? o.text : undefined);
  if (artifact !== undefined) out.artifact = artifact;
  return out;
}

export interface AcpProcess {
  send(data: string): void;
  onStdout(cb: (chunk: Uint8Array | string) => void): void;
  onStderr(cb: (chunk: Uint8Array | string) => void): void;
  onExit(cb: (code: number | null) => void): void;
  kill(): void;
}

export interface AcpSpawnSpec {
  command: string;
  args: string[];
  cwd: string;
}

export type AcpSpawner = (spec: AcpSpawnSpec) => AcpProcess;

export type PermissionAnswer = "allow_once" | "reject_once";

export interface AcpLimits {
  initMs: number;
  sessionMs: number;
  promptMs: number;
  cancelGraceMs: number;
}

export interface AcpDeps {
  spawn: AcpSpawner;
  askPermission: (req: { tool: string; detail: string }) => Promise<PermissionAnswer>;
  cwd: string;
  signal?: AbortSignal;
  limits?: Partial<AcpLimits>;
}

const DEFAULT_LIMITS: AcpLimits = { initMs: 10000, sessionMs: 10000, promptMs: 600000, cancelGraceMs: 3000 };
const PROTOCOL_VERSION = 1;
const CLIENT_INFO = { name: "faraday", version: "2" };
const CLIENT_CAPABILITIES = { fs: { readTextFile: false, writeTextFile: false }, terminal: false };
const METHOD_NOT_FOUND = -32601;
const AUTH_REQUIRED = -32000;
const MAX_TEXT_CHARS = 200000;
const MAX_STDERR_CHARS = 2000;
const DETAIL_CAP = 500;

class StepFailure extends Error {
  reason: AcpReason;
  detail: string;
  constructor(reason: AcpReason, detail = "") {
    super(reason);
    this.reason = reason;
    this.detail = detail;
  }
}

interface Waiter {
  resolve(msg: JsonRpcMessage): void;
  reject(reason: AcpReason): void;
}

function chunkText(params: unknown): string {
  const update = (params as { update?: { sessionUpdate?: unknown; content?: { type?: unknown; text?: unknown } } })
    ?.update;
  if (update?.sessionUpdate !== "agent_message_chunk") return "";
  const content = update.content;
  if (content?.type !== "text" || typeof content.text !== "string") return "";
  return content.text;
}

function checkReply(msg: JsonRpcMessage): JsonRpcMessage {
  if (!("error" in msg)) return msg;
  const err = msg.error as { code?: unknown; message?: unknown } | undefined;
  const code = err?.code;
  const message = typeof err?.message === "string" ? scrubSecrets(err.message).slice(0, DETAIL_CAP) : "";
  throw new StepFailure(code === AUTH_REQUIRED ? "needs-sign-in" : "agent-error", message);
}

function isOption(value: unknown): value is { optionId: string; kind: string } {
  if (typeof value !== "object" || value === null) return false;
  const opt = value as { optionId?: unknown; kind?: unknown };
  return typeof opt.optionId === "string" && typeof opt.kind === "string";
}

function outcomeOf(stopReason: unknown, text: string): AcpOutcome {
  switch (stopReason) {
    case "end_turn":
      return { ok: true, kind: "done", text };
    case "refusal":
      return { ok: false, kind: "refusal", text };
    case "cancelled":
      return { ok: false, kind: "error", reason: "stopped", text };
    default:
      return { ok: false, kind: "error", reason: "agent-error", text };
  }
}

export async function runAcpStep(step: RoutedStep, prompt: string, deps: AcpDeps): Promise<AcpOutcome> {
  const limits: AcpLimits = { ...DEFAULT_LIMITS, ...deps.limits };
  let text = "";
  let stderr = "";
  const fail = (reason: AcpReason): AcpOutcome => ({ ok: false, kind: "error", reason, text });
  const entry = Object.prototype.hasOwnProperty.call(ACP_COMMANDS, step.provider)
    ? ACP_COMMANDS[step.provider]
    : undefined;
  if (entry === undefined) return fail("no-command");
  if (deps.signal?.aborted) return fail("stopped");

  let proc: AcpProcess;
  try {
    proc = deps.spawn({ command: entry.command, args: [...entry.args], cwd: deps.cwd });
  } catch {
    return fail("spawn-failed");
  }

  let finished = false;
  let nextId = 1;
  let sessionId = "";
  let promptId: JsonRpcId | null = null;
  let graceTimer: ReturnType<typeof setTimeout> | undefined;
  const pending = new Map<JsonRpcId, Waiter>();

  const write = (msg: JsonRpcMessage): void => {
    if (!finished) proc.send(encodeMessage(msg));
  };

  const rejectAll = (reason: AcpReason): void => {
    const waiters = [...pending.values()];
    pending.clear();
    for (const waiter of waiters) waiter.reject(reason);
  };

  const request = (method: string, params: unknown, ms: number): Promise<JsonRpcMessage> => {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new StepFailure("timeout"));
      }, ms);
      pending.set(id, {
        resolve: (msg) => {
          clearTimeout(timer);
          resolve(msg);
        },
        reject: (reason) => {
          clearTimeout(timer);
          reject(new StepFailure(reason));
        },
      });
      write(makeRequest(id, method, params));
    });
  };

  const permissionReply = async (params: unknown): Promise<unknown> => {
    const p = (params ?? {}) as { toolCall?: { title?: unknown; rawInput?: unknown }; options?: unknown };
    const options = Array.isArray(p.options) ? p.options.filter(isOption) : [];
    const tool = typeof p.toolCall?.title === "string" ? p.toolCall.title.slice(0, DETAIL_CAP) : "Tool request";
    const detail = JSON.stringify(p.toolCall?.rawInput ?? {}).slice(0, DETAIL_CAP);
    let answer: unknown;
    try {
      answer = await deps.askPermission({ tool, detail });
    } catch {
      answer = "reject_once";
    }
    const wanted = answer === "allow_once" ? "allow_once" : "reject_once";
    const picked = options.find((opt) => opt.kind === wanted);
    if (picked === undefined) return { outcome: { outcome: "cancelled" } };
    return { outcome: { outcome: "selected", optionId: picked.optionId } };
  };

  const handleAgentRequest = async (msg: JsonRpcMessage): Promise<void> => {
    const id = msg.id as JsonRpcId;
    if (msg.method !== "session/request_permission") {
      write(makeError(id, METHOD_NOT_FOUND, "Method not supported by this client"));
      return;
    }
    write(makeResult(id, await permissionReply(msg.params)));
  };

  const onMessage = (msg: JsonRpcMessage): void => {
    const kind = classifyMessage(msg);
    if (kind === "result" || kind === "error") {
      const waiter = pending.get(msg.id as JsonRpcId);
      if (waiter === undefined) return;
      pending.delete(msg.id as JsonRpcId);
      waiter.resolve(msg);
      return;
    }
    if (kind === "notification") {
      if (msg.method === "session/update" && text.length < MAX_TEXT_CHARS) {
        text = (text + chunkText(msg.params)).slice(0, MAX_TEXT_CHARS);
      }
      return;
    }
    if (kind === "request") void handleAgentRequest(msg);
  };

  const parser = createLineParser(onMessage, () => rejectAll("protocol"));
  proc.onStdout((chunk) => parser.push(chunk));
  proc.onStderr((chunk) => {
    if (stderr.length >= MAX_STDERR_CHARS) return;
    const piece = typeof chunk === "string" ? chunk : Buffer.from(chunk).toString("utf8");
    stderr = (stderr + piece).slice(0, MAX_STDERR_CHARS);
  });
  proc.onExit(() => {
    if (!finished) rejectAll("crashed");
  });

  const flow = async (): Promise<AcpOutcome> => {
    try {
      checkReply(
        await request(
          "initialize",
          { protocolVersion: PROTOCOL_VERSION, clientCapabilities: CLIENT_CAPABILITIES, clientInfo: CLIENT_INFO },
          limits.initMs,
        ),
      );
      const created = checkReply(await request("session/new", { cwd: deps.cwd, mcpServers: [] }, limits.sessionMs));
      const id = (created as { result?: { sessionId?: unknown } }).result?.sessionId;
      if (typeof id !== "string" || id === "") throw new StepFailure("protocol");
      sessionId = id;
      promptId = nextId;
      const reply = checkReply(
        await request(
          "session/prompt",
          { sessionId, prompt: [{ type: "text", text: prompt }] },
          limits.promptMs,
        ),
      );
      return outcomeOf((reply as { result?: { stopReason?: unknown } }).result?.stopReason, text);
    } catch (err) {
      if (err instanceof StepFailure) {
        const extra = err.detail || (err.reason === "agent-error" && stderr ? scrubSecrets(stderr).trim().slice(0, DETAIL_CAP) : "");
        if (extra && !text) text = extra;
        return fail(err.reason);
      }
      return fail("agent-error");
    }
  };

  return new Promise<AcpOutcome>((resolve) => {
    const onAbort = (): void => {
      // Stopped while a prompt is running: ask the agent to cancel, and give it a short grace period.
      if (promptId !== null && sessionId !== "") {
        write(makeNotification("session/cancel", { sessionId }));
        graceTimer = setTimeout(() => finish(fail("stopped")), limits.cancelGraceMs);
        return;
      }
      finish(fail("stopped"));
    };

    const finish = (outcome: AcpOutcome): void => {
      if (finished) return;
      finished = true;
      if (graceTimer !== undefined) clearTimeout(graceTimer);
      deps.signal?.removeEventListener("abort", onAbort);
      rejectAll("stopped");
      try {
        proc.kill();
      } catch {
        // The process may already be gone; the outcome is still final.
      }
      resolve(outcome);
    };

    deps.signal?.addEventListener("abort", onAbort, { once: true });
    void flow().then(finish, () => finish(fail("agent-error")));
  });
}
