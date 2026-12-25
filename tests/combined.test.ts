// The three new features in one chat: project notes, an attached file and a plugin result. None of it may leave
// this computer, by the online route or by handing the job to a helper.
import test from "node:test";
import assert from "node:assert/strict";
import { writeFileSync, symlinkSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { PERSONAL_MARK, assertMaySend } from "../packages/kernel/src/reach.ts";
import { isPersonalChat } from "../packages/kernel/src/reachRun.ts";
import { saveAttachment } from "../packages/kernel/src/attachments.ts";
import { compileContext } from "../packages/kernel/src/context.ts";
import { handoffOffer } from "../packages/kernel/src/handoff.ts";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { FakeMcpProcess } from "./helpers/fakeMcpProcess.ts";
import { copyFixture, tempDir } from "./helpers.ts";

interface Request {
  messages: Array<{ role: string; content: string | null }>;
  tools?: Array<{ function: { name: string } }>;
}

async function setup(t: { after(fn: () => unknown): void }) {
  const tmp = tempDir();
  const fixture = copyFixture();
  const local: Request[] = [];
  const online: Request[] = [];
  /** The plugin tool the local stand-in calls once, on its next turn. */
  const next = { call: "" };
  const body = async (req: AsyncIterable<unknown>) => {
    let text = "";
    for await (const chunk of req) text += chunk;
    return text;
  };
  const ollama = createFakeServer(async (req, res) => {
    const text = await body(req);
    res.writeHead(200, { "content-type": "application/json" });
    if (req.url === "/api/tags") return void res.end(JSON.stringify({ models: [{ name: "fake:latest" }] }));
    if (req.url !== "/api/chat") return void res.end(JSON.stringify({ capabilities: ["completion", "tools"], models: [] }));
    local.push(JSON.parse(text) as Request);
    const call = next.call;
    next.call = "";
    const message = call ? { role: "assistant", content: "", tool_calls: [{ function: { name: call, arguments: call === "delegate" ? { helperId: "claude-code", prompt: "review it" } : { text: "hi" } } }] } : { role: "assistant", content: "Done." };
    res.end(`${JSON.stringify({ message, done: true, done_reason: "stop", prompt_eval_count: 10, eval_count: 3 })}\n`);
  });
  const hosted = createFakeServer(async (req, res) => {
    online.push(JSON.parse(await body(req)) as Request);
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ choices: [{ message: { role: "assistant", content: "Online." }, finish_reason: "stop" }], usage: { prompt_tokens: 1, completion_tokens: 1 } }));
  });
  const listen = (server: typeof ollama) => new Promise<string>((done) => server.listen(0, "127.0.0.1", () => done(`http://127.0.0.1:${(server.address() as { port: number }).port}`)));
  const [ollamaUrl, hostedUrl] = [await listen(ollama), await listen(hosted)];
  const previousKey = process.env.FAKE_ONLINE_KEY;
  process.env.FAKE_ONLINE_KEY = "test-key";
  const service = new FaradayService({ dataDir: join(tmp.dir, "data"), seedSample: false, startScheduler: false, mcpSpawn: () => new FakeMcpProcess() });
  await service.init();
  t.after(() => {
    service.close();
    ollama.close();
    hosted.close();
    fixture.cleanup();
    tmp.cleanup();
    if (previousKey === undefined) delete process.env.FAKE_ONLINE_KEY;
    else process.env.FAKE_ONLINE_KEY = previousKey;
  });
  service.config.updateModels({ ...service.config.config.models, ollamaUrl, localModel: "fake:latest", providers: [{ id: "online", kind: "openai", baseUrl: hostedUrl, model: "online-model", apiKeyEnv: "FAKE_ONLINE_KEY" }] as never });
  service.updatePrivacy({ checks: false });
  const added = service.mcp.store.add({ label: "Calendar", command: process.execPath, args: ["--stdio"], envNames: [] });
  assert.ok(added.ok);
  const id = added.record.id;
  service.mcp.store.approve(id);
  service.mcp.store.setEnabled(id, true);
  assert.deepEqual(await service.mcp.start(id), { ok: true });
  const tool = service.mcp.runningToolNames()[0];
  const workspace = service.sessions.addWorkspace({ path: fixture.dir });
  const turn = async (sessionId: string, route: "private" | "auto" | "deep", call = "") => {
    next.call = call;
    const { runId } = service.runControl.startTurn(sessionId, { text: "Go.", route, mode: "build" }, { approve: async () => "once" });
    return service.runControl.waitForRun(runId);
  };
  const chat = () => service.sessions.createSession(workspace.id).id;
  const offered = (request: Request) => (request.tools ?? []).map((item) => item.function.name).filter((name) => name.startsWith("mcp__"));
  return { service, id, tool, turn, chat, local, online, offered, next, workspace, dir: fixture.dir };
}

