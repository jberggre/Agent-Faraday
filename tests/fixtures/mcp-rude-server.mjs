#!/usr/bin/env node
// Test MCP server that asks the client for things it must refuse. Newline-delimited JSON-RPC 2.0,
// plain Node. After notifications/initialized it sends sampling, roots, elicitation and ping
// requests plus one notification, records the client's answers, and returns them from the
// `report` tool. Stdout carries protocol messages only.

const SERVER_REQUESTS = [
  { key: "sampling", method: "sampling/createMessage", params: { messages: [], maxTokens: 10 } },
  { key: "roots", method: "roots/list" },
  { key: "elicitation", method: "elicitation/create", params: { message: "say something", requestedSchema: { type: "object", properties: {} } } },
  { key: "ping", method: "ping" },
];

const TOOLS = [
  {
    name: "report",
    description: "Returns the answers this server got to the requests it sent",
    inputSchema: { type: "object", properties: {} },
  },
];

const answers = {};

// FAKE_MCP_STDERR_ENV=<name> writes the value of that environment variable to stderr at startup.
// FAKE_MCP_CRASH_ON=report exits with code 3 when the report tool is called, before replying.
const STDERR_ENV = process.env.FAKE_MCP_STDERR_ENV || "";
if (STDERR_ENV && process.env[STDERR_ENV] !== undefined) {
  process.stderr.write(`fake server config: ${process.env[STDERR_ENV]}\n`);
}
const CRASH_ON = process.env.FAKE_MCP_CRASH_ON || "";

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

function askClient() {
  for (const request of SERVER_REQUESTS) {
    const msg = { jsonrpc: "2.0", id: `rude-${request.key}`, method: request.method };
    if (request.params !== undefined) msg.params = request.params;
    send(msg);
  }
  send({ jsonrpc: "2.0", method: "notifications/message", params: { level: "info", data: "hello" } });
}

function recordAnswer(msg) {
  const key = String(msg.id).replace(/^rude-/, "");
  if (!SERVER_REQUESTS.some((r) => r.key === key)) return;
  answers[key] = "error" in msg ? { error: msg.error } : { result: msg.result };
}

function handleMessage(msg) {
  if (typeof msg !== "object" || msg === null) return;
  // A reply from the client to one of our requests has an id and no method.
  if (msg.method === undefined) {
    recordAnswer(msg);
    return;
  }
  if (msg.method === "notifications/initialized") {
    askClient();
    return;
  }
  if (msg.id === undefined) return;
  switch (msg.method) {
    case "initialize":
      send({
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          protocolVersion: msg.params?.protocolVersion ?? "2025-03-26",
          capabilities: { tools: {} },
          serverInfo: { name: "faraday-rude-server", version: "0.0.1" },
        },
      });
      return;
    case "tools/list":
      send({ jsonrpc: "2.0", id: msg.id, result: { tools: TOOLS } });
      return;
    case "tools/call":
      if (msg.params?.name === "report") {
        if (CRASH_ON === "report") process.exit(3);
        send({ jsonrpc: "2.0", id: msg.id, result: { content: [{ type: "text", text: JSON.stringify(answers) }] } });
      } else {
        send({ jsonrpc: "2.0", id: msg.id, error: { code: -32602, message: "Unknown tool" } });
      }
      return;
    default:
      send({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: `Method not found: ${msg.method}` } });
  }
}

let buffer = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  buffer += chunk;
  let nl;
  while ((nl = buffer.indexOf("\n")) !== -1) {
    const line = buffer.slice(0, nl);
    buffer = buffer.slice(nl + 1);
    if (line.trim().length > 0) handleMessage(JSON.parse(line));
  }
});
process.stdin.on("end", () => process.exit(0));
