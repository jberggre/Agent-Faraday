// Drives tests/fixtures/mcp-test-server.mjs over real stdio with the kernel's JSON-RPC helpers.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn, type ChildProcess } from "node:child_process";
import { fileURLToPath } from "node:url";
import {
  createLineParser,
  encodeMessage,
  makeNotification,
  makeRequest,
  type JsonRpcId,
  type JsonRpcMessage,
} from "../packages/kernel/src/jsonRpc.ts";

const SERVER = fileURLToPath(new URL("./fixtures/mcp-test-server.mjs", import.meta.url));
const TIMEOUT_MS = 5000;

interface BadLine {
  code: string;
  line: string;
}

interface Client {
  child: ChildProcess;
  received: JsonRpcMessage[];
  badLines: BadLine[];
  exited: Promise<number | null>;
  request(method: string, params?: unknown): Promise<JsonRpcMessage>;
  notify(method: string, params?: unknown): void;
  close(): Promise<number | null>;
}

function startServer(env: Record<string, string> = {}): Client {
  const child = spawn(process.execPath, [SERVER], {
    stdio: ["pipe", "pipe", "pipe"],
    env: { ...process.env, ...env },
  });
  const received: JsonRpcMessage[] = [];
  const badLines: BadLine[] = [];
  const pending = new Map<JsonRpcId, { resolve: (m: JsonRpcMessage) => void; reject: (e: Error) => void }>();
  let stderr = "";
  let nextId = 1;

  const parser = createLineParser(
    (msg) => {
      received.push(msg);
      const id = msg.id as JsonRpcId | undefined;
      if (id === undefined || !pending.has(id)) return;
      const waiter = pending.get(id)!;
      pending.delete(id);
      waiter.resolve(msg);
    },
    (err) => {
      badLines.push({ code: err.code, line: err.line });
    },
  );

  child.stdout?.on("data", (chunk: Buffer) => parser.push(chunk));
  child.stdout?.on("end", () => parser.end());
  child.stderr?.on("data", (chunk: Buffer) => {
    stderr += chunk.toString("utf8");
  });

  const exited = new Promise<number | null>((resolve) => {
    child.on("exit", (code) => {
      for (const [id, waiter] of pending) {
        pending.delete(id);
        waiter.reject(new Error(`server exited before replying to request ${String(id)}; stderr: ${stderr}`));
      }
      resolve(code);
    });
  });

  function request(method: string, params?: unknown): Promise<JsonRpcMessage> {
    const id = nextId++;
    return new Promise<JsonRpcMessage>((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`no reply to ${method} within ${TIMEOUT_MS} ms`));
      }, TIMEOUT_MS);
      pending.set(id, {
        resolve: (m) => {
          clearTimeout(timer);
          resolve(m);
        },
        reject: (e) => {
          clearTimeout(timer);
          reject(e);
        },
      });
      child.stdin?.write(encodeMessage(makeRequest(id, method, params)));
    });
  }

  function notify(method: string, params?: unknown): void {
    child.stdin?.write(encodeMessage(makeNotification(method, params)));
  }

  async function close(): Promise<number | null> {
    if (child.exitCode === null && child.signalCode === null) {
      child.stdin?.end();
      const killer = setTimeout(() => child.kill(), 2000);
      const code = await exited;
      clearTimeout(killer);
      return code;
    }
    return exited;
  }

  return { child, received, badLines, exited, request, notify, close };
}

function resultOf(msg: JsonRpcMessage): Record<string, unknown> {
  assert.ok("result" in msg, `expected a result, got ${JSON.stringify(msg)}`);
  return msg.result as Record<string, unknown>;
}

function textOf(msg: JsonRpcMessage): string {
  const result = resultOf(msg);
  const content = result.content as Array<{ type: string; text: string }>;
  assert.equal(content[0].type, "text");
  return content[0].text;
}

async function callTool(client: Client, name: string, args: Record<string, unknown>): Promise<JsonRpcMessage> {
  return client.request("tools/call", { name, arguments: args });
}

async function withServer(
  env: Record<string, string>,
  body: (client: Client) => Promise<void>,
): Promise<void> {
  const client = startServer(env);
  try {
    await body(client);
  } finally {
    await client.close();
  }
}

