// MCP client core: one stdio server, started through an injected spawn function.
// The module never imports child_process; the caller supplies the (later, sandboxed) runner.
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
} from "./jsonRpc.ts";

export interface McpSpec {
  command: string;
  args: string[];
  envNames: string[];
}

export interface McpProcess {
  send(data: string): void;
  closeInput(): void;
  onStdout(cb: (chunk: Uint8Array | string) => void): void;
  onStderr(cb: (chunk: Uint8Array | string) => void): void;
  onExit(cb: (code: number | null) => void): void;
  kill(): void;
}

export interface McpLimits {
  initMs: number;
  callMs: number;
  maxTools: number;
  maxResultChars: number;
  maxFrameBytes: number;
}

export type McpState = "starting" | "running" | "stopped";

export interface McpStatus {
  state: McpState;
  reason?: string;
  exitCode?: number | null;
  refreshNeeded: boolean;
}

export interface McpTool {
  name: string;
  description: string;
  inputSchema: unknown;
}

export interface McpStartResult {
  ok: boolean;
  tools: McpTool[];
  reason?: string;
}

export interface McpCallResult {
  ok: boolean;
  text: string;
  truncated: boolean;
}

export interface McpClientOptions {
  spec: McpSpec;
  spawn: (spec: McpSpec) => McpProcess;
  onStatus?: (status: McpStatus) => void;
  limits?: Partial<McpLimits>;
  scrub?: (text: string) => string;
}

export interface McpClient {
  start(): Promise<McpStartResult>;
  listTools(): McpTool[];
  callTool(name: string, args: unknown): Promise<McpCallResult>;
  stop(): void;
  status(): McpStatus;
  stderrTail(): string;
}

const DEFAULT_LIMITS: McpLimits = {
  initMs: 10000,
  callMs: 30000,
  maxTools: 20,
  maxResultChars: 20000,
  maxFrameBytes: 1048576,
};

const PROTOCOL_VERSION = "2025-03-26";
const CLIENT_INFO = { name: "faraday", version: "2" };
const TOOL_PAGE_LIMIT = 3;
const DESCRIPTION_CAP = 300;
const SCHEMA_CAP = 4000;
const STDERR_CAP = 4000;
const LIST_CHANGED = "notifications/tools/list_changed";
const NOT_SUPPORTED_CODE = -32601;
const NOT_SUPPORTED = "Not supported by this client";
const NON_TEXT = "[non-text content omitted]";
const STOPPED_TEXT = "The tool server stopped";
const TIMED_OUT_TEXT = "The tool call timed out";
const UNKNOWN_TOOL_TEXT = "That tool is not in the tool list";
const NOT_READY_TEXT = "The tool server is not ready";
const CALL_FAILED_TEXT = "The tool call failed";

const REASON_STOPPED_BY_CLIENT = "stopped by the client";
const REASON_INIT_TIMEOUT = "initialization timed out";
const REASON_BAD_LINE = "the server sent a line that is not JSON-RPC";
const REASON_FRAME = "the server sent a frame over the size limit";
const REASON_EXITED = "the tool server exited";
const REASON_START = "the tool server failed to start";

interface Waiter {
  resolve(msg: JsonRpcMessage): void;
  reject(err: Error): void;
}

