// A real Faraday service with a stand-in local model. Each model request takes the next reply, so a test can make the
// model do anything and then look at what Faraday let happen.
import { rmSync } from "node:fs";
import { dirname } from "node:path";
import type { AccessMode, Action, ApprovalDecision, PolicyVerdict, RouteName, RunMode } from "@faraday/protocol";
import { FULL_ACCESS_PHRASE } from "@faraday/protocol";
import { createFakeServer } from "./fakeServer.ts";
import { copyFixture, makeService } from "../helpers.ts";

export type Call = { name: string; arguments: Record<string, unknown> };
/** `cut` is a reply that ended at its token limit. With no text and no calls, all of it was thinking. */
export type Reply = { text?: string; calls?: Call[]; cut?: boolean; /** Milliseconds before anything comes back. */ wait?: number; /** The engine answers HTTP 500 with this error instead. */ error?: string };
export type Sent = { messages: Array<{ role: string; content?: string; tool_calls?: Array<{ function: Call }> }>; tools?: unknown[]; think?: boolean; stream?: boolean; options?: { num_predict?: number } };
/** A stand-in that decides from what it is shown, like a real model, instead of following a list. */
export type Mind = (request: Sent) => Reply;

/** Faraday asks for notes before it removes old output. A list of replies does not have to foresee that: this answers. */
export const asksForNotes = (sent: Pick<Sent, "messages">): boolean => /^Pause: there is no room left/.test(sent.messages.at(-1)?.content ?? "");
export const notesOn = (sent: Pick<Sent, "messages">): string => (/with the text of (.*?)\. Write notes/.exec(sent.messages.at(-1)?.content ?? "")?.[1].split(", ") ?? []).map((path) => `${path}: read, nothing special in it.`).concat("Left: the rest.").join("\n");

export const command = (text: string, extra: Record<string, unknown> = {}): Call => ({ name: "run_command", arguments: { command: text, ...extra } });

/** What an engine has to read for a request when it still has the one before: everything from the first difference on.
 *  3.6 characters a token was measured on a real run. */
export function tokensRead(now: Sent, before?: Sent): { all: number; fresh: number } {
  const parts = (sent?: Sent) => (sent ? [JSON.stringify(sent.tools ?? []), ...sent.messages.map((m) => JSON.stringify(m))] : []);
  const old = parts(before);
  const all = parts(now);
  let same = 0;
  while (same < all.length && all[same] === old[same]) same++;
  const tokens = (list: string[]) => Math.round(list.join("").length / 3.6);
  return { all: tokens(all), fresh: tokens(all.slice(same)) };
}

export async function scriptedRun(t: { after: (fn: () => unknown) => void }, folder?: string, options: { window?: number; browser?: Parameters<typeof makeService>[0] } = {}) {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  let replies: Reply[] | Mind = [];
  let requests: Sent[] = [];
  const server = createFakeServer(async (req, res) => {
    if (req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    // Asked before a picture, to see what is loaded.
    if (req.url === "/api/ps") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [] }));
      return;
    }
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
    requests.push(JSON.parse(Buffer.concat(chunks).toString("utf8")) as Sent);
    const size = tokensRead(requests.at(-1) as Sent, requests.at(-2));
    const reply = typeof replies === "function" ? replies(requests.at(-1) as Sent) : asksForNotes(requests.at(-1) as Sent) ? { text: notesOn(requests.at(-1) as Sent) } : replies[Math.min(requests.filter((sent) => !asksForNotes(sent)).length - 1, replies.length - 1)];
    if (reply.wait) await new Promise((done) => setTimeout(done, reply.wait));
    if (reply.error) {
      res.writeHead(500, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: reply.error }));
      return;
    }
    const written = Math.round(((reply.text ?? "").length + JSON.stringify(reply.calls ?? []).length) / 3.6);
    const message = { content: reply.text ?? "", tool_calls: (reply.calls ?? []).map((call) => ({ function: call })) };
    const end = { done: true, done_reason: reply.cut ? "length" : "stop", prompt_eval_count: size.all, prompt_eval_duration: Math.round((size.fresh / 330) * 1e9), eval_count: written, eval_duration: Math.round((written / 34) * 1e9) };
    if (requests.at(-1)?.stream === false) {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ message, ...end }));
      return;
    }
    res.writeHead(200, { "content-type": "application/x-ndjson" });
    res.write(`${JSON.stringify({ message, done: false })}\n`);
    res.end(`${JSON.stringify(end)}\n`);
  });
  await new Promise<void>((ready) => server.listen(0, "127.0.0.1", () => ready()));
  const address = server.address();
  const url = `http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}`;
  const fixture = copyFixture();
  const { service, dataDir } = await makeService(options.browser);
  t.after(async () => {
    service.close();
    fixture.cleanup();
    rmSync(dirname(dataDir), { recursive: true, force: true });
    server.closeAllConnections?.();
    await new Promise<void>((done) => server.close(() => done()));
    if (previousDemo !== undefined) process.env.FARADAY_FORCE_DEMO = previousDemo;
  });
  await service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: url, localContextWindow: options.window ?? 65_536, localTimeoutMs: 30_000 });
  const dir = folder ?? fixture.dir;
  const workspace = service.sessions.addWorkspace({ path: dir });

  /** One run. `answers` holds what each tool replied to the model, in order; `asked` what the owner was asked. */
  const run = async (script: Reply[] | Mind, options: { access?: AccessMode; mode?: RunMode; decide?: ApprovalDecision; text?: string; sessionId?: string; route?: RouteName } = {}) => {
    replies = script;
    requests = [];
    const asked: Array<{ action: Action; verdict: PolicyVerdict }> = [];
    const sessionId = options.sessionId ?? service.sessions.createSession(workspace.id).id;
    const handle = service.runControl.startTurn(
      sessionId,
      { text: options.text ?? "Do the work.", mode: options.mode ?? "build", access: options.access ?? "auto", route: options.route ?? "private", ...(options.access === "full" ? { confirmFull: FULL_ACCESS_PHRASE } : {}) },
      { approve: async (action, verdict) => { asked.push({ action, verdict }); return options.decide ?? "deny"; } },
    );
    const result = await service.runControl.waitForRun(handle.runId);
    const events = service.store.listEvents(sessionId).filter((e) => e.runId === handle.runId);
    const answers = events.filter((e) => e.type === "tool.finished").map((e) => String(e.data.output ?? e.data.reason ?? ""));
    return { result, events, answers, asked, sessionId, requests, record: service.store.getRun(handle.runId) };
  };
  /** Sets the replies for work that is not started with `run`, such as a mission. */
  const script = (next: Reply[]) => { replies = next; requests = []; };
  return { service, workspace, dir, dataDir, run, script };
}
