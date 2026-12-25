// A stand-in model server that keeps every chat request it is sent, so a test can see what left.
import type { AddressInfo } from "node:net";
import { createFakeServer } from "./fakeServer.ts";
import type { FaradayService } from "../../packages/kernel/src/index.ts";

export interface Leak {
  port: number;
  /** Bodies of /api/chat and /chat/completions requests, in order. */
  sent: string[];
  /** What the next replies do. Empty: say "ok". */
  calls: Array<{ name: string; arguments: Record<string, unknown> }>;
  /** Text of the next Ollama replies. Empty: "ok". */
  replies: string[];
  close: () => void;
}

export async function leakServer(model = "gemma4:12b", tag: Record<string, unknown> = {}): Promise<Leak> {
  const leak: Leak = { port: 0, sent: [], calls: [], replies: [], close: () => {} };
  const server = createFakeServer(async (req, res) => {
    let body = "";
    for await (const chunk of req) body += chunk;
    res.writeHead(200, { "content-type": "application/json" });
    if (req.url === "/api/tags") return void res.end(JSON.stringify({ models: [{ name: model, capabilities: ["tools"], ...tag }] }));
    if (req.url === "/api/chat") {
      leak.sent.push(body);
      const call = leak.calls.shift();
      const message = { role: "assistant", content: call ? "" : (leak.replies.shift() ?? "ok"), ...(call ? { tool_calls: [{ function: call }] } : {}) };
      const reply = { message, done: true, done_reason: "stop" };
      return void res.end(`${JSON.stringify(reply)}\n`);
    }
    if (req.url?.endsWith("/chat/completions")) {
      leak.sent.push(body);
      const call = leak.calls.shift();
      const message = { content: call ? "" : "ok", ...(call ? { tool_calls: [{ id: `c${leak.sent.length}`, function: { name: call.name, arguments: JSON.stringify(call.arguments) } }] } : {}) };
      return void res.end(JSON.stringify({ choices: [{ message, finish_reason: "stop" }] }));
    }
    res.end("{}");
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  leak.port = (server.address() as AddressInfo).port;
  leak.close = () => void server.close();
  return leak;
}

/** An address that reaches this computer but that Faraday rightly does not count as "this computer": it stands for another machine. */
export const elsewhere = (port: number): string => `http://0.0.0.0:${port}`;

/** Runs one turn and waits for it to end. Approvals are refused. */
export async function turn(service: FaradayService, sessionId: string, text: string, input: Record<string, unknown> = {}): Promise<{ status: string; error?: string }> {
  const handle = service.runControl.startTurn(sessionId, { text, mode: "ask", access: "ask", route: "auto", ...input }, { approve: async () => "deny" });
  await service.runControl.waitForRun(handle.runId);
  const run = service.store.getRun(handle.runId)!;
  return { status: run.status, error: run.error };
}