test("initialize echoes the protocol version and reports the server identity", async () => {
  await withServer({}, async (client) => {
    const reply = await client.request("initialize", {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "test", version: "0" },
    });
    const result = resultOf(reply);
    assert.equal(result.protocolVersion, "2025-06-18");
    assert.deepEqual(result.capabilities, { tools: {} });
    assert.deepEqual(result.serverInfo, { name: "faraday-test-server", version: "0.0.1" });
  });
});

test("notifications/initialized gets no reply", async () => {
  await withServer({}, async (client) => {
    await client.request("initialize", { protocolVersion: "2025-06-18" });
    client.notify("notifications/initialized");
    await client.request("ping");
    // Only the initialize reply and the ping reply may have arrived.
    assert.equal(client.received.length, 2);
    assert.equal(client.badLines.length, 0);
  });
});

test("tools/list names the four tools with object input schemas", async () => {
  await withServer({}, async (client) => {
    const result = resultOf(await client.request("tools/list"));
    const tools = result.tools as Array<{ name: string; inputSchema: { type: string } }>;
    assert.deepEqual(
      tools.map((t) => t.name),
      ["echo", "add", "fail", "slow"],
    );
    for (const tool of tools) assert.equal(tool.inputSchema.type, "object");
  });
});

test("echo returns its text argument", async () => {
  await withServer({}, async (client) => {
    assert.equal(textOf(await callTool(client, "echo", { text: "hello there" })), "hello there");
  });
});

test("add returns the sum as text", async () => {
  await withServer({}, async (client) => {
    assert.equal(textOf(await callTool(client, "add", { a: 2, b: 3.5 })), "5.5");
  });
});

test("fail returns an error result with isError true", async () => {
  await withServer({}, async (client) => {
    const result = resultOf(await callTool(client, "fail", {}));
    assert.equal(result.isError, true);
    assert.equal(textOf(await callTool(client, "fail", {})), "this tool always fails");
  });
});

test("slow waits for ms and then returns done", async () => {
  await withServer({}, async (client) => {
    const started = Date.now();
    const reply = await callTool(client, "slow", { ms: 120 });
    assert.equal(textOf(reply), "done");
    assert.ok(Date.now() - started >= 100, "slow returned before its delay");
  });
});

test("ping returns an empty result", async () => {
  await withServer({}, async (client) => {
    assert.deepEqual(resultOf(await client.request("ping")), {});
  });
});

test("an unknown method gets a -32601 error", async () => {
  await withServer({}, async (client) => {
    const reply = await client.request("resources/list");
    assert.ok("error" in reply, "expected an error reply");
    assert.equal((reply.error as { code: number }).code, -32601);
  });
});

test("an unknown tool and bad arguments get a -32602 error", async () => {
  await withServer({}, async (client) => {
    const unknown = await callTool(client, "nope", {});
    assert.equal((unknown.error as { code: number }).code, -32602);
    const bad = await callTool(client, "echo", { text: 42 });
    assert.equal((bad.error as { code: number }).code, -32602);
  });
});

test("FAKE_MCP_CRASH_ON exits with code 3 and the call gets no reply", async () => {
  const client = startServer({ FAKE_MCP_CRASH_ON: "add" });
  try {
    assert.equal(textOf(await callTool(client, "echo", { text: "before" })), "before");
    await assert.rejects(() => callTool(client, "add", { a: 1, b: 1 }), /server exited before replying/);
    assert.equal(await client.exited, 3);
  } finally {
    await client.close();
  }
});

test("FAKE_MCP_BAD_LINE prints one non-JSON line and replies are still valid", async () => {
  await withServer({ FAKE_MCP_BAD_LINE: "1" }, async (client) => {
    const init = await client.request("initialize", { protocolVersion: "2025-06-18" });
    assert.equal(resultOf(init).protocolVersion, "2025-06-18");
    assert.equal(client.badLines.length, 1);
    assert.equal(client.badLines[0].code, "bad_json");
    assert.equal(client.badLines[0].line, "this line is not json");
    assert.equal(textOf(await callTool(client, "echo", { text: "ok" })), "ok");
    assert.equal(client.badLines.length, 1, "the bad line must only be printed once");
  });
});
