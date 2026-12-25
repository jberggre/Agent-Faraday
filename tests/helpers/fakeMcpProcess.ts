// An in-test MCP server stand-in. It speaks newline-delimited JSON-RPC like a stdio server, so the
// real client runs against it, and it records what the client sent. No child process is started.
import type { McpProcess, McpTool } from "../../packages/kernel/src/mcpClient.ts";
import { makeError, makeResult, type JsonRpcMessage } from "../../packages/kernel/src/jsonRpc.ts";

export interface FakeCall {
  name: string;
  arguments: unknown;
}

export interface FakeMcpOptions {
  tools?: McpTool[];
  // Text the tool answers with. Defaults to "echo: <text argument>".
  answer?: (name: string, args: unknown) => string;
  // Text written to stderr as soon as the server starts.
  stderrOnStart?: string;
}

export const ECHO_TOOL: McpTool = {
  name: "echo",
  description: "Echo the text back.",
  inputSchema: { type: "object", properties: { text: { type: "string" } } },
};

export class FakeMcpProcess implements McpProcess {
  readonly calls: FakeCall[] = [];
  readonly sent: JsonRpcMessage[] = [];
  killed = false;
  private readonly tools: McpTool[];
  private readonly answer: (name: string, args: unknown) => string;
  private readonly stderrOnStart: string | undefined;
  private outCallbacks: Array<(chunk: string) => void> = [];
  private errCallbacks: Array<(chunk: string) => void> = [];
  private exitCallbacks: Array<(code: number | null) => void> = [];
  private exited = false;

  constructor(options: FakeMcpOptions = {}) {
    this.tools = options.tools ?? [ECHO_TOOL];
    this.answer = options.answer ?? ((_name, args) => `echo: ${(args as { text?: string }).text ?? ""}`);
    this.stderrOnStart = options.stderrOnStart;
  }

  send(data: string): void {
    for (const line of data.split("\n")) {
      if (line.trim() === "") continue;
      const msg = JSON.parse(line) as JsonRpcMessage;
      this.sent.push(msg);
      this.handle(msg);
    }
  }

  closeInput(): void {}

  onStdout(cb: (chunk: Uint8Array | string) => void): void {
    this.outCallbacks.push((chunk) => cb(chunk));
  }

  onStderr(cb: (chunk: Uint8Array | string) => void): void {
    this.errCallbacks.push((chunk) => cb(chunk));
  }

  onExit(cb: (code: number | null) => void): void {
    if (this.exited) cb(null);
    else this.exitCallbacks.push(cb);
  }

  kill(): void {
    this.killed = true;
    this.exited = true;
  }

  // The server process ends on its own, as a crash would.
  exit(code: number | null): void {
    if (this.exited) return;
    this.exited = true;
    for (const cb of this.exitCallbacks) cb(code);
  }

  private handle(msg: JsonRpcMessage): void {
    if (msg.id === undefined || msg.method === undefined) return;
    const id = msg.id as number;
    const params = (msg.params ?? {}) as { name?: string; arguments?: unknown };
    let reply: JsonRpcMessage;
    if (msg.method === "initialize") {
      if (this.stderrOnStart !== undefined) this.emitErr(this.stderrOnStart);
      reply = makeResult(id, { protocolVersion: "2025-03-26", capabilities: { tools: {} }, serverInfo: { name: "fake", version: "1" } });
    } else if (msg.method === "tools/list") {
      reply = makeResult(id, { tools: this.tools });
    } else if (msg.method === "tools/call") {
      const name = params.name ?? "";
      this.calls.push({ name, arguments: params.arguments });
      reply = makeResult(id, { content: [{ type: "text", text: this.answer(name, params.arguments) }] });
    } else {
      reply = makeError(id, -32601, "Method not found");
    }
    setImmediate(() => {
      if (this.exited) return;
      for (const cb of this.outCallbacks) cb(`${JSON.stringify(reply)}\n`);
    });
  }

  private emitErr(text: string): void {
    for (const cb of this.errCallbacks) cb(text);
  }
}
