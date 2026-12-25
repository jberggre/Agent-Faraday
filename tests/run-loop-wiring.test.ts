import test from "node:test";
import assert from "node:assert/strict";
import { createFakeServer } from "./helpers/fakeServer.ts";
import { join } from "node:path";
import { FaradayService } from "../packages/kernel/src/index.ts";
import { copyFixture, tempDir } from "./helpers.ts";

// A run must be able to start and finish as soon as the service is constructed, before init() or any other call.
test("a run starts and finishes right after the service is constructed", async (t) => {
  const previousDemo = process.env.FARADAY_FORCE_DEMO;
  delete process.env.FARADAY_FORCE_DEMO;
  const server = createFakeServer(async (req, res) => {
    if (req.method === "GET" && req.url === "/api/tags") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "fake:latest", size: 1_000_000, capabilities: ["tools"], details: { parameter_size: "1B" } }] }));
      return;
    }
    for await (const chunk of req) void chunk;
    res.writeHead(200, { "content-type": "application/x-ndjson" });
    res.write(`${JSON.stringify({ message: { content: "Done." }, done: false })}\n`);
    res.end(`${JSON.stringify({ done: true, prompt_eval_count: 1, eval_count: 1 })}\n`);
  });
  const url = await new Promise<string>((resolvePromise) => {
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      resolvePromise(`http://127.0.0.1:${typeof address === "object" && address ? address.port : 0}`);
    });
  });
  const fixture = copyFixture();
  const tmp = tempDir();
  const service = new FaradayService({ dataDir: join(tmp.dir, "data"), seedSample: false, startScheduler: false });
  t.after(async () => {
    service.close();
    tmp.cleanup();
    fixture.cleanup();
    server.closeAllConnections?.();
    await new Promise<void>((done) => server.close(() => done()));
    if (previousDemo === undefined) delete process.env.FARADAY_FORCE_DEMO;
    else process.env.FARADAY_FORCE_DEMO = previousDemo;
  });

  await service.connections.setLocalModel({ localModel: "fake:latest", ollamaUrl: url, localContextWindow: 4096, localTimeoutMs: 30_000 });
  const workspace = service.sessions.addWorkspace({ path: fixture.dir });
  const session = service.sessions.createSession(workspace.id);
  const handle = service.runControl.startTurn(session.id, { text: "Explain this project.", mode: "ask", access: "ask", route: "private" });
  const result = await service.runControl.waitForRun(handle.runId);
  assert.equal(result.status, "done", result.error);
  assert.ok(service.store.listEvents(session.id).some((event) => event.type === "turn.finished"));
});
