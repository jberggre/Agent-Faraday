import assert from "node:assert/strict";
import test from "node:test";
import {
  classifyMessage,
  createLineParser,
  encodeMessage,
  makeError,
  makeNotification,
  makeRequest,
  makeResult,
} from "../packages/kernel/src/jsonRpc.ts";

function collect(maxLineBytes?: number) {
  const messages: unknown[] = [];
  const errors: Array<{ code: string; line: string }> = [];
  const parser = createLineParser(
    (m) => messages.push(m),
    (e) => errors.push(e),
    maxLineBytes === undefined ? undefined : { maxLineBytes },
  );
  return { parser, messages, errors };
}

test("messages are built with jsonrpc 2.0 and encoded as one line ending in a newline", () => {
  assert.deepEqual(makeRequest(1, "tools/list", { a: 1 }), { jsonrpc: "2.0", id: 1, method: "tools/list", params: { a: 1 } });
  assert.deepEqual(makeRequest("x", "ping"), { jsonrpc: "2.0", id: "x", method: "ping" });
  assert.deepEqual(makeNotification("notifications/initialized"), { jsonrpc: "2.0", method: "notifications/initialized" });
  assert.deepEqual(makeResult(3, { ok: true }), { jsonrpc: "2.0", id: 3, result: { ok: true } });
  assert.deepEqual(makeError(4, -32601, "Method not found"), { jsonrpc: "2.0", id: 4, error: { code: -32601, message: "Method not found" } });
  const line = encodeMessage(makeRequest(1, "a", { text: "line1\nline2" }));
  assert.ok(line.endsWith("\n"));
  assert.equal(line.indexOf("\n"), line.length - 1, "a newline inside a string is escaped, so the message stays on one line");
  assert.deepEqual(JSON.parse(line), makeRequest(1, "a", { text: "line1\nline2" }));
});

test("classifyMessage tells requests, notifications, results and errors apart", () => {
  assert.equal(classifyMessage(makeRequest(1, "m")), "request");
  assert.equal(classifyMessage(makeNotification("m")), "notification");
  assert.equal(classifyMessage(makeResult(1, {})), "result");
  assert.equal(classifyMessage(makeError(1, -1, "bad")), "error");
  assert.equal(classifyMessage({ jsonrpc: "2.0" }), "invalid");
  assert.equal(classifyMessage({ jsonrpc: "1.0", id: 1, method: "m" }), "invalid");
  assert.equal(classifyMessage(null), "invalid");
  assert.equal(classifyMessage([1]), "invalid");
});

test("the parser yields each complete line and waits for the rest of a partial one", () => {
  const { parser, messages, errors } = collect();
  const a = encodeMessage(makeRequest(1, "a"));
  const b = encodeMessage(makeResult(2, { v: "é" }));
  parser.push(a.slice(0, 10));
  assert.equal(messages.length, 0);
  parser.push(a.slice(10) + b.slice(0, 5));
  assert.equal(messages.length, 1);
  parser.push(b.slice(5));
  assert.deepEqual(messages, [makeRequest(1, "a"), makeResult(2, { v: "é" })]);
  assert.equal(errors.length, 0);
});

test("the parser accepts Buffers, splits a multi-byte character across chunks, and handles CRLF and blank lines", () => {
  const { parser, messages, errors } = collect();
  const bytes = Buffer.from(encodeMessage(makeResult(1, { text: "héllo ✓" })).replace("\n", "\r\n") + "\n\n", "utf8");
  for (let i = 0; i < bytes.length; i += 3) parser.push(bytes.subarray(i, i + 3));
  assert.deepEqual(messages, [makeResult(1, { text: "héllo ✓" })]);
  assert.equal(errors.length, 0);
});

test("bad JSON and non-JSON-RPC objects are reported and the parser carries on", () => {
  const { parser, messages, errors } = collect();
  parser.push("not json\n");
  parser.push('{"hello":1}\n');
  parser.push(encodeMessage(makeNotification("ok")));
  assert.deepEqual(errors.map((e) => e.code), ["bad_json", "not_jsonrpc"]);
  assert.equal(errors[0].line, "not json");
  assert.deepEqual(messages, [makeNotification("ok")]);
});

test("a line over the limit is dropped up to its newline, reported once, and the next line still works", () => {
  const { parser, messages, errors } = collect(64);
  parser.push("x".repeat(40));
  parser.push("y".repeat(40));
  parser.push("z".repeat(10) + "\n");
  parser.push(encodeMessage(makeNotification("after")));
  assert.deepEqual(errors.map((e) => e.code), ["too_long"]);
  assert.deepEqual(messages, [makeNotification("after")]);
});

test("end() reports a final line that never got its newline", () => {
  const { parser, messages, errors } = collect();
  parser.push(JSON.stringify(makeRequest(9, "tail")));
  assert.equal(messages.length, 0);
  parser.end();
  assert.deepEqual(messages, [makeRequest(9, "tail")]);
  const second = collect();
  second.parser.push('{"jsonrpc":"2.0","id":1');
  second.parser.end();
  assert.deepEqual(second.errors.map((e) => e.code), ["bad_json"]);
});

test("a good line in the same chunk as an oversized one is kept, and the oversized one is reported once", () => {
  const { parser, messages, errors } = collect(64);
  parser.push(encodeMessage(makeNotification("first")) + "q".repeat(100) + "\n" + encodeMessage(makeNotification("last")));
  assert.deepEqual(messages, [makeNotification("first"), makeNotification("last")]);
  assert.deepEqual(errors.map((e) => e.code), ["too_long"]);
});

test("while discarding an oversized line the parser does not keep the text in memory", () => {
  const { parser, messages, errors } = collect(64);
  for (let i = 0; i < 50; i++) parser.push("w".repeat(1000));
  parser.push("\n" + encodeMessage(makeNotification("alive")));
  assert.deepEqual(errors.map((e) => e.code), ["too_long"]);
  assert.deepEqual(messages, [makeNotification("alive")]);
});
