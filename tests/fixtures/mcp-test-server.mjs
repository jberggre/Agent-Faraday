#!/usr/bin/env node
// Test MCP server over stdio: newline-delimited JSON-RPC 2.0, plain Node, no packages.
// Stdout carries protocol messages only. Diagnostics go to stderr.
//
// Switches (environment variables):
//   FAKE_MCP_CRASH_ON=<tool>  exit with code 3 when that tool is called, before replying
//   FAKE_MCP_BAD_LINE=1       print one non-JSON line to stdout before the first reply

const CRASH_ON = process.env.FAKE_MCP_CRASH_ON || "";
let badLinePending = process.env.FAKE_MCP_BAD_LINE === "1";

const TOOLS = [
  {
    name: "echo",
    description: "Returns the text argument",
    inputSchema: { type: "object", properties: { text: { type: "string" } }, required: ["text"] },
  },
  {
    name: "add",
    description: "Returns the sum of a and b",
    inputSchema: {
      type: "object",
      properties: { a: { type: "number" }, b: { type: "number" } },
      required: ["a", "b"],
    },
  },
  {
    name: "fail",
    description: "Always returns an error result",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "slow",
    description: "Waits ms milliseconds, then returns done",
    inputSchema: { type: "object", properties: { ms: { type: "number" } }, required: ["ms"] },
  },
];

function send(message) {
  if (badLinePending) {
    badLinePending = false;
    process.stdout.write("this line is not json\n");
  }
  process.stdout.write(JSON.stringify(message) + "\n");
}

function textResult(text, isError) {
  const result = { content: [{ type: "text", text }] };
  if (isError) result.isError = true;
  return result;
}

function validArgs(name, args) {
  if (typeof args !== "object" || args === null) return false;
  if (name === "echo") return typeof args.text === "string";
  if (name === "add") return typeof args.a === "number" && typeof args.b === "number";
  if (name === "slow") return typeof args.ms === "number";
  return true;
}

function callTool(id, params) {
  const name = params?.name;
  const args = params?.arguments ?? {};
  const tool = TOOLS.find((t) => t.name === name);
  if (!tool) {
    send({ jsonrpc: "2.0", id, error: { code: -32602, message: `Unknown tool: ${String(name)}` } });
    return;
  }
  if (!validArgs(name, args)) {
    send({ jsonrpc: "2.0", id, error: { code: -32602, message: `Invalid arguments for ${name}` } });
    return;
  }
  if (name === CRASH_ON) {
    process.stderr.write(`fake server: crashing on tool ${name}\n`);
    process.exit(3);
  }
  if (name === "echo") {
    send({ jsonrpc: "2.0", id, result: textResult(args.text) });
  } else if (name === "add") {
    send({ jsonrpc: "2.0", id, result: textResult(String(args.a + args.b)) });
  } else if (name === "fail") {
    send({ jsonrpc: "2.0", id, result: textResult("this tool always fails", true) });
  } else if (name === "slow") {
    const wait = Math.max(0, args.ms);
    setTimeout(() => send({ jsonrpc: "2.0", id, result: textResult("done") }), wait);
  }
}

function handleRequest(msg) {
  const { id, method, params } = msg;
  switch (method) {
    case "initialize":
      send({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: params?.protocolVersion ?? "2024-11-05",
          capabilities: { tools: {} },
          serverInfo: { name: "faraday-test-server", version: "0.0.1" },
        },
      });
      return;
    case "tools/list":
      send({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
      return;
    case "tools/call":
      callTool(id, params);
      return;
    case "ping":
      send({ jsonrpc: "2.0", id, result: {} });
      return;
    default:
      send({ jsonrpc: "2.0", id, error: { code: -32601, message: `Method not found: ${method}` } });
  }
}

function handleLine(line) {
  if (line.trim().length === 0) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    process.stderr.write(`fake server: could not parse input line\n`);
    send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
    return;
  }
  if (typeof msg !== "object" || msg === null || typeof msg.method !== "string") {
    process.stderr.write(`fake server: not a JSON-RPC request\n`);
    return;
  }
  // A message without an id is a notification: never reply to it, whatever the method.
  if (msg.id === undefined) return;
  handleRequest(msg);
}

let buffer = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  buffer += chunk;
  let nl;
  while ((nl = buffer.indexOf("\n")) !== -1) {
    const line = buffer.slice(0, nl);
    buffer = buffer.slice(nl + 1);
    handleLine(line);
  }
});
process.stdin.on("end", () => {
  if (buffer.length > 0) handleLine(buffer);
  buffer = "";
  process.exit(0);
});
