import assert from "node:assert/strict";
import { PassThrough } from "node:stream";
import { describe, it } from "node:test";
import { createMcpServer, MCP_PROTOCOL_VERSION } from "../packages/kernel/src/mcpServe.ts";

function makeServer(overrides?: Partial<Parameters<typeof createMcpServer>[0]["handlers"]>) {
  return createMcpServer({
    handlers: {
      delegate: async (args) => ({ id: "job-1", received: args }),
      jobStatus: async (args) => ({ id: args.id, status: "running" }),
      routePreview: async (args) => ({ route: "local", prompt: args.prompt }),
      quota: async () => ({ remaining: 42, limit: 100 }),
      ...overrides,
    },
  });
}

describe("mcpServe", () => {
  it("handles initialize", async () => {
    const server = makeServer();
    const res = await server.handleMessage({ jsonrpc: "2.0", id: 1, method: "initialize" });
    assert.ok(res);
    assert.equal(res.id, 1);
    const result = res.result as Record<string, unknown>;
    assert.equal(result.protocolVersion, MCP_PROTOCOL_VERSION);
    assert.deepEqual(result.capabilities, { tools: {} });
    assert.deepEqual(result.serverInfo, { name: "faraday", version: "2.0.0" });
  });

  it("ignores notifications", async () => {
    const server = makeServer();
    const res = await server.handleMessage({ jsonrpc: "2.0", method: "notifications/initialized" });
    assert.equal(res, null);
  });

  it("lists all four tools", async () => {
    const server = makeServer();
    const res = await server.handleMessage({ jsonrpc: "2.0", id: 2, method: "tools/list" });
    assert.ok(res);
    const tools = (res.result as { tools: Array<{ name: string }> }).tools;
    assert.deepEqual(
      tools.map((t) => t.name),
      ["delegate", "job_status", "route_preview", "quota"],
    );
  });

  it("calls delegate with valid prompt and rejects empty prompt", async () => {
    const server = makeServer();
    const okRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 3,
      method: "tools/call",
      params: { name: "delegate", arguments: { prompt: "summarize logs", lane: "fast" } },
    });
    assert.ok(okRes);
    const content = (okRes.result as { content: Array<{ type: string; text: string }> }).content;
    assert.equal(content[0].type, "text");
    assert.deepEqual(JSON.parse(content[0].text), {
      id: "job-1",
      received: { prompt: "summarize logs", lane: "fast" },
    });

    const badRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 4,
      method: "tools/call",
      params: { name: "delegate", arguments: { prompt: "   " } },
    });
    assert.ok(badRes);
    assert.equal((badRes.error as { code: number }).code, -32602);
  });

  it("calls job_status with valid id and rejects empty id", async () => {
    const server = makeServer();
    const okRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 5,
      method: "tools/call",
      params: { name: "job_status", arguments: { id: "job-99" } },
    });
    assert.ok(okRes);
    const content = (okRes.result as { content: Array<{ text: string }> }).content;
    assert.deepEqual(JSON.parse(content[0].text), { id: "job-99", status: "running" });

    const badRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 6,
      method: "tools/call",
      params: { name: "job_status", arguments: { id: "" } },
    });
    assert.ok(badRes);
    assert.equal((badRes.error as { code: number }).code, -32602);
  });

  it("calls route_preview and rejects empty prompt", async () => {
    const server = makeServer();
    const okRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 7,
      method: "tools/call",
      params: { name: "route_preview", arguments: { prompt: "write tests" } },
    });
    assert.ok(okRes);
    const content = (okRes.result as { content: Array<{ text: string }> }).content;
    assert.deepEqual(JSON.parse(content[0].text), { route: "local", prompt: "write tests" });

    const badRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 8,
      method: "tools/call",
      params: { name: "route_preview", arguments: {} },
    });
    assert.ok(badRes);
    assert.equal((badRes.error as { code: number }).code, -32602);
  });

  it("calls quota", async () => {
    const server = makeServer();
    const res = await server.handleMessage({
      jsonrpc: "2.0",
      id: 9,
      method: "tools/call",
      params: { name: "quota", arguments: {} },
    });
    assert.ok(res);
    const content = (res.result as { content: Array<{ text: string }> }).content;
    assert.deepEqual(JSON.parse(content[0].text), { remaining: 42, limit: 100 });
  });

  it("returns JSON-RPC error for unknown tool and unknown method", async () => {
    const server = makeServer();
    const unknownTool = await server.handleMessage({
      jsonrpc: "2.0",
      id: 10,
      method: "tools/call",
      params: { name: "nope", arguments: {} },
    });
    assert.ok(unknownTool);
    assert.equal((unknownTool.error as { code: number }).code, -32601);

    const unknownMethod = await server.handleMessage({
      jsonrpc: "2.0",
      id: 11,
      method: "resources/list",
    });
    assert.ok(unknownMethod);
    assert.equal((unknownMethod.error as { code: number }).code, -32601);
  });

  it("scrubs secrets from tool outputs and errors", async () => {
    const server = makeServer({
      delegate: async () => "token sk-1234567890abcdefghijklmnop leaked",
      quota: async () => {
        throw new Error("Authorization: Bearer super-secret-value");
      },
    });
    const okRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 12,
      method: "tools/call",
      params: { name: "delegate", arguments: { prompt: "hi" } },
    });
    assert.ok(okRes);
    const okText = (okRes.result as { content: Array<{ text: string }> }).content[0].text;
    assert.ok(!okText.includes("sk-1234567890"));
    assert.ok(okText.includes("[hidden]"));

    const errRes = await server.handleMessage({
      jsonrpc: "2.0",
      id: 13,
      method: "tools/call",
      params: { name: "quota", arguments: {} },
    });
    assert.ok(errRes);
    const errResult = errRes.result as { isError: boolean; content: Array<{ text: string }> };
    assert.equal(errResult.isError, true);
    assert.ok(!errResult.content[0].text.includes("super-secret-value"));
    assert.ok(errResult.content[0].text.includes("[hidden]"));
  });

  it("skips output.write after close() and absorbs output error events", async () => {
    let resolveDelegate: ((value: unknown) => void) | undefined;
    const server = makeServer({
      delegate: () =>
        new Promise((resolve) => {
          resolveDelegate = resolve;
        }),
    });
    const input = new PassThrough();
    const output = new PassThrough();
    const chunks: string[] = [];
    output.on("data", (chunk: Buffer) => chunks.push(chunk.toString("utf8")));

    const attached = server.attachStdio(input, output);
    input.write(`${JSON.stringify({ jsonrpc: "2.0", id: 99, method: "tools/call", params: { name: "delegate", arguments: { prompt: "hi" } } })}\n`);
    attached.close();
    resolveDelegate?.({ ok: true });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(chunks.length, 0);

    const attached2 = server.attachStdio(new PassThrough(), output);
    const epipe = Object.assign(new Error("write EPIPE"), { code: "EPIPE" });
    assert.doesNotThrow(() => output.emit("error", epipe));
    attached2.close();
  });
});
