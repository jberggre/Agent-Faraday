import { StringDecoder } from "node:string_decoder";

export type JsonRpcId = number | string;
export type JsonRpcMessage = Record<string, unknown>;

export function makeRequest(id: JsonRpcId, method: string, params?: unknown): JsonRpcMessage {
  const msg: JsonRpcMessage = { jsonrpc: "2.0", id, method };
  if (params !== undefined) msg.params = params;
  return msg;
}

export function makeNotification(method: string, params?: unknown): JsonRpcMessage {
  const msg: JsonRpcMessage = { jsonrpc: "2.0", method };
  if (params !== undefined) msg.params = params;
  return msg;
}

export function makeResult(id: JsonRpcId, result: unknown): JsonRpcMessage {
  return { jsonrpc: "2.0", id, result };
}

export function makeError(id: JsonRpcId, code: number, message: string, data?: unknown): JsonRpcMessage {
  const err: Record<string, unknown> = { code, message };
  if (data !== undefined) err.data = data;
  return { jsonrpc: "2.0", id, error: err };
}

export function encodeMessage(message: JsonRpcMessage): string {
  return JSON.stringify(message) + "\n";
}

export function classifyMessage(value: unknown): "request" | "notification" | "result" | "error" | "invalid" {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return "invalid";
  const obj = value as Record<string, unknown>;
  if (obj.jsonrpc !== "2.0") return "invalid";
  const hasMethod = typeof obj.method === "string";
  const hasId = typeof obj.id === "number" || typeof obj.id === "string";
  if (hasMethod && hasId) return "request";
  if (hasMethod && !hasId) return "notification";
  if (!hasMethod && hasId && "result" in obj) return "result";
  if (!hasMethod && hasId && typeof obj.error === "object" && obj.error !== null) return "error";
  return "invalid";
}

export function createLineParser(
  onMessage: (m: JsonRpcMessage) => void,
  onError: (e: { code: "bad_json" | "not_jsonrpc" | "too_long"; line: string }) => void,
  options?: { maxLineBytes?: number },
): { push(chunk: string | Uint8Array): void; end(): void } {
  const maxLineBytes = options?.maxLineBytes ?? 4 * 1024 * 1024;
  const decoder = new StringDecoder("utf8");
  let buffer = "";
  let discarding = false;

  function processLine(line: string): void {
    const stripped = line.endsWith("\r") ? line.slice(0, -1) : line;
    if (stripped.length === 0) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(stripped);
    } catch {
      onError({ code: "bad_json", line: stripped });
      return;
    }
    const kind = classifyMessage(parsed);
    if (kind === "invalid") {
      onError({ code: "not_jsonrpc", line: stripped });
      return;
    }
    onMessage(parsed as JsonRpcMessage);
  }

  return {
    push(chunk: string | Uint8Array): void {
      const text = typeof chunk === "string" ? chunk : decoder.write(chunk);
      buffer += text;

      let nlIdx: number;
      while ((nlIdx = buffer.indexOf("\n")) !== -1) {
        const line = buffer.slice(0, nlIdx);
        buffer = buffer.slice(nlIdx + 1);
        if (discarding) {
          discarding = false;
        } else if (line.length > maxLineBytes) {
          onError({ code: "too_long", line: line.slice(0, 80) });
        } else {
          processLine(line);
        }
      }

      // What is left has no newline yet. If it is already too long, report once and
      // throw it away as it arrives, up to the next newline, so memory stays bounded.
      if (discarding) {
        buffer = "";
      } else if (buffer.length > maxLineBytes) {
        discarding = true;
        onError({ code: "too_long", line: buffer.slice(0, 80) });
        buffer = "";
      }
    },

    end(): void {
      const remaining = decoder.end();
      buffer += remaining;
      if (buffer.length > 0 && !discarding) {
        processLine(buffer);
        buffer = "";
      }
    },
  };
}