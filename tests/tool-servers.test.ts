// Tool servers panel helpers: argument splitting, env name rules, state labels, approve payloads, counts.

import test from "node:test";
import assert from "node:assert/strict";
import {
  actionsFor,
  approveErrorMessage,
  buildApprovePayload,
  countText,
  parseEnvNames,
  splitArgs,
  stateLabel,
  stopAllEnabled,
  validateServerForm,
  MAX_TOOL_SERVERS,
  type ToolServerStatus,
} from "../apps/web/src/toolServers.ts";

const status = (over: Partial<ToolServerStatus> = {}): ToolServerStatus => ({
  id: "abc-1",
  label: "Notes",
  state: "stopped",
  toolCount: 0,
  reason: null,
  approved: false,
  enabled: false,
  stderrTail: "",
  hash: "a".repeat(64),
  approvalText: "Command: /usr/bin/true\nNetwork: off\nResolved program: /usr/bin/true",
  ...over,
});

test("splitArgs splits on spaces and keeps quoted text together", () => {
  assert.deepEqual(splitArgs(`--root "/opt/my notes" -v`), { args: ["--root", "/opt/my notes", "-v"], error: null });
  assert.deepEqual(splitArgs(`'a b' c`), { args: ["a b", "c"], error: null });
});

test("splitArgs returns nothing for blank input and keeps an empty quoted argument", () => {
  assert.deepEqual(splitArgs("   "), { args: [], error: null });
  assert.deepEqual(splitArgs(`x "" y`), { args: ["x", "", "y"], error: null });
});

test("splitArgs reads a backslash-escaped space outside quotes as part of one argument", () => {
  assert.deepEqual(splitArgs("my\\ file.txt"), { args: ["my file.txt"], error: null });
});

test("splitArgs keeps a backslash literal inside single quotes", () => {
  assert.deepEqual(splitArgs(`'a\\b'`), { args: ["a\\b"], error: null });
});

test("splitArgs reports a quote that is never closed", () => {
  const result = splitArgs(`--name "open`);
  assert.equal(result.error, "A quote is not closed in the arguments.");
});

test("parseEnvNames trims, drops blanks and removes duplicates", () => {
  assert.deepEqual(parseEnvNames(" API_KEY , ,  REGION,API_KEY "), { names: ["API_KEY", "REGION"], errors: [] });
  assert.deepEqual(parseEnvNames(""), { names: [], errors: [] });
});

test("parseEnvNames rejects names that are not plain variable names", () => {
  const result = parseEnvNames("GOOD_ONE, 9starts, has-dash, x=value");
  assert.deepEqual(result.names, ["GOOD_ONE"]);
  assert.equal(result.errors.length, 3);
  assert.match(result.errors[0] ?? "", /9starts/);
});

test("parseEnvNames refuses names that change how a program starts", () => {
  const result = parseEnvNames("PATH, HOME");
  assert.deepEqual(result.names, []);
  assert.equal(result.errors.length, 2);
});

test("validateServerForm needs a label and a command", () => {
  const form = validateServerForm({ label: " ", command: "", argsText: "", envText: "" });
  assert.ok(form.errors.includes("Give the server a label."));
  assert.ok(form.errors.includes("Enter the command to run."));
});

test("validateServerForm asks for the program in Command, not a whole command line", () => {
  const form = validateServerForm({ label: "Docs", command: "npx -y tool", argsText: "", envText: "" });
  assert.equal(form.errors.length, 1);
  assert.match(form.errors[0] ?? "", /Command/);
});

test("validateServerForm returns the parsed arguments and env names when valid", () => {
  const form = validateServerForm({ label: "Docs", command: "/usr/bin/true", argsText: `--x "a b"`, envText: "TOKEN_NAME" });
  assert.deepEqual(form.errors, []);
  assert.deepEqual(form.args, ["--x", "a b"]);
  assert.deepEqual(form.envNames, ["TOKEN_NAME"]);
});

test("validateServerForm carries argument and env problems as plain errors", () => {
  const form = validateServerForm({ label: "Docs", command: "/usr/bin/true", argsText: `"open`, envText: "bad-name" });
  assert.equal(form.errors.length, 2);
});

test("stateLabel names each state in sentence case", () => {
  assert.equal(stateLabel(status({ state: "running", approved: true })).label, "Running");
  assert.equal(stateLabel(status({ state: "starting", approved: true })).label, "Starting");
  assert.equal(stateLabel(status({ approved: true, enabled: true })).label, "Stopped");
});

test("stateLabel tells a never-approved server from one that changed since approval", () => {
  assert.equal(stateLabel(status()).label, "Needs approval");
  assert.equal(stateLabel(status({ enabled: true, approved: false })).label, "Changed since approved");
});

test("actionsFor offers Approve only when unapproved and Start only when approved and stopped", () => {
  const unapproved = actionsFor(status());
  assert.equal(unapproved.approve, true);
  assert.equal(unapproved.start, false);
  const ready = actionsFor(status({ approved: true, enabled: true }));
  assert.equal(ready.approve, false);
  assert.equal(ready.start, true);
  assert.equal(ready.stop, false);
  const running = actionsFor(status({ approved: true, state: "running" }));
  assert.equal(running.start, false);
  assert.equal(running.stop, true);
});

test("actionsFor cannot approve a command that was not found", () => {
  assert.equal(actionsFor(status({ hash: null })).approve, false);
});

test("buildApprovePayload sends exactly the hash the owner was shown", () => {
  assert.deepEqual(buildApprovePayload(status()), { hash: "a".repeat(64) });
  assert.equal(buildApprovePayload(status({ hash: null })), null);
});

test("approveErrorMessage turns a 409 into the review message and keeps other errors", () => {
  assert.equal(approveErrorMessage(409, "anything"), "This server changed. Review it again.");
  assert.equal(approveErrorMessage(400, "Command not found."), "Command not found.");
});

test("countText reads n of the limit", () => {
  assert.equal(MAX_TOOL_SERVERS, 12);
  assert.equal(countText(0), "0 of 12 servers");
  assert.equal(countText(1), "1 of 12 servers");
  assert.equal(countText(3), "3 of 12 servers");
});

test("stopAllEnabled is on only when some server is starting or running", () => {
  assert.equal(stopAllEnabled([status()]), false);
  assert.equal(stopAllEnabled([status(), status({ state: "running", approved: true })]), true);
  assert.equal(stopAllEnabled([]), false);
});
