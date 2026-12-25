#!/usr/bin/env node
// Tiny MCP tool server for the sandbox tests: newline-delimited JSON-RPC 2.0 over stdio, plain Node.
// Stdout carries protocol messages only. Diagnostics go to stderr as lines the tests read back:
//   ENV [...]      names of the FARADAY_TEST_* variables this process can see (names only)
//   NET ok|denied  result of fetching FARADAY_TEST_URL, when that variable is set
// Argument --grandchild=<marker> starts a sleeping child whose command line carries the marker,
// so a test can check that killing the server also ends its children.
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

function report(line) {
  process.stderr.write(`${line}\n`);
}

const grandchild = process.argv.find((arg) => arg.startsWith("--grandchild="));
if (grandchild !== undefined) {
  const marker = grandchild.slice("--grandchild=".length);
  spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)", marker], { stdio: "ignore" });
}

const names = Object.keys(process.env).filter((name) => name.startsWith("FARADAY_TEST_")).sort();
report(`ENV ${JSON.stringify(names)}`);

const url = process.env.FARADAY_TEST_URL;
if (url !== undefined) {
  fetch(url, { signal: AbortSignal.timeout(2000) })
    .then(() => report("NET ok"))
    .catch(() => report("NET denied"));
}

const TOOLS = [
  {
    name: "echo",
    description: "Returns the text argument",
    inputSchema: { type: "object", properties: { text: { type: "string" } }, required: ["text"] },
  },
];

function send(message) {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

function handle(message) {
  if (message.id === undefined) return;
  const id = message.id;
  switch (message.method) {
    case "initialize":
      send({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: "2025-03-26",
          capabilities: { tools: {} },
          serverInfo: { name: "fake-echo", version: "0.0.1" },
        },
      });
      return;
    case "tools/list":
      send({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
      return;
    case "tools/call": {
      const params = message.params ?? {};
      if (params.name !== "echo") {
        send({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text: "unknown tool" }], isError: true } });
        return;
      }
      const text = typeof params.arguments?.text === "string" ? params.arguments.text : "";
      send({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }], isError: false } });
      return;
    }
    case "ping":
      send({ jsonrpc: "2.0", id, result: {} });
      return;
    default:
      send({ jsonrpc: "2.0", id, error: { code: -32601, message: "method not found" } });
  }
}

const lines = createInterface({ input: process.stdin });
lines.on("line", (line) => {
  if (line.trim() === "") return;
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    return;
  }
  handle(message);
});
lines.on("close", () => process.exit(0));
