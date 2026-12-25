// Stand-ins for Ollama and llama-swap that share one graphics card, and a Faraday service that knows both.
// `card` notes what each engine holds, and `both` counts every moment that they held it together.
import { rmSync } from "node:fs";
import type { IncomingMessage, ServerResponse } from "node:http";
import { dirname } from "node:path";
import type { RunMode } from "@faraday/protocol";
import { FAST_ENGINE_TIMINGS } from "../../packages/kernel/src/fastEngine.ts";
import { createFakeServer } from "./fakeServer.ts";
import { copyFixture, makeService } from "../helpers.ts";
import type { Call } from "./scriptedRun.ts";

type Msg = { role: string; content?: string; tool_call_id?: string; tool_calls?: Array<{ id?: string; function: { name: string; arguments: string } }> };
export type SwapBody = { model: string; messages: Msg[]; tools?: unknown[]; max_tokens?: number; chat_template_kwargs?: { enable_thinking?: boolean } };
export type Answer = { text?: string; calls?: Call[]; cut?: boolean; status?: number; error?: Record<string, unknown>; breaks?: boolean; wait?: number };
type Seen = { engine: "swap" | "ollama"; body: SwapBody & { think?: boolean; options?: { num_predict?: number } } };

export const MAIN = "main:35b";
export const FAST = "main:35b-cache";

