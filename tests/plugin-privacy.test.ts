// What a plugin returns is the owner's own until they say otherwise: it stays on this computer, also in chats
// that used a plugin before this rule.

import test from "node:test";
import assert from "node:assert/strict";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { PERSONAL_MARK, assertMaySend } from "../packages/kernel/src/reach.ts";
import { isPersonalChat } from "../packages/kernel/src/reachRun.ts";
import { McpStore } from "../packages/kernel/src/mcpStore.ts";
import { routeMcp } from "../apps/daemon/src/mcpRoutes.ts";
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
    const message = call ? { role: "assistant", content: "", tool_calls: [{ function: { name: call, arguments: { text: "hi" } } }] } : { role: "assistant", content: "Done." };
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
  return { service, id, tool, turn, chat, local, online, offered };
}

test("a private plugin's results are marked, keep the chat here, and it is not offered to an online model", async (t) => {
  const env = await setup(t);
  const session = env.chat();
  const result = await env.turn(session, "auto", env.tool);
  assert.equal(result.status, "done", result.error);
  const back = env.local.at(-1)!.messages.find((message) => message.role === "tool")!.content as string;
  assert.ok(back.startsWith(PERSONAL_MARK), back);
  assert.throws(() => assertMaySend({ kind: "hosted", model: "online" }, [{ content: back }]), /Not sent/);
  assert.equal(isPersonalChat(env.service.store, session), true);

  await env.turn(session, "deep");
  assert.equal(env.online.length, 0, "the chat stays on this computer");

  // A new chat on the online route is not offered the plugin.
  await env.turn(env.chat(), "deep");
  assert.equal(env.online.length, 1);
  assert.deepEqual(env.offered(env.online[0]), []);
});

test("a plugin the owner marked public works as before, until its command line changes", async (t) => {
  const env = await setup(t);
  assert.equal((await routeMcp(env.service, "POST", `/api/mcp/servers/${env.id}/public`, { public: "yes" }))?.status, 400);
  assert.equal((await routeMcp(env.service, "POST", `/api/mcp/servers/${env.id}/public`, { public: true }))?.status, 200);
  const session = env.chat();
  const result = await env.turn(session, "auto", env.tool);
  assert.equal(result.status, "done", result.error);
  assert.ok(!(env.local.at(-1)!.messages.find((message) => message.role === "tool")!.content as string).includes(PERSONAL_MARK));
  assert.equal(isPersonalChat(env.service.store, session), false);
  await env.turn(session, "deep");
  assert.deepEqual(env.offered(env.online[0]), [env.tool]);

  env.service.mcp.store.update(env.id, { args: ["--stdio", "--more"] });
  assert.equal(env.service.mcp.store.isPublic(env.id), false);
  assert.equal(env.service.mcp.store.setPublic(env.id, true).ok, false, "not approved any more");
  // Approving the new version does not bring the old permission back.
  env.service.mcp.store.approve(env.id);
  assert.equal(env.service.mcp.store.isPublic(env.id), false);
});

test("the choice is kept on disk, and a chat from before this rule that used a plugin stays here", async (t) => {
  const env = await setup(t);
  env.service.mcp.setPublic(env.id, true);
  const again = new McpStore(join(env.service.dataDir, "config"));
  assert.equal(again.isPublic(env.id), true);

  const old = env.chat();
  env.service.emitEvent(old, undefined, "tool.started", { toolCallId: "c1", name: "mcp__abc__list_mail", arguments: {} });
  assert.equal(isPersonalChat(env.service.store, old), true);
  const result = await env.turn(old, "deep");
  assert.equal(result.status, "done", result.error);
  assert.equal(env.online.length, 0);
});