export function createMcpClient(options: McpClientOptions): McpClient {
  const limits: McpLimits = { ...DEFAULT_LIMITS, ...options.limits };
  const scrub = options.scrub ?? ((text: string) => text);
  let status: McpStatus = { state: "starting", refreshNeeded: false };
  let proc: McpProcess | null = null;
  let tools: McpTool[] = [];
  let nextId = 1;
  let startPromise: Promise<McpStartResult> | null = null;
  let stderrRing = "";
  const pending = new Map<JsonRpcId, Waiter>();

  function setStatus(patch: Partial<McpStatus>): void {
    status = { ...status, ...patch };
    options.onStatus?.({ ...status });
  }

  function write(msg: JsonRpcMessage): void {
    if (proc === null || status.state === "stopped") return;
    proc.send(encodeMessage(msg));
  }

  function rejectAll(): void {
    const waiters = [...pending.values()];
    pending.clear();
    for (const waiter of waiters) waiter.reject(new Error(STOPPED_TEXT));
  }

  // Ends the server for good: status first, then the waiting calls, then the kill.
  function shutdown(reason: string): void {
    if (status.state === "stopped") return;
    setStatus({ state: "stopped", reason });
    rejectAll();
    proc?.kill();
  }

  function onExit(code: number | null): void {
    if (status.state === "stopped") {
      if (status.exitCode === undefined) setStatus({ exitCode: code });
      return;
    }
    setStatus({ state: "stopped", reason: REASON_EXITED, exitCode: code });
    rejectAll();
  }

  function handleMessage(msg: JsonRpcMessage): void {
    if (status.state === "stopped") return;
    const kind = classifyMessage(msg);
    if (kind === "result" || kind === "error") {
      const id = msg.id as JsonRpcId;
      const waiter = pending.get(id);
      if (waiter === undefined) return;
      pending.delete(id);
      waiter.resolve(msg);
      return;
    }
    if (kind === "request") {
      const id = msg.id as JsonRpcId;
      write(msg.method === "ping" ? makeResult(id, {}) : makeError(id, NOT_SUPPORTED_CODE, NOT_SUPPORTED));
      return;
    }
    if (kind === "notification" && msg.method === LIST_CHANGED) setStatus({ refreshNeeded: true });
  }

  const parser = createLineParser(
    handleMessage,
    (err) => shutdown(err.code === "too_long" ? REASON_FRAME : REASON_BAD_LINE),
    { maxLineBytes: limits.maxFrameBytes },
  );

  function keepStderr(chunk: Uint8Array | string): void {
    const text = typeof chunk === "string" ? chunk : new TextDecoder().decode(chunk);
    stderrRing = (stderrRing + text).slice(-STDERR_CAP);
  }

  function request(method: string, params: unknown): Promise<JsonRpcMessage> {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject });
      write(makeRequest(id, method, params));
    });
  }

  function finish(ok: boolean, raw: string): McpCallResult {
    const text = scrub(raw);
    if (text.length > limits.maxResultChars) {
      return { ok, text: text.slice(0, limits.maxResultChars), truncated: true };
    }
    return { ok, text, truncated: false };
  }

  function callResultOf(msg: JsonRpcMessage): McpCallResult {
    if ("error" in msg) {
      const err = msg.error as { message?: unknown };
      return finish(false, typeof err.message === "string" ? err.message : CALL_FAILED_TEXT);
    }
    const result = (msg.result ?? {}) as { content?: unknown; isError?: unknown };
    const parts = Array.isArray(result.content) ? result.content : [];
    const lines = parts.map((part) => textOfPart(part));
    return finish(!result.isError, lines.join("\n"));
  }

  function callTool(name: string, args: unknown): Promise<McpCallResult> {
    if (status.state === "stopped") return Promise.resolve({ ok: false, text: STOPPED_TEXT, truncated: false });
    if (status.state !== "running") return Promise.resolve({ ok: false, text: NOT_READY_TEXT, truncated: false });
    if (!tools.some((t) => t.name === name)) {
      return Promise.resolve({ ok: false, text: UNKNOWN_TOOL_TEXT, truncated: false });
    }
    const id = nextId++;
    const arguments_ = typeof args === "object" && args !== null && !Array.isArray(args) ? args : {};
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        resolve({ ok: false, text: TIMED_OUT_TEXT, truncated: false });
      }, limits.callMs);
      pending.set(id, {
        resolve: (msg) => {
          clearTimeout(timer);
          resolve(callResultOf(msg));
        },
        reject: (err) => {
          clearTimeout(timer);
          resolve({ ok: false, text: err.message, truncated: false });
        },
      });
      write(makeRequest(id, "tools/call", { name, arguments: arguments_ }));
    });
  }

  function cleanTool(raw: unknown): McpTool | null {
    if (typeof raw !== "object" || raw === null) return null;
    const entry = raw as { name?: unknown; description?: unknown; inputSchema?: unknown };
    if (typeof entry.name !== "string" || entry.name === "") return null;
    const description = typeof entry.description === "string" ? entry.description : "";
    return {
      name: entry.name,
      description: scrub(description).slice(0, DESCRIPTION_CAP),
      inputSchema: keepSchema(entry.inputSchema),
    };
  }

  async function listAllTools(): Promise<McpTool[]> {
    const found: McpTool[] = [];
    let cursor: string | undefined;
    for (let page = 0; page < TOOL_PAGE_LIMIT && found.length < limits.maxTools; page++) {
      const params = cursor === undefined ? {} : { cursor };
      const reply = await request("tools/list", params);
      if ("error" in reply) throw new Error("tools/list refused");
      const result = (reply.result ?? {}) as { tools?: unknown; nextCursor?: unknown };
      const entries = Array.isArray(result.tools) ? result.tools : [];
      for (const raw of entries) {
        const cleaned = cleanTool(raw);
        if (cleaned !== null && found.length < limits.maxTools) found.push(cleaned);
      }
      if (typeof result.nextCursor !== "string" || result.nextCursor === "") break;
      cursor = result.nextCursor;
    }
    return found;
  }

  async function runStart(): Promise<McpStartResult> {
    if (status.state === "stopped") return { ok: false, tools: [], reason: status.reason };
    const deadline = setTimeout(() => shutdown(REASON_INIT_TIMEOUT), limits.initMs);
    try {
      proc = options.spawn(options.spec);
      proc.onStdout((chunk) => parser.push(chunk));
      proc.onStderr(keepStderr);
      proc.onExit(onExit);
      const init = await request("initialize", {
        protocolVersion: PROTOCOL_VERSION,
        capabilities: {},
        clientInfo: CLIENT_INFO,
      });
      if ("error" in init) throw new Error("initialize refused");
      write(makeNotification("notifications/initialized"));
      const listed = await listAllTools();
      tools = listed;
      setStatus({ state: "running" });
      return { ok: true, tools: listed.map((t) => ({ ...t })) };
    } catch {
      shutdown(REASON_START);
      return { ok: false, tools: [], reason: status.reason };
    } finally {
      clearTimeout(deadline);
    }
  }

  return {
    start(): Promise<McpStartResult> {
      if (startPromise === null) startPromise = runStart();
      return startPromise;
    },
    listTools(): McpTool[] {
      return tools.map((t) => ({ ...t }));
    },
    callTool,
    stop(): void {
      shutdown(REASON_STOPPED_BY_CLIENT);
    },
    status(): McpStatus {
      return { ...status };
    },
    stderrTail(): string {
      return scrub(stderrRing);
    },
  };
}

function textOfPart(part: unknown): string {
  if (typeof part === "object" && part !== null && (part as { type?: unknown }).type === "text") {
    const text = (part as { text?: unknown }).text;
    if (typeof text === "string") return text;
  }
  return NON_TEXT;
}

function keepSchema(schema: unknown): unknown {
  if (schema === undefined || JSON.stringify(schema).length > SCHEMA_CAP) return { type: "object" };
  return schema;
}