export async function twoEngines(t: { after: (fn: () => unknown) => void }, options: { on?: boolean; window?: number } = {}) {
  const demo = process.env.FARADAY_FORCE_DEMO;
  const smi = process.env.FARADAY_NVIDIA_SMI;
  const timings = { ...FAST_ENGINE_TIMINGS };
  delete process.env.FARADAY_FORCE_DEMO;
  process.env.FARADAY_NVIDIA_SMI = "/nowhere/nvidia-smi";
  Object.assign(FAST_ENGINE_TIMINGS, { pollMs: 5, letGoMs: 500, roomMs: 200 });

  const card = { ollama: new Set<string>(), swap: new Set<string>(), both: 0, unloads: [] as string[] };
  const look = (): void => { if (card.ollama.size > 0 && card.swap.size > 0) card.both++; };
  const seen: Seen[] = [];
  let answer: (seen: Seen) => Answer = () => ({ text: "Done." });

  const start = async (handler: (req: IncomingMessage, res: ServerResponse, body: string) => unknown): Promise<string> => {
    const server = createFakeServer(async (req, res) => {
      let body = "";
      for await (const chunk of req) body += String(chunk);
      await handler(req, res, body);
    });
    await new Promise<void>((ready) => server.listen(0, "127.0.0.1", () => ready()));
    t.after(() => { server.closeAllConnections?.(); server.close(); });
    const address = server.address();
    return `http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}`;
  };
  const json = (res: ServerResponse, data: unknown, status = 200): void => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(data));
  };

  const ollamaUrl = await start(async (req, res, raw) => {
    if (req.url === "/api/tags") return json(res, { models: [MAIN, "helper:12b"].map((name) => ({ name, size: 1_000_000, capabilities: ["tools"], details: {} })) });
    if (req.url === "/api/ps") return json(res, { models: [...card.ollama].map((name) => ({ name, size_vram: 1e9 })) });
    const body = JSON.parse(raw) as SwapBody & { keep_alive?: number };
    if (req.url === "/api/generate") {
      if (body.keep_alive === 0) { card.ollama.delete(body.model); card.unloads.push(`ollama ${body.model}`); }
      return json(res, { done: true });
    }
    card.ollama.add(body.model);
    look();
    const entry: Seen = { engine: "ollama", body };
    seen.push(entry);
    const reply = answer(entry);
    if (reply.wait) await new Promise((done) => setTimeout(done, reply.wait));
    look();
    const message = { content: reply.text ?? "", tool_calls: (reply.calls ?? []).map((call) => ({ function: call })) };
    json(res, { message, done: true, done_reason: reply.cut ? "length" : "stop", prompt_eval_count: 10, eval_count: 5 });
  });

  const swapUrl = await start(async (req, res, raw) => {
    if (req.url === "/v1/models") return json(res, { data: [{ id: FAST }, { id: "other:7b" }] });
    if (req.url === "/running") return json(res, { running: [...card.swap].map((model) => ({ model, state: "ready" })) });
    if (req.url?.startsWith("/api/models/unload")) {
      const model = decodeURIComponent(req.url.slice("/api/models/unload/".length));
      card.unloads.push(`swap ${model}`);
      card.swap.delete(model);
      return res.end("OK");
    }
    const entry: Seen = { engine: "swap", body: JSON.parse(raw) as SwapBody };
    seen.push(entry);
    const reply = answer(entry);
    if (reply.status) return json(res, { error: reply.error ?? { message: "upstream command exited prematurely" } }, reply.status);
    card.swap.add(entry.body.model);
    look();
    if (reply.wait) await new Promise((done) => setTimeout(done, reply.wait));
    look();
    res.writeHead(200, { "content-type": "text/event-stream" });
    const send = (data: unknown): void => { res.write(`data: ${JSON.stringify(data)}\n\n`); };
    const delta = (part: unknown, finish: string | null = null): void => send({ choices: [{ index: 0, finish_reason: finish, delta: part }] });
    if (reply.text) delta({ content: reply.text });
    if (reply.breaks) { card.swap.clear(); res.write("data: {\"cho"); return void setTimeout(() => res.destroy(), 20); }
    // Arguments come in pieces, as llama.cpp sends them.
    reply.calls?.forEach((call, index) => {
      const text = JSON.stringify(call.arguments);
      delta({ tool_calls: [{ index, id: `id${index}`, type: "function", function: { name: call.name, arguments: text.slice(0, 3) } }] });
      delta({ tool_calls: [{ index, function: { arguments: text.slice(3) } }] });
    });
    delta({}, reply.cut ? "length" : reply.calls ? "tool_calls" : "stop");
    send({ choices: [], usage: { prompt_tokens: 10, completion_tokens: 5 }, timings: { prompt_ms: 100, predicted_ms: 50 } });
    res.end("data: [DONE]\n\n");
  });

  const fixture = copyFixture();
  const { service, dataDir } = await makeService();
  t.after(() => {
    service.close();
    fixture.cleanup();
    rmSync(dirname(dataDir), { recursive: true, force: true });
    Object.assign(FAST_ENGINE_TIMINGS, timings);
    if (demo !== undefined) process.env.FARADAY_FORCE_DEMO = demo;
    if (smi === undefined) delete process.env.FARADAY_NVIDIA_SMI;
    else process.env.FARADAY_NVIDIA_SMI = smi;
  });
  await service.connections.setLocalModel({
    localModel: MAIN,
    ollamaUrl,
    localContextWindow: 65_536,
    localTimeoutMs: 30_000,
    fastEngine: { enabled: options.on !== false, url: `${swapUrl}/v1`, model: FAST, replaces: MAIN, contextWindow: options.window ?? 32_768 },
  });

  const workspaceFor = (dir = fixture.dir) => service.sessions.addWorkspace({ path: dir });
  const run = async (mind: (seen: Seen) => Answer, spec: { mode?: RunMode; dir?: string; text?: string } = {}) => {
    answer = mind;
    seen.length = 0;
    const sessionId = service.sessions.createSession(workspaceFor(spec.dir).id).id;
    const handle = service.runControl.startTurn(sessionId, { text: spec.text ?? "Do the work.", mode: spec.mode ?? "ask", access: "ask", route: "private" });
    const result = await service.runControl.waitForRun(handle.runId);
    const events = service.store.listEvents(sessionId).filter((event) => event.runId === handle.runId);
    return { result, events, engines: seen.map((one) => one.engine), sent: [...seen] };
  };
  const answerWith = (mind: (seen: Seen) => Answer): void => { answer = mind; seen.length = 0; };
  return { service, card, seen, run, answerWith, workspace: workspaceFor(), ollamaUrl, swapUrl };
}
