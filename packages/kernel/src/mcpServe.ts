// Pure JSON-RPC stdio MCP server core ("Harness as a Tool").
// Exposes delegate, job_status, route_preview, and quota via injected callbacks.
// Zero external dependencies and never touches the live database directly.
import {
  classifyMessage,
  createLineParser,
  encodeMessage,
  makeError,
  makeResult,
  type JsonRpcId,
  type JsonRpcMessage,
} from "./jsonRpc.ts";
import { scrubSecrets } from "./secretScrub.ts";

export const MCP_PROTOCOL_VERSION = "2024-11-05";

const ERR_INVALID_REQUEST = -32600;
const ERR_METHOD_NOT_FOUND = -32601;
const ERR_INVALID_PARAMS = -32602;
const ERR_INTERNAL = -32603;

export interface DelegateArgs {
  prompt: string;
  lane?: string;
  model?: string;
}

export interface JobStatusArgs {
  id: string;
}

export interface RoutePreviewArgs {
  prompt: string;
  lane?: string;
}

export interface McpServeHandlers {
  delegate: (args: DelegateArgs) => Promise<unknown>;
  jobStatus: (args: JobStatusArgs) => Promise<unknown>;
  routePreview: (args: RoutePreviewArgs) => Promise<unknown>;
  quota: () => Promise<unknown>;
}

export interface McpServeOptions {
  handlers: McpServeHandlers;
  serverName?: string;
  serverVersion?: string;
  protocolVersion?: string;
  extraSecrets?: string[];
}