test("notes, a file and a plugin result in one chat all stay on this computer", async (t) => {
  const env = await setup(t);
  writeFileSync(join(env.dir, "AGENTS.md"), "Always say the word heron.");
  const session = env.chat();
  const file = await saveAttachment(env.service.dataDir, "bill.txt", Buffer.from("Amount due: marmalade.\n"));
  const run = async (call: string, extra: { attachments?: string[]; route?: "auto" | "deep"; autonomous?: boolean } = {}) => {
    env.next.call = call;
    const { runId } = env.service.runControl.startTurn(session, { text: "Go.", route: extra.route ?? "auto", mode: "build", attachments: extra.attachments }, { approve: async () => "once", autonomous: extra.autonomous });
    const answered = setInterval(() => {
      for (const event of env.service.store.listEvents(session)) {
        const question = event.data.question as { id: string } | undefined;
        if (event.type === "question.asked" && question && env.service.store.getQuestion(question.id)?.status === "pending") env.service.runControl.answerQuestion(question.id, "Use this file");
      }
    }, 20);
    try {
      return await env.service.runControl.waitForRun(runId);
    } finally {
      clearInterval(answered);
    }
  };

  // A scheduled job does not stop to ask about the notes, and does not use them.
  await run("", { autonomous: true });
  assert.ok(!env.local.at(-1)!.messages[0].content!.includes("heron"));
  assert.ok(!env.service.store.listEvents(session).some((event) => event.type === "question.asked"));

  const first = await run(env.tool, { attachments: [file.id] });
  assert.equal(first.status, "done", first.error);
  const sent = env.local.at(-1)!.messages;
  assert.ok(sent[0].content!.includes("heron"), "the notes are at the start");
  assert.ok(sent.some((message) => message.role === "user" && message.content!.includes("marmalade")));
  assert.ok(sent.find((message) => message.role === "tool")!.content!.startsWith(PERSONAL_MARK));

  const handoff = await run("delegate");
  assert.equal(handoff.status, "done", handoff.error);
  const refusal = env.local.at(-1)!.messages.filter((message) => message.role === "tool").at(-1)!.content!;
  assert.match(refusal, /not handed to an outside helper/);

  // No hand-off card either, asked for or not.
  const offer = await handoffOffer(env.service, session, { asked: true });
  assert.equal(offer.offer, null);
  assert.match(offer.barred ?? "", /your own files|private chat/);

  const online = await run("", { route: "deep" });
  assert.equal(online.status, "done", online.error);
  assert.equal(env.online.length, 0);
});

test("a .faraday/rules.md that is a link is not read", async (t) => {
  const env = await setup(t);
  writeFileSync(join(env.service.dataDir, "private.txt"), "pelican");
  mkdirSync(join(env.dir, ".faraday"), { recursive: true });
  symlinkSync(join(env.service.dataDir, "private.txt"), join(env.dir, ".faraday", "rules.md"));
  const agent = { name: "a", mandate: "m" } as never;
  const compiled = compileContext({ workspace: env.workspace, agent, mode: "build", tools: [], memories: [], history: [], prompt: "x", modelWindow: 32_768 });
  assert.ok(!compiled.messages[0].content!.includes("pelican"));
});