export interface McpToolSpec {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

export const MCP_TOOL_SPECS: McpToolSpec[] = [
  {
    name: "delegate",
    description: "Delegate a task prompt to Faraday.",
    inputSchema: {
      type: "object",
      properties: {
        prompt: { type: "string", description: "Non-empty task prompt to execute." },
        lane: { type: "string", description: "Optional execution lane." },
        model: { type: "string", description: "Optional model identifier." },
      },
      required: ["prompt"],
    },
  },
  {
    name: "job_status",
    description: "Check the status of a previously delegated job.",
    inputSchema: {
      type: "object",
      properties: {
        id: { type: "string", description: "Non-empty job identifier." },
      },
      required: ["id"],
    },
  },
  {
    name: "route_preview",
    description: "Preview which route and model Faraday would choose for a prompt.",
    inputSchema: {
      type: "object",
      properties: {
        prompt: { type: "string", description: "Non-empty prompt to route." },
        lane: { type: "string", description: "Optional lane hint." },
      },
      required: ["prompt"],
    },
  },
  {
    name: "quota",
    description: "Read current quota and usage summary.",
    inputSchema: {
      type: "object",
      properties: {},
    },
  },
];

function asRecord(value: unknown): Record<string, unknown> {
  if (typeof value === "object" && value !== null && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function readNonEmptyString(args: Record<string, unknown>, key: string): string | null {
  const val = args[key];
  if (typeof val !== "string") return null;
  const trimmed = val.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function readOptionalString(args: Record<string, unknown>, key: string): string | undefined {
  const val = args[key];
  return typeof val === "string" && val.trim().length > 0 ? val.trim() : undefined;
}

function formatText(value: unknown, extraSecrets: string[]): string {
  const raw = typeof value === "string" ? value : JSON.stringify(value ?? null);
  return scrubSecrets(raw, extraSecrets);
}

export interface McpServer {
  handleMessage(message: JsonRpcMessage): Promise<JsonRpcMessage | null>;
  attachStdio(input: NodeJS.ReadableStream, output: NodeJS.WritableStream): { close(): void };
}

export function createMcpServer(options: McpServeOptions): McpServer {
  const serverName = options.serverName ?? "faraday";
  const serverVersion = options.serverVersion ?? "2.0.0";
  const protocolVersion = options.protocolVersion ?? MCP_PROTOCOL_VERSION;
  const extraSecrets = options.extraSecrets ?? [];
  const { handlers } = options;

  async function callTool(id: JsonRpcId, params: Record<string, unknown>): Promise<JsonRpcMessage> {
    const name = params.name;
    if (typeof name !== "string" || name.length === 0) {
      return makeError(id, ERR_INVALID_PARAMS, "Missing tool name.");
    }
    const args = asRecord(params.arguments);

    try {
      let value: unknown;
      if (name === "delegate") {
        const prompt = readNonEmptyString(args, "prompt");
        if (!prompt) return makeError(id, ERR_INVALID_PARAMS, "delegate requires a non-empty prompt.");
        value = await handlers.delegate({
          prompt,
          lane: readOptionalString(args, "lane"),
          model: readOptionalString(args, "model"),
        });
      } else if (name === "job_status") {
        const jobId = readNonEmptyString(args, "id");
        if (!jobId) return makeError(id, ERR_INVALID_PARAMS, "job_status requires a non-empty id.");
        value = await handlers.jobStatus({ id: jobId });
      } else if (name === "route_preview") {
        const prompt = readNonEmptyString(args, "prompt");
        if (!prompt) return makeError(id, ERR_INVALID_PARAMS, "route_preview requires a non-empty prompt.");
        value = await handlers.routePreview({
          prompt,
          lane: readOptionalString(args, "lane"),
        });
      } else if (name === "quota") {
        value = await handlers.quota();
      } else {
        return makeError(id, ERR_METHOD_NOT_FOUND, `Unknown tool: ${name}`);
      }

      return makeResult(id, {
        content: [{ type: "text", text: formatText(value, extraSecrets) }],
      });
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      return makeResult(id, {
        isError: true,
        content: [{ type: "text", text: scrubSecrets(detail, extraSecrets) }],
      });
    }
  }

  async function handleMessage(message: JsonRpcMessage): Promise<JsonRpcMessage | null> {
    const kind = classifyMessage(message);
    if (kind === "notification") return null;
    if (kind !== "request") {
      const maybeId = message.id;
      if (typeof maybeId === "number" || typeof maybeId === "string") {
        return makeError(maybeId, ERR_INVALID_REQUEST, "Invalid JSON-RPC request.");
      }
      return null;
    }

    const id = message.id as JsonRpcId;
    const method = message.method as string;
    const params = asRecord(message.params);

    if (method === "initialize") {
      return makeResult(id, {
        protocolVersion,
        capabilities: { tools: {} },
        serverInfo: { name: serverName, version: serverVersion },
      });
    }
    if (method === "ping") {
      return makeResult(id, {});
    }
    if (method === "tools/list") {
      return makeResult(id, { tools: MCP_TOOL_SPECS });
    }
    if (method === "tools/call") {
      return callTool(id, params);
    }
    return makeError(id, ERR_METHOD_NOT_FOUND, `Method not found: ${method}`);
  }

  function attachStdio(input: NodeJS.ReadableStream, output: NodeJS.WritableStream): { close(): void } {
    let closed = false;
    const write = (message: JsonRpcMessage) => {
      if (closed) return;
      output.write(encodeMessage(message));
    };
    const onOutputError = () => {
      // Ignore broken-pipe / EPIPE errors on closed stdio output streams.
    };
    output.on("error", onOutputError);

    const parser = createLineParser(
      (msg) => {
        void handleMessage(msg)
          .then((reply) => {
            if (reply) write(reply);
          })
          .catch((error) => {
            const detail = error instanceof Error ? error.message : String(error);
            if (typeof msg.id === "number" || typeof msg.id === "string") {
              write(makeError(msg.id, ERR_INTERNAL, scrubSecrets(detail, extraSecrets)));
            }
          });
      },
      () => {
        // Malformed lines on stdio are ignored rather than crashing the server.
      },
    );

    const onData = (chunk: string | Uint8Array) => parser.push(chunk);
    const onEnd = () => parser.end();
    input.on("data", onData);
    input.on("end", onEnd);

    return {
      close() {
        closed = true;
        input.off("data", onData);
        input.off("end", onEnd);
        output.off("error", onOutputError);
      },
    };
  }

  return { handleMessage, attachStdio };
}
